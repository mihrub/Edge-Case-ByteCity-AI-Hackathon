"""Compiled-rule AST (Rule Language §1.1–1.4): strict validation and evaluation.

compiled rule = {"id", "when": condition, "then": {"decision","reason","freeze"}, "stop"}
condition     = {"fact","op","value"} | {"all":[...]} | {"any":[...]} | {"not": c}
"""
import unicodedata

from app.features import MISSING
from app.validation import DECISIONS, REASONS

OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
NUMERIC_OPS = {"gt", "gte", "lt", "lte"}
LIST_OPS = {"in", "not_in", "contains_any"}
MAX_DEPTH = 12


class BadAST(Exception):
    pass


def _norm_value(v):
    """Whole-number floats from the LLM become ints; anything else stays as-is."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, list):
        return [_norm_value(x) for x in v]
    return v


def normalize_condition(c, depth=0) -> dict:
    """Validate a condition and return a cleaned copy. Raises BadAST."""
    if depth > MAX_DEPTH or not isinstance(c, dict):
        raise BadAST(f"bad condition node: {c!r}")
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        if set(c) != {k} or not isinstance(c[k], list):
            raise BadAST(f"bad {k} node: {c!r}")
        return {k: [normalize_condition(x, depth + 1) for x in c[k]]}
    if "not" in c:
        if set(c) != {"not"}:
            raise BadAST(f"bad not node: {c!r}")
        return {"not": normalize_condition(c["not"], depth + 1)}
    if "fact" not in c or "op" not in c:
        raise BadAST(f"leaf without fact/op: {c!r}")
    fact, op = c["fact"], c["op"]
    if not isinstance(fact, str) or not fact or op not in OPS:
        raise BadAST(f"bad leaf: {c!r}")
    value = _norm_value(c.get("value"))
    if op in NUMERIC_OPS and type(value) is not int:
        raise BadAST(f"numeric op needs an integer value: {c!r}")
    if op in LIST_OPS and not isinstance(value, list):
        raise BadAST(f"{op} needs an array value: {c!r}")
    if op == "contains_any" and not all(isinstance(x, str) for x in value):
        raise BadAST(f"contains_any needs strings: {c!r}")
    if op in ("eq", "neq") and (isinstance(value, (list, dict)) or "value" not in c):
        raise BadAST(f"{op} needs a scalar value: {c!r}")
    return {"fact": fact.strip(), "op": op, "value": value}


def normalize_rule(meta: dict, body: dict) -> dict:
    """meta: the JSON rule (id, priority, enabled). body: LLM output for its text."""
    if not isinstance(body, dict):
        raise BadAST("rule body is not an object")
    then = body.get("then")
    if not isinstance(then, dict):
        raise BadAST("missing then")
    decision, reason = then.get("decision"), then.get("reason")
    freeze = then.get("freeze", False)
    if decision not in DECISIONS or reason not in REASONS or not isinstance(freeze, bool):
        raise BadAST(f"bad then: {then!r}")
    if freeze and decision != "DECLINE":
        raise BadAST("freeze only allowed on DECLINE")
    stop = body.get("stop")
    if not isinstance(stop, bool):
        raise BadAST("stop must be a boolean")
    return {
        "id": meta["id"], "priority": meta["priority"], "enabled": meta["enabled"],
        "when": normalize_condition(body.get("when")),
        "then": {"decision": decision, "reason": reason, "freeze": freeze},
        "stop": stop,
    }


def facts_of(cond: dict, out: list):
    """Collect leaf fact names in order of appearance (no duplicates)."""
    if "all" in cond or "any" in cond:
        for c in cond.get("all", cond.get("any")):
            facts_of(c, out)
    elif "not" in cond:
        facts_of(cond["not"], out)
    elif cond["fact"] not in out:
        out.append(cond["fact"])
    return out


# ---- evaluation (§1.3, §1.4): every condition is exactly true or false

def _is_num(v):
    return type(v) is int or type(v) is float


def _same_type(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool)
    if _is_num(a) and _is_num(b):
        return True
    return type(a) is type(b)


def _eq(a, b):
    return _same_type(a, b) and a == b


def _fold(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(op, fact_val, value) -> bool:
    if op == "is_missing":
        return fact_val is MISSING or fact_val is None
    if fact_val is MISSING or fact_val is None:
        return False
    if op == "eq":
        return _eq(fact_val, value)
    if op == "neq":
        return _same_type(fact_val, value) and fact_val != value
    if op in NUMERIC_OPS:
        if not _is_num(fact_val) or isinstance(fact_val, bool):
            return False
        return {"gt": fact_val > value, "gte": fact_val >= value,
                "lt": fact_val < value, "lte": fact_val <= value}[op]
    if op == "in":
        return any(_eq(fact_val, x) for x in value)
    if op == "not_in":
        if isinstance(fact_val, (list, dict)):
            return False
        return not any(_eq(fact_val, x) for x in value)
    if op == "contains_any":
        if not isinstance(fact_val, str):
            return False
        f = _fold(fact_val)
        return any(isinstance(x, str) and _fold(x) in f for x in value)
    return False


def evaluate(cond: dict, get_fact) -> bool:
    if "all" in cond:
        return all(evaluate(c, get_fact) for c in cond["all"])
    if "any" in cond:
        return any(evaluate(c, get_fact) for c in cond["any"])
    if "not" in cond:
        return not evaluate(cond["not"], get_fact)
    return eval_leaf(cond["op"], get_fact(cond["fact"]), cond["value"])
