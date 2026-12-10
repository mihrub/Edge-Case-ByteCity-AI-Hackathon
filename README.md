# Night Watch — Team Edge-Case

Byte City AI Hackathon, RUET CSE Fest 2K27, Mission 01. A real-time fraud-rule engine: one HTTP service that keeps each simulated banking night in order, keeps every balance right, compiles the risk desk's spoken-English rules into exact rules, and answers every event synchronously.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | `{"status":"ok"}` |
| POST | `/decide` | One event in, one decision out (Problem Statement §7–§8) |

## Setup

The run scripts create a virtual environment in `.venv` on first use, install `requirements.txt` into it, create `.env` from `.env.example`, and start the server:

```powershell
.\run.ps1            # Windows PowerShell   (test | replay | setup | serve -Port 9000 | serve -NoLLM)
```
```bash
./run.sh             # Linux / macOS / Git Bash   (test | replay [port] | setup | serve [port]; NO_LLM=1)
```

Manual setup, if you prefer:

```bash
python -m venv .venv
.venv\Scripts\Activate.ps1        # Windows PowerShell
source .venv/bin/activate         # Linux / macOS
pip install -r requirements.txt
cp .env.example .env              # then set LLM_API_KEY (optional: the offline parser works without it)
python -m uvicorn app.main:app --port 8000 --workers 1
```

`.venv` is gitignored: each person builds their own. `.env` is gitignored too: copy `.env.example` and put in your own key, never commit it.

The official spec folder (`BYTECITY_AIHackathon_RUET_CSEFEST_2K27/`, from the contest zip) is not in the repo. Unzip it **next to** this repo, because `scripts/replay_night0.py` looks for `../BYTECITY_AIHackathon_RUET_CSEFEST_2K27/problem_set/Night_Watch_Night_0.json` (or pass `--file`). Always use **one worker**, because each night's state lives in process memory.

## Tests

```bash
pytest                                              # offline suite, no network
pytest tests/test_ordering.py::test_rush_of_30_debits_never_overspends   # one test
python scripts/replay_night0.py                     # Night 0 vs a running server (default http://127.0.0.1:8000)
python scripts/replay_night0.py --base-url https://<deployed-url>
python scripts/compile_check.py [-k name]           # LLM compiler vs tests/rule_cases.py (uses the API quota)
python scripts/mock_grader.py [-v] [--base-url URL]  # 10 hidden-style nights, hand-derived answers, §11 score
python scripts/load_test.py [--nights 20] [--pid N]  # p50/p95/p99/max latency, errors, server memory
bash test.sh --host 127.0.0.1 --port 8000 [-v]       # black-box API contract suite (needs curl and jq)
pytest tests/test_local_parser.py                   # deterministic parser vs tests/rule_cases.py
```

Tests never call the LLM. `tests/conftest.py::rule()` pre-seeds the compiler cache with a compiled body for each test rule.

## How it works

```
POST /decide ─► app/main.py        parse raw body, validation.py (400s), UNKNOWN_SESSION / UNKNOWN_ACCOUNT
                    │
                    ▼
              app/session.py       per-night sequencer: buffer by seq, gap timeout → skip, duplicates,
                    │              PAYLOAD_MISMATCH / STALE_SEQ, one runner task per night
                    ▼
              app/pipeline.py      money pipeline §10.2 (credit, frozen, funds, rules, capacity, freeze, apply),
                    │              holds and analyst verdicts, SESSION_START / RULES_UPDATE
                    ▼
              app/rules/engine.py  run enabled rules (priority, id), stop flag, combine(), facts echo
              app/rules/ast.py     strict AST validation + evaluator (typed operators, missing = false)
              app/facts.py         event.*, built-in facts
              app/features.py      every f.* feature, one table row each, computed from the night's history
              app/rules/compiler.py  English → AST via Gemini (JSON only, validated, cached, model fallback)
              app/rules/prompt.py    the compiler's system prompt: rule language + keyword table
              app/rules/local_parser.py  deterministic §1.7 parser: fallback when the LLM fails
```

Design rules:
- Different nights run concurrently, while events within a night are strictly sequential. There is no global lock.
- The LLM only proposes a JSON AST for rule text. It never decides a transaction, and nothing it returns is executed. Ordering, money, facts and explanations are deterministic code.
- Integer Taka only.
- Compiled rules are cached by text, both in memory and in `.rule_cache.json`, so a restart doesn't re-spend API quota.
- Two compilers. The LLM is primary. The deterministic parser (`local_parser.py`) is used whenever the LLM fails, is rate limited, or takes longer than `LLM_SOFT_BUDGET_S` while the parser already has an answer. When both answer and they differ, the log says `LLM and local parser disagree`. Those lines show exactly which phrasing to add to `tests/rule_cases.py`.

## Environment

| Var | Default | Meaning |
|---|---|---|
| `LLM_API_KEY` | (none) | Gemini API key. Must be billing-enabled for grading: the free tier allows 20 requests per model per day. |
| `LLM_MODEL` | `gemini-3.5-flash,gemini-3.6-flash,gemini-3-flash-preview` | Tried in order. A rate-limited model is rested for its retry delay. |
| `LLM_THINKING` | `low` | Gemini thinking level. |
| `LLM_VOTES` | `1` | Parallel samples per rule, combined by majority vote. |
| `COMPILE_BUDGET_S` | `6.0` | Compile time budget per ruleset (the grader allows 8 s per request). |
| `COMPILER_MODE` | `llm_first` | `local_first` uses the parser whenever it understands the text, and the LLM only for the rest. |
| `LLM_SOFT_BUDGET_S` | `3.0` | When the parser has an answer, how long to wait for the LLM before using the parser's result. |
| `RULE_CACHE_FILE` | `.rule_cache.json` | Disk cache of compiled rules. Empty disables it. |

## Deployment

The `Dockerfile` runs uvicorn with one worker on `$PORT`. `railway.json` sets one replica, a `/health` check, and restart always. Set `LLM_API_KEY` in the host's environment, never in the repo. After deploying, run `python scripts/replay_night0.py --base-url https://<url>`.

The service must stay up **and unchanged** until 14 Dec 2026, 10 PM. Redeploying after the deadline sets the score to zero.

## Open work items (pick one, write a test first)

1. **Rule phrasings**: `tests/rule_cases.py` holds about 80 texts with hand-compiled bodies. `pytest tests/test_local_parser.py` checks the parser against them, and `scripts/compile_check.py` checks the LLM. Write new phrasings the desk could plausibly use (§1.7), add them, and fix `local_parser.py` or `prompt.py` until they pass. The parser must return `None` rather than guess.
2. ~~`combine()`~~ settled by the organisers: the strictest decision wins (DECLINE > HOLD > APPROVE), and `reason_codes` keep only the reasons of matched rules with that decision. `matched_rules` still lists every matched rule.
3. **Feature audit**: check every row of `FEATURES` in `app/features.py` against Rule Language §2: window, key, whether the current event counts, and the empty value.
4. **Validation edge cases**: decide which "impossible values" count as `INVALID_FIELD`, then add tests.

## Credits and AI tools

- FastAPI, Uvicorn, httpx, python-dotenv, pytest and pytest-asyncio (open source).
- Google Gemini API (Gemini 3.x Flash) compiles the English rule text.
- AI coding assistant: Claude Code (Anthropic, Claude Opus 5.5).
