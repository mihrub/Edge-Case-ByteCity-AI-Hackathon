"""Money pipeline, holds, capacity, freeze, verdicts, INTERNAL transfers, compile failure."""
from tests.conftest import Night, post, rule, ruleset, start, ts

ALWAYS = {"all": []}


async def test_hold_reserves_and_fraud_releases(client):
    n = Night(rules=ruleset(rule(ALWAYS, "HOLD", "MULE_ACTIVITY")))
    await start(client, n)
    s, held = await post(client, n.transfer(ts(22, 10), 30000))
    assert held["decision"] == "HOLD" and held["balance_after"] == 70000
    await post(client, n.verdict(ts(22, 20), 2, "FRAUD"))
    s, nxt = await post(client, n.salary(ts(22, 30), 1))
    assert nxt["balance_after"] == 100001


async def test_legit_captures_and_credits_internal_receiver(client):
    n = Night(rules=ruleset(rule(ALWAYS, "HOLD", "MULE_ACTIVITY")))
    await start(client, n)
    await post(client, n.transfer(ts(22, 10), 30000, rail="INTERNAL", payee="A-2"))
    await post(client, n.verdict(ts(22, 20), 2, "LEGIT"))
    await post(client, n.verdict(ts(22, 21), 2, "LEGIT"))   # already resolved: no effect
    s, a1 = await post(client, n.salary(ts(22, 30), 1, acc="A-1"))
    s, a2 = await post(client, n.salary(ts(22, 31), 1, acc="A-2"))
    assert a1["balance_after"] == 70001 and a2["balance_after"] == 35001


async def test_approved_internal_transfer_credits_immediately(client):
    n = Night()
    await start(client, n)
    await post(client, n.transfer(ts(22, 10), 1000, rail="INTERNAL", payee="A-2"))
    s, a2 = await post(client, n.salary(ts(22, 11), 1, acc="A-2"))
    assert a2["balance_after"] == 6001


async def test_hold_capacity_per_dhaka_hour(client):
    n = Night(rules=ruleset(rule(ALWAYS, "HOLD", "MULE_ACTIVITY", rid="R-H")), capacity=1)
    await start(client, n)
    _, a = await post(client, n.transfer(ts(22, 10), 100))
    _, b = await post(client, n.transfer(ts(22, 59, 59), 100))
    _, c = await post(client, n.transfer(ts(23, 0), 100))
    assert a["decision"] == "HOLD"
    assert b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert b["matched_rules"] == ["R-H"]
    assert c["decision"] == "HOLD"


async def test_freeze_then_frozen_account(client):
    n = Night(rules=ruleset(rule({"fact": "event.amount", "op": "gte", "value": 50000},
                                 "DECLINE", "ACCOUNT_TAKEOVER", freeze=True, stop=True)))
    await start(client, n)
    _, d = await post(client, n.transfer(ts(22, 10), 60000))
    assert d["decision"] == "DECLINE" and d["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert d["balance_after"] == 100000
    _, f = await post(client, n.transfer(ts(22, 11), 10))
    assert f["reason_codes"] == ["ACCOUNT_FROZEN"] and f["matched_rules"] == [] and f["actions"] == []
    _, s = await post(client, n.salary(ts(22, 12), 5))
    assert s["decision"] == "APPROVE" and s["balance_after"] == 100005


async def test_fraud_verdict_marks_payee_confirmed(client):
    r = rule({"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}, "DECLINE", "MULE_ACTIVITY")
    n = Night(rules=ruleset(r))
    await start(client, n)
    await post(client, n.transfer(ts(22, 10), 100, payee="X-BAD"))
    await post(client, n.verdict(ts(22, 11), 2, "FRAUD"))
    _, d = await post(client, n.transfer(ts(22, 12), 100, payee="X-BAD"))
    assert d["decision"] == "DECLINE" and d["facts"] == {"counterparty.confirmed_fraud": True}


async def test_failed_session_start_compile_uses_default(client):
    n = Night(rules=ruleset({"id": "R-X", "priority": 1, "enabled": True, "text": "never seeded"},
                            default=("HOLD", "NONE")))
    status, body = await post(client, n.start())
    assert (status, body) == (422, {"error": "COMPILATION_FAILED"})
    assert await post(client, n.start()) == (422, {"error": "COMPILATION_FAILED"})  # duplicate
    _, t = await post(client, n.transfer(ts(22, 10), 100))
    assert t["decision"] == "HOLD" and t["matched_rules"] == []


async def test_failed_rules_update_keeps_previous_ruleset(client):
    n = Night(rules=ruleset(rule(ALWAYS, "DECLINE", "CARD_TESTING", rid="R-OLD")))
    await start(client, n)
    upd = n.ev("RULES_UPDATE", ts(22, 5), rules=ruleset({"id": "R-X", "priority": 1, "enabled": True,
                                                          "text": "never seeded either"}))
    assert await post(client, upd) == (422, {"error": "COMPILATION_FAILED"})
    _, t = await post(client, n.transfer(ts(22, 10), 100))
    assert t["matched_rules"] == ["R-OLD"]


async def test_unseeded_text_compiles_with_local_parser(client):
    """No LLM in tests: a §1.7 text still compiles through the deterministic parser."""
    text = ("If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM "
            "was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking "
            "the rest.")
    n = Night(rules=ruleset({"id": "R-ATO-03", "priority": 20, "enabled": True, "text": text}))
    await start(client, n)
    await post(client, n.login(ts(22, 0), False))
    await post(client, n.login(ts(22, 10), False))
    await post(client, n.simple("SIM_SWAP", ts(22, 20)))
    _, b = await post(client, n.transfer(ts(22, 30), 100))
    assert b["decision"] == "HOLD" and b["matched_rules"] == ["R-ATO-03"]
    assert b["facts"] == {"f.failed_logins_45m": 2, "f.mins_since_sim_swap": 10}
