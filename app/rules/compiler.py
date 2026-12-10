"""English rule text -> compiled rule, via an LLM proposing an AST that we validate locally.

The LLM only ever proposes JSON. Nothing it returns is executed. Every node is
validated by app.rules.ast.normalize_rule before use. Results are cached by
text, so the same text always compiles to the same rule within one process.
"""
import asyncio
import hashlib
import json
import logging
import os
import time
from collections import Counter

import httpx

from app.rules import local_parser
from app.rules.ast import BadAST, normalize_rule
from app.rules.engine import Ruleset
from app.rules.prompt import SYSTEM_PROMPT

log = logging.getLogger("nightwatch.compiler")

COMPILER_VERSION = "v1"
# Tried in order; on an HTTP error (429 rate limit, 503 overload) the next one is tried at once.
DEFAULT_MODELS = "gemini-3.5-flash,gemini-3.6-flash,gemini-3-flash-preview"
_cache: dict[str, dict] = {}          # sha(text) -> rule body (when/then/stop)
_CACHE_FILE = os.environ.get("RULE_CACHE_FILE", ".rule_cache.json")
_inflight: dict[str, asyncio.Future] = {}
_client: httpx.AsyncClient | None = None


class CompileError(Exception):
    pass


def _cfg(name, default):
    return os.environ.get(name, default)


def _key(text: str) -> str:
    return hashlib.sha256(f"{COMPILER_VERSION}|{text}".encode()).hexdigest()


def _canon(body: dict) -> str:
    return json.dumps(body, sort_keys=True, separators=(",", ":"))


def _models() -> list[str]:
    return [m.strip() for m in _cfg("LLM_MODEL", DEFAULT_MODELS).split(",") if m.strip()]


async def _gemini(text: str, timeout: float, model: str | None = None) -> dict:
    global _client
    if _client is None:
        _client = httpx.AsyncClient()
    model = model or _models()[0]
    key = _cfg("LLM_API_KEY", "")
    if not key:
        raise CompileError("LLM_API_KEY not set")
    gen_cfg = {"temperature": 0, "responseMimeType": "application/json"}
    thinking = _cfg("LLM_THINKING", "low")
    if thinking:
        gen_cfg["thinkingConfig"] = {"thinkingLevel": thinking}
    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": f"Text: {json.dumps(text, ensure_ascii=False)}\nOutput:"}]}],
        "generationConfig": gen_cfg,
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    r = await _client.post(url, json=payload, headers={"x-goog-api-key": key}, timeout=timeout)
    if r.status_code == 429:
        _cooldown[model] = time.monotonic() + _retry_after(r)
    r.raise_for_status()
    data = r.json()
    out = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"] if not p.get("thought"))
    out = out.strip()
    if out.startswith("```"):
        out = out.strip("`").removeprefix("json").strip()
    return json.loads(out)


_cooldown: dict[str, float] = {}   # model -> monotonic time it may be tried again


def _retry_after(r: httpx.Response) -> float:
    """Seconds to rest a model after a 429. A daily-quota error rests it for its full retryDelay."""
    try:
        for d in r.json()["error"].get("details", []):
            if d.get("@type", "").endswith("RetryInfo"):
                return float(d["retryDelay"].rstrip("s"))
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return 10.0


async def _sample(meta: dict, deadline: float, offset: int = 0):
    """One validated LLM proposal, or None.

    Cycles through the model list until the deadline, with a short backoff
    after each full round (429/503 from the API are usually brief)."""
    models = _models()
    models = models[offset % len(models):] + models[:offset % len(models)]
    rnd = 0
    while True:
        live = [m for m in models if _cooldown.get(m, 0) <= time.monotonic()]
        if not live:
            log.warning("all LLM models are rate limited; skipping LLM for %s", meta.get("id"))
            return None
        for model in live:
            remaining = deadline - time.monotonic()
            if remaining <= 0.3:
                return None
            if _cooldown.get(model, 0) > time.monotonic():
                continue
            try:
                body = await _gemini(meta["text"], remaining, model)
                rule = normalize_rule(meta, body)
                return {k: rule[k] for k in ("when", "then", "stop")}
            except CompileError:
                return None  # no API key: retrying will not help
            except (BadAST, httpx.HTTPError, KeyError, IndexError, ValueError, TypeError) as e:
                log.warning("compile sample failed for %s on %s: %s", meta.get("id"), model,
                            (str(e) or repr(e)).splitlines()[0][:160])
        rnd += 1
        await asyncio.sleep(min(0.25 * rnd, 1.0, max(0.0, deadline - time.monotonic() - 0.3)))


def _local(meta: dict):
    body = local_parser.parse(meta["text"])
    if body is None:
        return None
    try:
        rule = normalize_rule(meta, body)
    except BadAST:
        return None
    return {k: rule[k] for k in ("when", "then", "stop")}


async def _compile_text(meta: dict, deadline: float) -> dict:
    # COMPILER_MODE=local_first: use the deterministic parser when it understands the text, LLM otherwise.
    # Default llm_first: LLM, falling back to the parser when every model fails or is rate limited.
    local = _local(meta)
    if local is not None and _cfg("COMPILER_MODE", "llm_first") == "local_first":
        return local
    if local is not None:
        # The parser already has an answer: don't let a struggling API spend the whole budget.
        deadline = min(deadline, time.monotonic() + float(_cfg("LLM_SOFT_BUDGET_S", "3.0")))
    votes = max(1, int(_cfg("LLM_VOTES", "1")))
    results = [r for r in await asyncio.gather(*[_sample(meta, deadline, i) for i in range(votes)]) if r]
    if not results:
        if local is not None:  # deterministic fallback when the LLM is unavailable
            log.info("compiled %s with the local parser", meta.get("id"))
            return local
        raise CompileError(f"could not compile rule {meta.get('id')}")
    counts = Counter(_canon(r) for r in results)
    best, n = counts.most_common(1)[0]
    if len(counts) > 1:
        log.warning("compile disagreement for %s: %d variants, picked one with %d votes", meta["id"], len(counts), n)
    if local is not None and _canon(local) != best:
        log.warning("LLM and local parser disagree on %s (using LLM)\n  text:  %s\n  llm:   %s\n  local: %s",
                    meta["id"], meta["text"], best, _canon(local))
    return json.loads(best)


async def compile_rule_body(meta: dict, deadline: float) -> dict:
    """Cached, de-duplicated compile of one rule text."""
    k = _key(meta["text"])
    if k in _cache:
        return _cache[k]
    if k in _inflight:
        return await asyncio.shield(_inflight[k])
    fut = asyncio.get_running_loop().create_future()
    _inflight[k] = fut
    try:
        body = await _compile_text(meta, deadline)
        _cache[k] = body
        _save_cache()
        fut.set_result(body)
        return body
    except Exception as e:
        fut.set_exception(e)
        fut.exception()  # mark retrieved
        raise
    finally:
        _inflight.pop(k, None)


async def compile_ruleset(rules_json: dict, budget_s: float | None = None) -> Ruleset:
    """Compile a whole ruleset. Raises CompileError if any rule fails.

    Disabled rules are still compiled (cheap, and their text is in the ruleset),
    but a disabled rule that fails to compile does not fail the ruleset.
    """
    budget = budget_s if budget_s is not None else float(_cfg("COMPILE_BUDGET_S", "6.0"))
    deadline = time.monotonic() + budget
    metas = rules_json["rules"]
    results = await asyncio.gather(*[compile_rule_body(m, deadline) for m in metas], return_exceptions=True)
    compiled = []
    for meta, res in zip(metas, results):
        if isinstance(res, BaseException):
            if meta["enabled"]:
                raise CompileError(str(res))
            continue
        compiled.append(normalize_rule(meta, res))
    return Ruleset(rules_json["version"], dict(rules_json["default"]), compiled)


def prefetch(rules_json: dict):
    """Start compiling a ruleset as soon as it arrives, even if it waits in the buffer."""
    budget = float(_cfg("COMPILE_BUDGET_S", "6.0"))
    deadline = time.monotonic() + budget
    for m in rules_json.get("rules", []):
        if _key(m["text"]) not in _cache and _key(m["text"]) not in _inflight:
            t = asyncio.ensure_future(compile_rule_body(m, deadline))
            t.add_done_callback(lambda f: f.exception())  # don't warn on unretrieved errors


def seed_cache(text: str, body: dict):
    """For tests: pre-load a compiled rule body for a text."""
    _cache[_key(text)] = body


def _load_cache():
    """Compiled rules survive restarts (keyed by compiler version + text)."""
    if not _CACHE_FILE or not os.path.exists(_CACHE_FILE):
        return
    try:
        with open(_CACHE_FILE, encoding="utf-8") as f:
            _cache.update(json.load(f))
        log.info("loaded %d cached rule compilations", len(_cache))
    except (OSError, ValueError) as e:
        log.warning("could not load rule cache: %s", e)


def _save_cache():
    if not _CACHE_FILE:
        return
    try:
        tmp = _CACHE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_cache, f, ensure_ascii=False)
        os.replace(tmp, _CACHE_FILE)
    except OSError as e:
        log.warning("could not save rule cache: %s", e)


_load_cache()
