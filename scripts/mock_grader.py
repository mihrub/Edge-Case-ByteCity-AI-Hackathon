"""Mock grader: plays hidden-style nights against a running service and scores it
with the Problem Statement §11 formula.

Usage:
  python scripts/mock_grader.py [--base-url http://127.0.0.1:8000] [-v]

These are NOT the official hidden nights (teams never see those). They are new
nights written from the two spec PDFs: other accounts, other rule wording, other
thresholds, other features. Every expected answer below was worked out by hand
from the spec, never by asking the service. Delivery follows §6: SESSION_START
alone, rush waves, out-of-order waves staggered by at most 100 ms, dropped
events, late copies at least 4 s after the gap, duplicates, and several nights
running at the same time.

Scoring (§11): each graded field is one check (status/error, decision,
reason_codes, matched_rules, actions, balance_after, every fact value).
Fact values count towards "Facts & features"; the other checks of a delivery
count towards that night's dimension. Dimension marks = marks x passed/total.
Consequences = average Taka score over fraud nights x 12, where a night's Taka
score is Saved_you / Saved_correct clamped to [0, 1] and
Saved = fraud held or declined - 1.5 x legitimate payments held or declined.

Unlike the real grader, later answers are compared with this file's fixed
expectations, not re-derived from your own earlier answers, so one early
mistake can also fail later checks of the same night.
"""
import argparse
import asyncio
import copy
import json
import random
import sys
import uuid

import httpx

MARKS = {"Facts & features": 18, "Rule engine": 14, "Concurrency": 12, "Out-of-order handling": 12,
         "Consequences (Taka)": 12, "Ledger": 10, "Idempotency": 9, "Validation": 7, "Isolation": 6}
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
DAY = "2026-12-11"


# ---------------------------------------------------------------- builders
def T(hhmm: str, day: str = DAY) -> str:
    return f"{day}T{hhmm}:00+06:00"


def cust(cid, avg=30000, home="Dhaka", seg="SALARIED", age="26-35"):
    return {"id": cid, "segment": seg, "age_band": age, "account_age_days": 900,
            "last_active_days": 2, "avg_monthly_out": avg, "home_geo": home}


def ruleset(*rules, version="V-1"):
    return {"version": version, "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": list(rules)}


def R(rid, prio, text, enabled=True):
    return {"id": rid, "priority": prio, "enabled": enabled, "text": text}


def money(dec, reasons, rules, bal, facts=None, actions=None):
    b = {"decision": dec, "reason_codes": reasons, "matched_rules": rules, "actions": actions or [],
         "balance_after": bal}
    if facts is not None:
        b["facts"] = facts
    return b


def err(code, status=400):
    return {"_status": status, "error": code}


class Night:
    def __init__(self, name, dimension, accounts, rules, cap=10):
        self.name, self.dimension = name, dimension
        self.sid = f"MOCK-{name}-{uuid.uuid4().hex[:6]}"
        self.waves = []          # list of (kind, [delivery...], opts)
        self.taka = []           # (seq, amount, is_fraud) for money-out events
        self.start = {"type": "SESSION_START", "seq": 1, "ts": T("00:30"), "config": {
            "night_start": T("00:30"), "night_end": T("05:00"), "hold_capacity_per_hour": cap,
            "gap_timeout_ms": 1500, "accounts": accounts, "rules": rules}}
        self.seq_wave(self.start, ACK)

    def ev(self, e):
        e = copy.deepcopy(e)
        e.setdefault("received_at", e["ts"])
        return {"session_id": self.sid, **e}

    def d(self, e, expect, dim=None, fraud=None, raw=None, note=""):
        if fraud is not None and e.get("type") in MONEY_OUT:
            self.taka.append((e["seq"], e["amount"], fraud))
        return {"event": self.ev(e) if e is not None else None, "raw": raw, "expect": expect,
                "dim": dim or self.dimension, "note": note}

    def seq_wave(self, e, expect, **kw):
        self.waves.append(("seq", [self.d(e, expect, **kw)], {}))

    def ooo(self, deliveries, spread_ms=100):
        self.waves.append(("ooo", deliveries, {"spread_ms": spread_ms}))

    def sleep(self, seconds):
        self.waves.append(("sleep", [], {"seconds": seconds}))

    def end(self, seq, ts):
        self.seq_wave({"type": "SESSION_END", "seq": seq, "ts": ts}, ACK)


def transfer(seq, ts, acct, c, amount, cp, fs=None, rail="NPSB", bank="Eastern Bank", memo=..., device="D-1",
             geo="Dhaka", name="Payee"):
    e = {"type": "TRANSFER", "seq": seq, "ts": ts, "customer": c, "account_id": acct, "amount": amount,
         "rail": rail, "device_id": device, "geo": geo,
         "counterparty": {"account_id": cp, "bank": bank, "name": name, "first_seen": fs}}
    if memo is not ...:
        e["memo"] = memo
    return e


def bill(seq, ts, acct, c, amount, cat="ELECTRICITY"):
    return {"type": "BILL_PAY", "seq": seq, "ts": ts, "customer": c, "account_id": acct, "amount": amount,
            "biller_category": cat}


def card(seq, ts, acct, c, amount, card_id, mode="ONLINE"):
    return {"type": "CARD_TXN", "seq": seq, "ts": ts, "customer": c, "account_id": acct, "amount": amount,
            "card_id": card_id, "merchant": {"id": "M-77", "category": "GAMING", "country": "BD"},
            "entry_mode": mode}


def cashout(seq, ts, acct, c, amount, agent, memo=..., geo="Dhaka"):
    e = {"type": "MFS_CASHOUT", "seq": seq, "ts": ts, "customer": c, "account_id": acct, "amount": amount,
         "agent_id": agent, "geo": geo}
    if memo is not ...:
        e["memo"] = memo
    return e


def salary(seq, ts, acct, c, amount):
    return {"type": "SALARY_CREDIT", "seq": seq, "ts": ts, "customer": c, "account_id": acct, "amount": amount,
            "source": "Acme Ltd"}


def remit(seq, ts, acct, c, amount):
    return {"type": "REMITTANCE_IN", "seq": seq, "ts": ts, "customer": c, "account_id": acct, "amount": amount,
            "source_country": "AE"}


def login(seq, ts, c, ok, device="D-1", geo="Dhaka"):
    return {"type": "LOGIN", "seq": seq, "ts": ts, "customer": c, "device_id": device, "geo": geo, "success": ok}


def verdict(seq, ts, ref, v):
    return {"type": "ANALYST_VERDICT", "seq": seq, "ts": ts, "ref_seq": ref, "verdict": v}


def update(seq, ts, rules):
    return {"type": "RULES_UPDATE", "seq": seq, "ts": ts, "rules": rules}


# ---------------------------------------------------------------- nights
def h1_rush():
    """Concurrency: 30 debits of 500 on a 10000 account in one wave, shuffled."""
    c = cust("C-101")
    n = Night("H1-rush", "Concurrency", [{"account_id": "A-101", "customer_id": "C-101", "balance": 10000}],
              ruleset(R("R-BIG", 10, "If the amount is more than 8000 Taka, hold it for the analysts as mule "
                                     "activity, and keep checking the rest.")))
    ds = []
    for s in range(2, 32):
        ts = f"{DAY}T01:{s:02d}:00+06:00"
        if s <= 21:   # 20 x 500 = 10000 fits exactly; seq order decides who gets it
            exp = money("APPROVE", ["NONE"], [], 10000 - 500 * (s - 1), facts={})
        else:
            exp = money("DECLINE", ["INSUFFICIENT_FUNDS"], [], 0)
        ds.append(n.d(bill(s, ts, "A-101", c, 500), exp))
    random.shuffle(ds)
    n.ooo(ds)
    n.end(32, T("02:00"))
    return n


def h2_out_of_order():
    """Out-of-order waves, a dropped seq (gap timeout), and its late copy."""
    c = cust("C-201")
    n = Night("H2-ooo", "Out-of-order handling", [{"account_id": "A-201", "customer_id": "C-201", "balance": 1000}],
              ruleset(R("R-VEL", 10, "If the account has already made 4 or more outgoing payments (transfers, MFS "
                                     "cash-outs, card payments or bill payments) in the 10 minutes before this one, "
                                     "hold it for the analysts as mule activity, and keep checking the rest.")))
    e2 = salary(2, T("01:00"), "A-201", c, 500)              # 1500
    e3 = bill(3, T("01:01"), "A-201", c, 1200)                # 300  (insufficient if run before seq 2)
    n.ooo([n.d(e3, money("APPROVE", ["NONE"], [], 300, facts={"f.out_count_10m": 0})),
           n.d(e2, money("APPROVE", ["NONE"], [], 1500))])
    e4 = bill(4, T("01:02"), "A-201", c, 200)                 # 100
    e5 = salary(5, T("01:03"), "A-201", c, 1000)              # 1100
    e6 = bill(6, T("01:04"), "A-201", c, 1000)                # 100
    n.ooo([n.d(e6, money("APPROVE", ["NONE"], [], 100, facts={"f.out_count_10m": 2})),
           n.d(e4, money("APPROVE", ["NONE"], [], 100, facts={"f.out_count_10m": 1})),
           n.d(e5, money("APPROVE", ["NONE"], [], 1100))])
    # seq 7 is lost: seq 8 waits gap_timeout_ms, then 7 is skipped. 7 never enters history.
    e7 = bill(7, T("01:05"), "A-201", c, 50)
    e8 = bill(8, T("01:06"), "A-201", c, 100)                 # out_count_10m = 3 (3,4,6) -> no hold
    n.seq_wave(e8, money("APPROVE", ["NONE"], [], 0, facts={"f.out_count_10m": 3}))
    n.sleep(4.2)
    n.seq_wave(e7, err("STALE_SEQ", 409), note="late copy of skipped seq 7")
    n.end(9, T("01:30"))
    return n


def h3_idempotency():
    c = cust("C-301")
    n = Night("H3-dup", "Idempotency", [{"account_id": "A-301", "customer_id": "C-301", "balance": 5000}],
              ruleset(R("R-1", 10, "Decline it as a social engineering scam when both the amount is at least 3000 "
                                   "Taka and the money is going to a payee the customer has never paid before. Once "
                                   "that matches, don't check any further rules.")))
    n.seq_wave(n.start, ACK, note="duplicate SESSION_START")
    e2 = transfer(2, T("01:00"), "A-301", c, 3000, "X-31")
    first = money("DECLINE", ["SOCIAL_ENGINEERING_SCAM"], ["R-1"], 5000, facts={"counterparty.is_new": True})
    n.seq_wave(e2, first)
    n.seq_wave(e2, first, note="duplicate after processing")
    n.seq_wave(update(3, T("01:05"), ruleset(version="V-2")), ACK)
    n.seq_wave(e2, first, note="duplicate after the rules changed: still the first answer")
    e4 = transfer(4, T("01:10"), "A-301", c, 1000, "X-32")
    e5 = bill(5, T("01:11"), "A-301", c, 500)
    exp5 = money("APPROVE", ["NONE"], [], 3500, facts={})
    n.ooo([n.d(e5, exp5), n.d(e5, exp5, note="duplicate before processing"),
           n.d(e4, money("APPROVE", ["NONE"], [], 4000, facts={}))])
    n.seq_wave(dict(e4, received_at=T("01:14")), money("APPROVE", ["NONE"], [], 4000, facts={}),
               note="duplicate with a different received_at")
    n.seq_wave(dict(e5, amount=600), err("PAYLOAD_MISMATCH", 409))
    n.seq_wave(dict(bill(6, T("01:12"), "A-301", c, 100), amount=-5), err("INVALID_FIELD"),
               note="invalid event does not take seq 6's turn")
    n.seq_wave(bill(6, T("01:12"), "A-301", c, 100), money("APPROVE", ["NONE"], [], 3400, facts={}))
    n.end(7, T("01:20"))
    return n


def h4_validation():
    c = cust("C-401")
    n = Night("H4-valid", "Validation",
              [{"account_id": "A-401", "customer_id": "C-401", "balance": 10000},
               {"account_id": "A-402", "customer_id": "C-402", "balance": 10000}], ruleset())
    good = transfer(2, T("01:00"), "A-401", c, 1000, "X-41")
    cases = []

    def bad(note, code, mutate=None, raw=None, base=good):
        e = n.ev(base)          # complete, valid envelope first, then exactly one problem
        if mutate:
            mutate(e)
        cases.append((note, e, code, raw))

    bad("body is not JSON", "MALFORMED_JSON", raw='{"session_id": "x", ')
    bad("body is a JSON array", "MALFORMED_JSON", raw="[1, 2, 3]")
    bad("empty body", "MALFORMED_JSON", raw="")
    bad("counterparty absent", "MISSING_FIELD", lambda e: e.pop("counterparty"))
    bad("amount null", "MISSING_FIELD", lambda e: e.update(amount=None))
    bad("customer.segment absent", "MISSING_FIELD", lambda e: e["customer"].pop("segment"))
    bad("counterparty.first_seen key absent", "MISSING_FIELD", lambda e: e["counterparty"].pop("first_seen"))
    bad("ts absent", "MISSING_FIELD", lambda e: e.pop("ts"))
    bad("amount 0", "INVALID_FIELD", lambda e: e.update(amount=0))
    bad("amount negative", "INVALID_FIELD", lambda e: e.update(amount=-100))
    bad("amount fractional", "INVALID_FIELD", lambda e: e.update(amount=12.5))
    bad("amount as string", "INVALID_FIELD", lambda e: e.update(amount="1000"))
    bad("amount as boolean", "INVALID_FIELD", lambda e: e.update(amount=True))
    bad("unknown rail", "INVALID_FIELD", lambda e: e.update(rail="SWIFT"))
    bad("timestamp with a space", "INVALID_FIELD", lambda e: e.update(ts="2026-12-11 01:00:00"))
    bad("timestamp in UTC", "INVALID_FIELD", lambda e: e.update(ts="2026-12-11T01:00:00Z"))
    bad("unknown segment", "INVALID_FIELD", lambda e: e["customer"].update(segment="VIP"))
    bad("first_seen not a date", "INVALID_FIELD", lambda e: e["counterparty"].update(first_seen="11/01/2026"))
    bad("seq as string", "INVALID_FIELD", lambda e: e.update(seq="2"))
    bad("unknown event type", "UNKNOWN_TYPE", lambda e: e.update(type="WIRE_TRANSFER"))
    bad("unknown account", "UNKNOWN_ACCOUNT", lambda e: e.update(account_id="A-404"))
    bad("INTERNAL to unknown account", "UNKNOWN_ACCOUNT",
        lambda e: (e.update(rail="INTERNAL"), e["counterparty"].update(account_id="A-404")))
    bad("success as string", "INVALID_FIELD", lambda e: e.update(success="true"), base=login(2, T("01:00"), c, True))
    bad("unknown entry mode", "INVALID_FIELD", lambda e: e.update(entry_mode="CHIP"),
        base=card(2, T("01:00"), "A-401", c, 100, "K-4"))
    bad("unknown verdict", "INVALID_FIELD", lambda e: e.update(verdict="MAYBE"), base=verdict(2, T("01:00"), 1, "FRAUD"))
    for note, e, code, raw in cases:
        n.waves.append(("seq", [{"event": e, "raw": raw, "expect": err(code), "dim": n.dimension,
                                 "note": note}], {}))
    n.waves.append(("seq", [{"event": dict(n.ev(good), session_id="NEVER-STARTED-" + uuid.uuid4().hex[:6]),
                             "raw": None, "expect": err("UNKNOWN_SESSION"), "dim": n.dimension,
                             "note": "unknown session"}], {}))
    # none of the 400s changed state or took seq 2's turn
    n.seq_wave(good, money("APPROVE", ["NONE"], [], 9000, facts={}), note="valid seq 2 after the 400s")
    e3 = transfer(3, T("01:05"), "A-401", c, 500, "A-402", rail="INTERNAL", memo=None, fs="2026-10-01")
    e3["channel"] = "app"   # unknown field: ignore it
    n.seq_wave(e3, money("APPROVE", ["NONE"], [], 8500, facts={}), note="memo null and an unknown extra field")
    n.end(4, T("01:10"))
    return n


def h5_ledger():
    c1, c2 = cust("C-501"), cust("C-502")
    n = Night("H5-ledger", "Ledger",
              [{"account_id": "A-501", "customer_id": "C-501", "balance": 100000},
               {"account_id": "A-502", "customer_id": "C-502", "balance": 20000}],
              ruleset(R("R-H", 10, "If the amount is 20000 Taka or more, hold it for the analysts as mule activity, "
                                   "and keep checking the rest."),
                      R("R-D", 20, "If the analysts have already confirmed the payee as a fraudster, decline it as "
                                   "an account takeover, freeze the account, and don't check any further rules.")),
              cap=2)
    cf = "counterparty.confirmed_fraud"
    n.seq_wave(transfer(2, T("01:00"), "A-501", c1, 25000, "X-900"),
               money("HOLD", ["MULE_ACTIVITY"], ["R-H"], 75000, {cf: False}), fraud=True)
    n.seq_wave(transfer(3, T("01:10"), "A-501", c1, 30000, "A-502", rail="INTERNAL", fs="2026-11-01"),
               money("HOLD", ["MULE_ACTIVITY"], ["R-H"], 45000, {cf: False}), fraud=False)
    n.seq_wave(bill(4, T("01:30"), "A-501", c1, 20000),       # 2 holds this hour already: capacity used up
               money("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-H"], 25000, {cf: None}), fraud=False)
    n.seq_wave(verdict(5, T("01:35"), 3, "LEGIT"), ACK)        # capture 30000, credit A-502 -> 50000
    n.seq_wave(verdict(6, T("01:36"), 2, "FRAUD"), ACK)        # release 25000 -> A-501 50000; X-900 confirmed
    n.seq_wave(verdict(7, T("01:37"), 2, "LEGIT"), ACK)        # already resolved: nothing
    n.seq_wave(verdict(8, T("01:38"), 4, "FRAUD"), ACK)        # not a hold: nothing
    n.seq_wave(verdict(9, T("01:39"), 99, "FRAUD"), ACK)       # future seq: nothing
    n.seq_wave(transfer(10, T("01:50"), "A-502", c2, 1000, "X-900"),
               money("DECLINE", ["ACCOUNT_TAKEOVER"], ["R-D"], 50000, {cf: True},
                     actions=[{"type": "FREEZE", "account_id": "A-502"}]), fraud=True)
    n.seq_wave(salary(11, T("01:55"), "A-502", c2, 5000), money("APPROVE", ["NONE"], [], 55000))
    n.seq_wave(bill(12, T("01:56"), "A-502", c2, 100), money("DECLINE", ["ACCOUNT_FROZEN"], [], 55000), fraud=False)
    n.seq_wave(bill(13, T("02:05"), "A-501", c1, 20000),      # new Dhaka hour: capacity is back
               money("HOLD", ["MULE_ACTIVITY"], ["R-H"], 30000, {cf: None}), fraud=True)
    n.seq_wave(bill(14, T("02:06"), "A-501", c1, 40000), money("DECLINE", ["INSUFFICIENT_FUNDS"], [], 30000),
               fraud=False)
    n.seq_wave(transfer(15, T("02:07"), "A-501", c1, 1000, "A-502", rail="INTERNAL", fs="2026-12-01"),
               money("APPROVE", ["NONE"], [], 29000, {cf: False}), fraud=False)   # A-502 (frozen) -> 56000
    n.seq_wave(remit(16, T("02:08"), "A-501", c1, 1000), money("APPROVE", ["NONE"], [], 30000))
    n.seq_wave(salary(17, T("02:09"), "A-502", c2, 1), money("APPROVE", ["NONE"], [], 56001))
    n.end(18, T("02:30"))
    return n


def h6_rule_engine():
    c = cust("C-601", avg=30000, home="Khulna")
    n = Night("H6-rules", "Rule engine", [{"account_id": "A-601", "customer_id": "C-601", "balance": 500000}],
              ruleset(
                  R("R-A", 10, 'If the memo contains any of these, ignoring case: "lottery", "পুরস্কার", hold it for '
                               'the analysts as a social engineering scam, and keep checking the rest.'),
                  R("R-B", 10, "If the transfer is sent by RTGS and the amount is more than 50000 Taka, decline it "
                               "as mule activity, and keep checking the rest."),
                  R("R-C", 5, "If the amount is 1 Taka or more, decline it as an account takeover, freeze the "
                              "account, and don't check any further rules.", enabled=False),
                  R("R-D", 30, 'If it is not the case that the payee\'s bank is one of these: "Sonali Bank", '
                               '"Janata Bank", approve it with no fraud reason, and keep checking the rest.'),
                  R("R-E", 40, "If the customer's risk score is 80 or more, decline it as an account takeover, "
                               "and don't check any further rules."),
                  R("R-F", 50, "If the amount as a percentage of the customer's average monthly outgoing amount "
                               "is 200 or more, hold it for the analysts as a dormant reactivation, and don't "
                               "check any further rules.")), cap=10)
    pct = "txn.amount_pct_of_monthly_avg"
    # R-A, R-B (tie at 10, id order), R-D no (bank in list), R-E missing, R-F 200 >= 200 stop.
    # Strictest = DECLINE; reasons only from DECLINE rules.
    n.seq_wave(transfer(2, T("01:00"), "A-601", c, 60000, "X-61", rail="RTGS", bank="Sonali Bank",
                        memo="Lottery winner"),
               money("DECLINE", ["MULE_ACTIVITY"], ["R-A", "R-B", "R-F"], 500000, {pct: 200}), fraud=True)
    n.seq_wave(transfer(3, T("01:10"), "A-601", c, 50000, "X-62", bank="BRAC Bank", memo=None),
               money("APPROVE", ["NONE"], ["R-D"], 450000, {pct: 166}), fraud=False)
    # bank missing on a bill: "one of" is false, "not" makes it true. 300 >= 200 -> HOLD, stop.
    n.seq_wave(bill(4, T("01:20"), "A-601", c, 90000),
               money("HOLD", ["DORMANT_REACTIVATION"], ["R-D", "R-F"], 360000, {pct: 300}), fraud=False)
    n.seq_wave(update(5, T("03:00"), ruleset(
        R("R-X", 1, "If whether the payee is new equals the number 1, decline it as an account takeover, and "
                    "don't check any further rules."),
        R("R-Y", 2, 'If both the memo is missing or null and the payee\'s bank is something other than "BRAC '
                    'Bank", hold it for the analysts as mule activity, and keep checking the rest.'),
        R("R-Z", 3, "If either the hour on a Dhaka clock when it happened is 2 or less or the customer first paid "
                    "this payee 30 or more days ago, approve it with no fraud reason, and keep checking the rest."),
        version="V-2")), ACK)
    isn, hr, fsd = "counterparty.is_new", "txn.hour", "counterparty.first_seen_days"
    n.seq_wave(transfer(6, T("03:10"), "A-601", c, 1000, "X-63", bank="City Bank", fs="2026-11-01"),
               money("HOLD", ["MULE_ACTIVITY"], ["R-Y", "R-Z"], 359000, {isn: False, hr: 3, fsd: 40}), fraud=False)
    n.seq_wave(bill(7, T("03:20"), "A-601", c, 1000),
               money("APPROVE", ["NONE"], [], 358000, {isn: None, hr: 3, fsd: None}), fraud=False)
    n.end(8, T("03:30"))
    return n


def h7_features_after_update():
    c1, c2 = cust("C-701"), cust("C-702")
    accts = [{"account_id": "A-701", "customer_id": "C-701", "balance": 1000000},
             {"account_id": "A-702", "customer_id": "C-702", "balance": 1000000}]
    n = Night("H7-feat", "Rule engine", accts,
              ruleset(R("R-0", 10, "If the amount is 900000 Taka or more, hold it for the analysts as mule activity, "
                                   "and keep checking the rest.")))
    n.seq_wave(login(2, T("01:00"), c1, False), ACK)
    n.seq_wave(login(3, T("01:05"), c1, False), ACK)
    n.seq_wave({"type": "SIM_SWAP", "seq": 4, "ts": T("01:10"), "customer": c1}, ACK)
    n.seq_wave(login(5, T("01:12"), c1, True), ACK)
    n.seq_wave(transfer(6, T("01:15"), "A-701", c1, 5000, "X-50", memo="rent"), money("APPROVE", ["NONE"], [], 995000, {}))
    n.seq_wave(transfer(7, T("01:16"), "A-702", c2, 3000, "X-50", device="D-2"), money("APPROVE", ["NONE"], [], 997000, {}))
    n.seq_wave(card(8, T("01:20"), "A-701", c1, 80, "K-1"), money("APPROVE", ["NONE"], [], 994920, {}))
    n.seq_wave(card(9, T("01:22"), "A-701", c1, 2500, "K-1"), money("APPROVE", ["NONE"], [], 992420, {}))
    n.seq_wave(cashout(10, T("01:25"), "A-701", c1, 2000, "AG-1", memo="cash"), money("APPROVE", ["NONE"], [], 990420, {}))
    n.seq_wave(update(11, T("01:30"), ruleset(
        R("F1", 10, "If the customer has failed to log in 5 or more times in the 30 minutes before this event, hold "
                    "it for the analysts as an account takeover, and keep checking the rest."),
        R("F2", 20, "If the customer's SIM was swapped 5 minutes ago or less, hold it for the analysts as an account "
                    "takeover, and keep checking the rest."),
        R("F3", 30, "If the total amount of this account's outgoing payments (transfers, MFS cash-outs, card "
                    "payments or bill payments) in the 30 minutes before this one, counting this one too, is 900000 "
                    "Taka or more, hold it for the analysts as mule activity, and keep checking the rest."),
        R("F4", 40, "If 5 or more different accounts have sent transfers to this payee in the 30 minutes before "
                    "this one, counting this one too, hold it for the analysts as mule activity, and keep checking "
                    "the rest."),
        R("F5", 50, "If the largest card payment on this card in the 120 minutes before this one, counting this one "
                    "too, is 900000 Taka or more, hold it for the analysts as card testing, and keep checking the rest."),
        R("F6", 60, "If this account's MFS cash-outs in the 90 minutes before this one, counting this one too, went "
                    "through 5 or more different agents, hold it for the analysts as mule activity, and keep "
                    "checking the rest."), version="V-2")), ACK)
    k = ["f.failed_logins_30m", "f.mins_since_sim_swap", "f.out_sum_30m_inc", "f.cp_senders_30m",
         "f.card_max_120m", "f.agents_90m"]
    F = lambda *v: dict(zip(k, v))
    # failed logins in [01:05,01:35] = seq 3 only (01:00 is outside); out_sum = 5000+80+2500+2000 + this 1000
    n.seq_wave(transfer(12, T("01:35"), "A-701", c1, 1000, "X-50"),
               money("APPROVE", ["NONE"], [], 989420, F(1, 25, 10580, 2, None, 1)))
    n.seq_wave(card(13, T("01:40"), "A-701", c1, 60, "K-1"),
               money("APPROVE", ["NONE"], [], 989360, F(0, 30, 10640, None, 2500, 1)))
    n.seq_wave(cashout(14, T("01:45"), "A-701", c1, 500, "AG-2"),
               money("APPROVE", ["NONE"], [], 988860, F(0, 35, 11140, None, None, 2)))
    n.seq_wave(login(15, T("01:46"), c1, False), ACK)
    n.seq_wave(transfer(16, T("02:20"), "A-702", c2, 2000, "X-50", fs="2026-12-11", device="D-2"),
               money("APPROVE", ["NONE"], [], 995000, F(0, None, 2000, 1, None, 0)))
    n.end(17, T("02:30"))
    return n


def h8_card_testing():
    c = cust("C-801", home="Rajshahi")
    n = Night("H8-card", "Rule engine", [{"account_id": "A-801", "customer_id": "C-801", "balance": 50000}],
              ruleset(
                  R("C1", 10, "If this card has made 3 or more card payments of 100 Taka or less in the 10 minutes "
                              "before this one, decline it as card testing, freeze the account, and don't check any "
                              "further rules."),
                  R("C2", 20, "If the customer's last successful login was 2 minutes ago or less, hold it for the "
                              "analysts as an account takeover, and keep checking the rest."),
                  R("C3", 30, 'If the memo of this account\'s latest earlier transfer or MFS cash-out contains any of '
                              'these, ignoring case: "gift card", hold it for the analysts as a social engineering '
                              'scam, and keep checking the rest.'),
                  R("C4", 40, "If the largest transfer this account made in the 60 minutes before this one is 900000 "
                              "Taka or more, hold it for the analysts as mule activity, and keep checking the rest."),
                  R("C5", 50, "If the total this account sent in transfers to payees it had never paid before, in "
                              "the 90 minutes before this one, is 20000 Taka or more, hold it for the analysts as "
                              "mule activity, and keep checking the rest."),
                  R("C6", 60, "If what the customer could still spend from the account just before this event is "
                              "less than 1000 Taka, decline it as a dormant reactivation, and keep checking the rest.")))
    k = ["f.small_card_10m", "f.mins_since_login", "f.last_out_memo", "f.tr_max_60m", "f.out_new_sum_90m",
         "account.balance"]
    F = lambda *v: dict(zip(k, v))
    n.seq_wave(login(2, T("02:00"), c, True, device="D-9"), ACK)
    n.seq_wave(transfer(3, T("02:01"), "A-801", c, 15000, "X-1", memo="Gift Card payment", device="D-9"),
               money("HOLD", ["ACCOUNT_TAKEOVER"], ["C2"], 35000, F(None, 1, None, None, 0, 50000)), fraud=True)
    n.seq_wave(transfer(4, T("02:10"), "A-801", c, 6000, "X-2", device="D-9"),
               money("HOLD", ["SOCIAL_ENGINEERING_SCAM"], ["C3"], 29000,
                     F(None, 10, "Gift Card payment", 15000, 15000, 35000)), fraud=False)
    n.seq_wave(card(5, T("02:12"), "A-801", c, 50, "K-8"),
               money("HOLD", ["MULE_ACTIVITY"], ["C5"], 28950, F(0, 12, None, 15000, 21000, 29000)), fraud=True)
    n.seq_wave(card(6, T("02:13"), "A-801", c, 40, "K-8"),
               money("HOLD", ["MULE_ACTIVITY"], ["C5"], 28910, F(1, 13, None, 15000, 21000, 28950)), fraud=True)
    n.seq_wave(card(7, T("02:14"), "A-801", c, 30, "K-8"),
               money("HOLD", ["MULE_ACTIVITY"], ["C5"], 28880, F(2, 14, None, 15000, 21000, 28910)), fraud=True)
    n.seq_wave(card(8, T("02:15"), "A-801", c, 5000, "K-8"),
               money("DECLINE", ["CARD_TESTING"], ["C1"], 28880, F(3, 15, None, 15000, 21000, 28880),
                     actions=[{"type": "FREEZE", "account_id": "A-801"}]), fraud=True)
    n.seq_wave(bill(9, T("02:20"), "A-801", c, 100), money("DECLINE", ["ACCOUNT_FROZEN"], [], 28880), fraud=False)
    n.seq_wave(verdict(10, T("02:25"), 3, "FRAUD"), ACK)      # releases 15000
    n.seq_wave(remit(11, T("02:26"), "A-801", c, 2000), money("APPROVE", ["NONE"], [], 45880))
    n.end(12, T("02:40"))
    return n


def h9_isolation():
    """Two nights with the same account id, customer and seqs, run at the same time."""
    out = []
    for tag, bal in (("x", 1000), ("y", 5000)):
        c = cust("C-900")
        n = Night(f"H9-iso-{tag}", "Isolation", [{"account_id": "A-900", "customer_id": "C-900", "balance": bal}],
                  ruleset())
        n.seq_wave(bill(2, T("01:00"), "A-900", c, 800), money("APPROVE", ["NONE"], [], bal - 800, {}))
        if bal - 800 >= 300:
            n.seq_wave(bill(3, T("01:01"), "A-900", c, 300), money("APPROVE", ["NONE"], [], bal - 1100, {}))
        else:
            n.seq_wave(bill(3, T("01:01"), "A-900", c, 300), money("DECLINE", ["INSUFFICIENT_FUNDS"], [], bal - 800))
        n.end(4, T("01:10"))
        out.append(n)
    return out


# --alt: the same rules said in other words (same meaning, so the same expected answers).
# The parser was not tuned on these texts, so this run is the fairer estimate for hidden nights.
ALT = {
 ("H1", "R-BIG"): "Hold it for the analysts as mule activity when the amount is more than 8000 Taka. Keep checking the rest.",
 ("H2", "R-VEL"): "When this account already sent at least 4 outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, hold it for the analysts as mule activity and keep checking the rest.",
 ("H3", "R-1"): "If it's a transfer to a payee the customer has never paid before and the amount is 3000 Taka or more, decline it as a social engineering scam, and don't check any further rules.",
 ("H5", "R-H"): "Hold it for the analysts as mule activity if the amount is at least 20000 Taka, and keep checking the rest.",
 ("H5", "R-D"): "Decline it as an account takeover and freeze the account when the payee has been confirmed as a fraudster by the analysts. Once that matches, don't check any further rules.",
 ("H6", "R-A"): 'Hold it for the analysts as a social engineering scam if the memo contains any of these, ignoring case: "lottery", "পুরস্কার". Keep checking the rest.',
 ("H6", "R-B"): "Decline it as mule activity when both the transfer is sent by RTGS and the amount is more than 50000 Taka, and keep checking the rest.",
 ("H6", "R-D"): 'Approve it with no fraud reason when it is not the case that the payee\'s bank is one of these: "Sonali Bank", "Janata Bank". Keep checking the rest.',
 ("H6", "R-E"): "Decline it as an account takeover if the customer's fraud rating is at least 80, and don't check any further rules.",
 ("H6", "R-F"): "If the amount as a percentage of the customer's average monthly outgoing amount is at least 200, hold it for the analysts as a dormant reactivation and don't check any further rules.",
 ("H6", "R-X"): "Decline it as an account takeover if whether the payee is new equals the number 1, and don't check any further rules.",
 ("H6", "R-Y"): 'Hold it for the analysts as mule activity when both the memo is missing or null and the payee\'s bank is not equal to "BRAC Bank". Keep checking the rest.',
 ("H6", "R-Z"): "Approve it with no fraud reason if either the customer first paid this payee 30 or more days ago or the hour on a Dhaka clock when it happened is 2 or less, and keep checking the rest.",
 ("H7", "R-0"): "Hold it for the analysts as mule activity when the amount is at least 900000 Taka, and keep checking the rest.",
 ("H7", "F1"): "Hold it for the analysts as an account takeover if the customer failed to log in at least 5 times in the 30 minutes before this event. Keep checking the rest.",
 ("H7", "F2"): "Hold it for the analysts as an account takeover when the customer's latest SIM swap was 5 minutes ago or less, and keep checking the rest.",
 ("H7", "F3"): "Hold it for the analysts as mule activity if this account's outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 30 minutes before this one, including this one, add up to at least 900000 Taka. Keep checking the rest.",
 ("H7", "F4"): "Hold it for the analysts as mule activity when at least 5 different accounts sent transfers to this payee in the 30 minutes before this one, including this one, and keep checking the rest.",
 ("H7", "F5"): "Hold it for the analysts as card testing if the biggest card payment made with this card in the 120 minutes before this one, including this one, is at least 900000 Taka. Keep checking the rest.",
 ("H7", "F6"): "Hold it for the analysts as mule activity when the MFS cash-outs from this account in the 90 minutes before this one, including this one, were paid by at least 5 different agents, and keep checking the rest.",
 ("H8", "C1"): "Decline it as card testing and freeze the account if this card made at least 3 card payments of 100 Taka or less each in the 10 minutes before this one. Don't check any further rules.",
 ("H8", "C2"): "Hold it for the analysts as an account takeover when the customer last logged in successfully 2 minutes ago or less, and keep checking the rest.",
 ("H8", "C3"): 'Hold it for the analysts as a social engineering scam if the memo on this account\'s most recent earlier transfer or MFS cash-out contains any of these, ignoring case: "gift card". Keep checking the rest.',
 ("H8", "C4"): "Hold it for the analysts as mule activity when the biggest transfer from this account in the 60 minutes before this one is at least 900000 Taka, and keep checking the rest.",
 ("H8", "C5"): "Hold it for the analysts as mule activity if this account's transfers to payees it had never paid before, in the 90 minutes before this one, add up to at least 20000 Taka. Keep checking the rest.",
 ("H8", "C6"): "Decline it as a dormant reactivation when the balance the customer could still spend from the account just before this event is less than 1000 Taka, and keep checking the rest.",
}


def apply_alt(nights):
    for n in nights:
        key = n.name.split("-")[0]
        for _, ds, _ in n.waves:
            for d in ds:
                ev = d["event"] or {}
                rs = (ev.get("config") or {}).get("rules") or ev.get("rules")
                if isinstance(rs, dict):
                    for r in rs["rules"]:
                        r["text"] = ALT.get((key, r["id"]), r["text"])


# ---------------------------------------------------------------- runner
class Client:
    def __init__(self, base):
        self.http = httpx.AsyncClient(base_url=base, timeout=8.0)

    async def post(self, delivery):
        body = delivery["raw"] if delivery["raw"] is not None else json.dumps(delivery["event"], ensure_ascii=False)
        try:
            r = await self.http.post("/decide", content=body.encode(), headers={"content-type": "application/json"})
        except httpx.TimeoutException:
            return 0, {"error": "<timeout 8 s>"}
        except httpx.HTTPError as e:
            return 0, {"error": f"<{type(e).__name__}>"}
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {"error": "<body is not JSON>"}


def grade(delivery, status, got, first_answers):
    """Return list of (dimension, check name, ok, detail)."""
    exp, dim = delivery["expect"], delivery["dim"]
    ev = delivery["event"] or {}
    key = (ev.get("session_id"), ev.get("seq"))
    note = delivery["note"]
    if "duplicate" in note and key in first_answers:          # §11: a duplicate repeats your own first answer
        fs, fb = first_answers[key]
        exp = dict(fb, _status=fs) if fs != 200 else fb
    checks = []
    if "error" in exp:
        want = (exp.get("_status", 400), exp["error"])
        checks.append((dim, "status/error", (status, got.get("error")) == want, f"want {want}, got {(status, got.get('error'))}"))
        return checks
    ok200 = status == 200
    checks.append((dim, "status", ok200, f"want 200, got {status} {got.get('error', '')}"))
    for f in ("decision", "reason_codes", "matched_rules", "actions", "balance_after"):
        if f in exp:
            ok = ok200 and got.get(f) == exp[f]
            checks.append((dim, f, ok, f"want {exp[f]!r}, got {got.get(f)!r}"))
    for fk, fv in (exp.get("facts") or {}).items():
        gv = (got.get("facts") or {}).get(fk, "<absent>") if ok200 else "<no 200>"
        ok = gv == fv and type(gv) is type(fv)
        checks.append(("Facts & features", f"facts.{fk}", ok, f"want {fv!r}, got {gv!r}"))
    return checks


async def play(client, night, results, answers, verbose):
    first_answers = {}
    for kind, ds, opts in night.waves:
        if kind == "sleep":
            await asyncio.sleep(opts["seconds"])
            continue
        if kind == "seq":
            outs = [await client.post(ds[0])]
        else:
            spread = opts["spread_ms"] / 1000
            delays = sorted(random.uniform(0, spread) for _ in ds)

            async def later(d, delay):
                await asyncio.sleep(delay)
                return await client.post(d)
            outs = await asyncio.gather(*(later(d, t) for d, t in zip(ds, delays)))
        for d, (status, body) in zip(ds, outs):
            ev = d["event"] or {}
            key = (ev.get("session_id"), ev.get("seq"))
            checks = grade(d, status, body, first_answers)
            if "duplicate" not in d["note"] and status in (200, 422) and key not in first_answers:
                first_answers[key] = (status, body)
            if ev.get("type") in MONEY_OUT and status == 200 and "duplicate" not in d["note"]:
                answers.setdefault(night.name, {})[ev["seq"]] = body.get("decision")
            label = f"{night.name} seq {ev.get('seq', '?')} {ev.get('type', '')} {d['note']}".strip()
            for c in checks:
                results.append((night.name, label) + c)
            if verbose:
                bad = [c for c in checks if not c[2]]
                print(("  ok  " if not bad else "  XX  ") + label + ("" if not bad else "  " + "; ".join(
                    f"{c[1]}: {c[3]}" for c in bad)))


def taka(night, decisions_by_seq):
    saved = 0.0
    for seq, amount, fraud in night.taka:
        if decisions_by_seq.get(seq) in ("HOLD", "DECLINE"):
            saved += amount if fraud else -1.5 * amount
    return saved


def expected_decisions(night):
    out = {}
    for _, ds, _ in night.waves:
        for d in ds:
            ev = d["event"] or {}
            if ev.get("type") in MONEY_OUT and "decision" in d["expect"] and "duplicate" not in d["note"]:
                out[ev["seq"]] = d["expect"]["decision"]
    return out


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--alt", action="store_true", help="say every rule in other words")
    a = ap.parse_args()
    random.seed(a.seed)
    client = Client(a.base_url.rstrip("/"))
    r = await client.http.get("/health")
    print(f"GET /health -> {r.status_code} {r.text}")
    nights = [h1_rush(), h2_out_of_order(), h3_idempotency(), h4_validation(), h5_ledger(), h6_rule_engine(),
              h7_features_after_update(), h8_card_testing(), *h9_isolation()]
    if a.alt:
        apply_alt(nights)
    results, answers = [], {}
    # SESSION_START of every night first (sent alone, ACK awaited), then all nights at once
    await asyncio.gather(*(play(client, n, results, answers, a.verbose) for n in nights))

    print("\nPer night:")
    for n in nights:
        rs = [x for x in results if x[0] == n.name]
        print(f"  {n.name:<12} {sum(x[4] for x in rs):>3}/{len(rs):<3} checks passed")
    print("\nFailed checks:")
    fails = [x for x in results if not x[4]]
    for _, label, dim, name, _, detail in fails:
        print(f"  [{dim}] {label}: {name}: {detail}")
    if not fails:
        print("  none")

    print("\nScore (Problem Statement §11 formula):")
    total = 0.0
    for dim, marks in MARKS.items():
        if dim == "Consequences (Taka)":
            scores = []
            for n in nights:
                ref = taka(n, expected_decisions(n))
                if n.taka and ref > 0:
                    scores.append(min(1.0, max(0.0, taka(n, answers.get(n.name, {})) / ref)))
            got = marks * (sum(scores) / len(scores)) if scores else 0.0
            print(f"  {dim:<24} {got:6.2f} / {marks:<3} (Taka score over {len(scores)} fraud night(s))")
        else:
            rs = [x for x in results if x[2] == dim]
            p = sum(x[4] for x in rs)
            got = marks * p / len(rs) if rs else 0.0
            print(f"  {dim:<24} {got:6.2f} / {marks:<3} ({p}/{len(rs)} checks)")
        total += got
    print(f"  {'TOTAL':<24} {total:6.2f} / 100")
    await client.http.aclose()
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
