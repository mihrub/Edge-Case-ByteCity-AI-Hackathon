"""Rule evaluation semantics, facts echo and features over history."""
from app.features import MISSING
from app.rules.ast import eval_leaf
from tests.conftest import Night, post, rule, ruleset, start, ts


def test_operator_type_strictness():
    assert eval_leaf("eq", True, True)
    assert not eval_leaf("eq", True, 1)
    assert not eval_leaf("neq", MISSING, 5)
    assert not eval_leaf("neq", "5", 5)
    assert not eval_leaf("not_in", MISSING, ["A"])
    assert eval_leaf("not_in", "B", ["A", 1])
    assert not eval_leaf("in", 5, [])
    assert eval_leaf("not_in", 5, [])
    assert not eval_leaf("gte", True, 0)
    assert eval_leaf("is_missing", MISSING, None)
    assert eval_leaf("contains_any", "Invest BONUS now", ["bonus"])
    assert eval_leaf("contains_any", "x", [""])
    assert not eval_leaf("contains_any", 5, ["5"])
    assert not eval_leaf("contains_any", "x", [])


async def test_priority_id_order_stop_and_disabled(client):
    always = {"all": []}
    rules = ruleset(
        rule(always, "HOLD", "MULE_ACTIVITY", priority=5, rid="R-B"),
        rule(always, "HOLD", "CARD_TESTING", priority=5, rid="R-A"),
        rule(always, "DECLINE", "ACCOUNT_TAKEOVER", priority=1, enabled=False, rid="R-OFF"),
        rule(always, "DECLINE", "SOCIAL_ENGINEERING_SCAM", priority=7, stop=True, rid="R-STOP"),
        rule(always, "DECLINE", "DORMANT_REACTIVATION", priority=9, rid="R-AFTER"),
    )
    n = Night(rules=rules)
    await start(client, n)
    _, b = await post(client, n.transfer(ts(22, 10), 100))
    assert b["matched_rules"] == ["R-A", "R-B", "R-STOP"]
    assert b["decision"] == "DECLINE"


async def test_not_turns_missing_into_true(client):
    r = rule({"not": {"fact": "event.memo", "op": "contains_any", "value": ["gift"]}}, "HOLD", "MULE_ACTIVITY")
    n = Night(rules=ruleset(r))
    await start(client, n)
    _, b = await post(client, n.transfer(ts(22, 10), 100))  # memo absent
    assert b["decision"] == "HOLD"


async def test_facts_echo_only_enabled_rules_and_nulls(client):
    rules = ruleset(
        rule({"all": [{"fact": "f.tr_max_60m", "op": "gte", "value": 1},
                      {"fact": "event.amount", "op": "gte", "value": 1},
                      {"fact": "unknown.risk_score", "op": "gte", "value": 1}]}),
        rule({"fact": "f.out_count_10m", "op": "gte", "value": 1}, enabled=False),
    )
    n = Night(rules=rules)
    await start(client, n)
    _, b = await post(client, n.transfer(ts(22, 10), 100))
    assert b["facts"] == {"f.tr_max_60m": None, "unknown.risk_score": None}


async def test_feature_sees_history_from_before_rules_update(client):
    n = Night()
    await start(client, n)
    await post(client, n.login(ts(22, 0), False))
    await post(client, n.login(ts(22, 30), False))
    await post(client, n.simple("SIM_SWAP", ts(22, 40)))
    r = rule({"fact": "f.failed_logins_45m", "op": "gte", "value": 2}, "HOLD", "ACCOUNT_TAKEOVER")
    await post(client, n.ev("RULES_UPDATE", ts(22, 41), rules=ruleset(r, version="R-2")))
    _, b = await post(client, n.transfer(ts(22, 45), 100))
    # 22:00 is exactly 45 minutes before 22:45: both ends of the window count
    assert b["facts"]["f.failed_logins_45m"] == 2 and b["decision"] == "HOLD"


async def test_windows_inclusion_and_current_event(client):
    names = ["f.out_count_10m", "f.out_sum_30m_inc", "f.mins_since_out", "f.agents_90m", "f.cash_max_45m",
             "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg", "account.balance",
             "counterparty.is_new", "f.last_out_memo"]
    r = rule({"all": [{"fact": f, "op": "is_missing", "value": None} for f in names]})
    n = Night(rules=ruleset(r))
    await start(client, n)
    await post(client, n.cashout(ts(22, 0), 1000, agent="AG-1", memo="cash"))
    await post(client, n.cashout(ts(22, 5), 2000, agent="AG-2"))
    _, b = await post(client, n.cashout(ts(22, 10), 3000, agent="AG-1"))
    f = b["facts"]
    assert f["f.out_count_10m"] == 2          # 22:00 and 22:05, both in [22:00, 22:10]
    assert f["f.out_sum_30m_inc"] == 6000     # includes the current event
    assert f["f.mins_since_out"] == 5
    assert f["f.agents_90m"] == 2             # AG-1, AG-2 (current AG-1 again)
    assert f["f.cash_max_45m"] == 2000
    assert f["txn.hour"] == 22
    assert f["txn.geo_is_home"] is False      # Dhaka vs Rajshahi
    assert f["txn.amount_pct_of_monthly_avg"] == 10
    assert f["account.balance"] == 97000
    assert f["counterparty.is_new"] is None   # not a transfer
    assert f["f.last_out_memo"] is None       # latest earlier one (22:05) has no memo


async def test_beneficiary_add_and_first_seen_days(client):
    r = rule({"all": [{"fact": "counterparty.mins_since_beneficiary_add", "op": "is_missing", "value": None},
                      {"fact": "counterparty.first_seen_days", "op": "is_missing", "value": None}]})
    n = Night(rules=ruleset(r))
    await start(client, n)
    await post(client, n.simple("BENEFICIARY_ADD", ts(22, 0),
                                beneficiary={"account_id": "X-9", "bank": "B", "name": "N"}))
    _, b = await post(client, n.transfer(ts(22, 30, 59), 100, first_seen="2026-12-01"))
    assert b["facts"] == {"counterparty.mins_since_beneficiary_add": 30, "counterparty.first_seen_days": 9}


async def test_reasons_come_only_from_rules_with_the_winning_decision(client):
    """Organiser clarification: strictest decision wins (DECLINE > HOLD > APPROVE);
    reason_codes keep only the reasons of matched rules with that decision,
    while matched_rules still lists every matched rule in evaluation order."""
    always = {"all": []}
    rules = ruleset(
        rule(always, "HOLD", "MULE_ACTIVITY", priority=1, rid="R-1"),
        rule(always, "DECLINE", "ACCOUNT_TAKEOVER", priority=2, rid="R-2"),
        rule(always, "APPROVE", "NONE", priority=3, rid="R-3"),
        rule(always, "DECLINE", "CARD_TESTING", priority=4, rid="R-4"),
        rule(always, "DECLINE", "ACCOUNT_TAKEOVER", priority=5, rid="R-5"),
    )
    n = Night(rules=rules)
    await start(client, n)
    _, b = await post(client, n.transfer(ts(22, 10), 100))
    assert b["decision"] == "DECLINE"
    assert b["matched_rules"] == ["R-1", "R-2", "R-3", "R-4", "R-5"]
    assert b["reason_codes"] == ["ACCOUNT_TAKEOVER", "CARD_TESTING"]


async def test_hold_wins_over_approve_and_keeps_only_hold_reasons(client):
    always = {"all": []}
    rules = ruleset(
        rule(always, "APPROVE", "NONE", priority=1, rid="R-1"),
        rule(always, "HOLD", "MULE_ACTIVITY", priority=2, rid="R-2"),
    )
    n = Night(rules=rules)
    await start(client, n)
    _, b = await post(client, n.transfer(ts(22, 10), 100))
    assert (b["decision"], b["reason_codes"]) == ("HOLD", ["MULE_ACTIVITY"])


async def test_none_is_dropped_when_another_reason_is_present(client):
    """Organiser clarification: when several reason codes include NONE, leave NONE out."""
    always = {"all": []}
    cases = [
        # (rules as (decision, reason), expected decision, expected reason_codes)
        ([("APPROVE", "NONE"), ("APPROVE", "MULE_ACTIVITY")], "APPROVE", ["MULE_ACTIVITY"]),
        ([("HOLD", "CARD_TESTING"), ("HOLD", "NONE")], "HOLD", ["CARD_TESTING"]),
        ([("DECLINE", "NONE"), ("DECLINE", "ACCOUNT_TAKEOVER"), ("DECLINE", "NONE")], "DECLINE", ["ACCOUNT_TAKEOVER"]),
        ([("APPROVE", "NONE"), ("APPROVE", "NONE")], "APPROVE", ["NONE"]),       # only NONE: keep one
    ]
    for rs, decision, reasons in cases:
        rules = ruleset(*(rule(always, d, r, priority=i, rid=f"R-{i}") for i, (d, r) in enumerate(rs)))
        n = Night(rules=rules)
        await start(client, n)
        _, b = await post(client, n.transfer(ts(22, 10), 100))
        assert (b["decision"], b["reason_codes"]) == (decision, reasons), rs
        assert b["matched_rules"] == [f"R-{i}" for i in range(len(rs))]
