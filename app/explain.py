"""Deterministic explanation strings for money events (not scored, but required)."""


def _fmt(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def explain(ev: dict, body: dict, matched: list) -> str:
    decision = body["decision"]
    reasons = body["reason_codes"]
    if reasons == ["ACCOUNT_FROZEN"]:
        return f"DECLINE: account {ev['account_id']} is frozen."
    if reasons == ["INSUFFICIENT_FUNDS"]:
        return f"DECLINE: available balance is lower than the amount {ev['amount']}."
    if ev["type"] in ("SALARY_CREDIT", "REMITTANCE_IN"):
        return f"APPROVE: {ev['amount']} credited to {ev['account_id']}."
    facts = body.get("facts") or {}
    fact_txt = ", ".join(f"{k}={_fmt(v)}" for k, v in facts.items())
    if reasons == ["HOLD_CAPACITY_EXCEEDED"]:
        ids = ", ".join(r["id"] for r in matched)
        return f"APPROVE: rules {ids} said HOLD but this hour's analyst capacity is used up; facts: {fact_txt}."
    if not matched:
        return f"{decision} by default ({', '.join(reasons)}); no rule matched; facts: {fact_txt}."
    ids = ", ".join(r["id"] for r in matched)
    return f"{decision} by {ids} ({', '.join(reasons)}); facts: {fact_txt}."
