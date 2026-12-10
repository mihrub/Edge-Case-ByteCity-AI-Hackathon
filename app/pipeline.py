"""Processing one in-order event (Problem Statement §10). Called only by Session._run."""
import logging

from app.explain import explain
from app.facts import FactContext
from app.rules import compiler
from app.rules.engine import Ruleset, run_rules
from app.session import Hold, Session
from app.timeutil import dhaka_hour_key, parse_ts
from app.validation import MONEY_IN, MONEY_OUT

log = logging.getLogger("nightwatch.pipeline")

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def ack():
    return 200, dict(ACK, reason_codes=["NONE"], matched_rules=[], actions=[])


async def _compile(session: Session, rules_json: dict) -> bool:
    try:
        session.ruleset = await compiler.compile_ruleset(rules_json)
        log.info("session %s: ruleset %s compiled: %s", session.id, rules_json.get("version"),
                 [(r["id"], r["when"], r["then"], r["stop"]) for r in session.ruleset.rules])
        return True
    except Exception as e:
        log.error("session %s: ruleset %s failed to compile: %s", session.id, rules_json.get("version"), e)
        return False


async def process(session: Session, ev: dict):
    t = parse_ts(ev["ts"])
    typ = ev["type"]
    try:
        if typ == "SESSION_START":
            return await _session_start(session, ev)
        if typ == "RULES_UPDATE":
            ok = await _compile(session, ev["rules"])  # failure keeps the previous ruleset (§1.8)
            return ack() if ok else (422, {"error": "COMPILATION_FAILED"})
        if typ == "ANALYST_VERDICT":
            _verdict(session, ev)
            return ack()
        if typ in MONEY_IN:
            return _money_in(session, ev)
        if typ in MONEY_OUT:
            return _money_out(session, ev, t)
        return ack()
    finally:
        session.processed[ev["seq"]] = ev
        session.history.append((ev, t))


async def _session_start(session: Session, ev: dict):
    cfg = ev["config"]
    b = session.bank
    for a in cfg["accounts"]:
        b.available[a["account_id"]] = a["balance"]
        b.customer_of[a["account_id"]] = a["customer_id"]
    b.hold_capacity = cfg["hold_capacity_per_hour"]
    if await _compile(session, cfg["rules"]):
        return ack()
    # §1.8: the night exists with no rules; every rule-engine event gets the default.
    session.ruleset = Ruleset(cfg["rules"]["version"], dict(cfg["rules"]["default"]), [])
    return 422, {"error": "COMPILATION_FAILED"}


def _money_in(session: Session, ev: dict):
    b = session.bank
    b.available[ev["account_id"]] += ev["amount"]  # credited even into a frozen account
    body = {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
            "balance_after": b.available[ev["account_id"]], "facts": {}}
    body["explanation"] = explain(ev, body, [])
    return 200, body


def _money_out(session: Session, ev: dict, t: int):
    b = session.bank
    acc, amount = ev["account_id"], ev["amount"]

    def respond(decision, reasons, matched=(), actions=(), facts=None):
        body = {"decision": decision, "reason_codes": list(reasons),
                "matched_rules": [r["id"] for r in matched], "actions": list(actions),
                "balance_after": b.available[acc], "facts": facts or {}}
        body["explanation"] = explain(ev, body, list(matched))
        return 200, body

    # Step 2: frozen.  Step 3: funds.
    if acc in b.frozen:
        return respond("DECLINE", ["ACCOUNT_FROZEN"])
    if b.available[acc] < amount:
        return respond("DECLINE", ["INSUFFICIENT_FUNDS"])

    # Step 4: rule engine.
    ruleset = session.ruleset
    ctx = FactContext(ev, t, session.history, b.available[acc], b.confirmed_fraud)
    result = run_rules(ruleset, ctx)
    decision, reasons = result.decision, result.reason_codes

    # Step 5: hold capacity (per Dhaka clock hour of the event's ts).
    hour = dhaka_hour_key(ev["ts"])
    if decision == "HOLD":
        if b.hold_count.get(hour, 0) >= b.hold_capacity:
            decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
        else:
            b.hold_count[hour] = b.hold_count.get(hour, 0) + 1

    # Step 6: freeze.
    actions = []
    if decision == "DECLINE" and any(r["then"]["decision"] == "DECLINE" and r["then"]["freeze"]
                                     for r in result.matched):
        b.frozen.add(acc)
        actions = [{"type": "FREEZE", "account_id": acc}]

    # Step 7: apply the money effect.
    receiver = None
    if ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL":
        receiver = ev["counterparty"]["account_id"]
    if decision == "APPROVE":
        b.available[acc] -= amount
        if receiver is not None:
            b.available[receiver] += amount
    elif decision == "HOLD":
        b.available[acc] -= amount
        b.holds[ev["seq"]] = Hold(ev["seq"], acc, amount, receiver)
    return respond(decision, reasons, result.matched, actions, result.facts)


def _verdict(session: Session, ev: dict):
    b = session.bank
    ref, verdict = ev["ref_seq"], ev["verdict"]
    hold = b.holds.get(ref)
    if hold is not None and hold.open:
        hold.open = False
        if verdict == "FRAUD":
            b.available[hold.account_id] += hold.amount       # released
        elif hold.receiver is not None:
            b.available[hold.receiver] += hold.amount         # captured; credit INTERNAL receiver
    target = session.processed.get(ref)
    if verdict == "FRAUD" and target is not None and target["type"] == "TRANSFER":
        b.confirmed_fraud.add(target["counterparty"]["account_id"])
