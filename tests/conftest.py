"""Shared helpers. Tests never call the LLM: rule texts are pre-seeded into the
compiler cache with their compiled bodies (see rule())."""
import itertools
import os
import uuid

import httpx
import pytest

os.environ["LLM_API_KEY"] = ""  # unseeded rule texts fail to compile instead of calling the network
os.environ["RULE_CACHE_FILE"] = ""  # no disk cache in tests

from app.main import app  # noqa: E402
from app.rules import compiler  # noqa: E402

_ids = itertools.count(1)


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=15) as c:
        yield c


def ts(h, m, s=0, day=10):
    return f"2026-12-{day:02d}T{h:02d}:{m:02d}:{s:02d}+06:00"


def rule(when, decision="APPROVE", reason="NONE", freeze=False, stop=False, priority=10, enabled=True, rid=None):
    """A JSON rule whose (unique) text is pre-compiled to the given body."""
    text = f"test rule {uuid.uuid4().hex}"
    compiler.seed_cache(text, {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze},
                               "stop": stop})
    return {"id": rid or f"R-{next(_ids):03d}", "priority": priority, "enabled": enabled, "text": text}


def ruleset(*rules, default=("APPROVE", "NONE"), version="R-1"):
    return {"version": version, "default": {"decision": default[0], "reason": default[1]}, "rules": list(rules)}


CUSTOMERS = {
    "C-1": {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000,
            "home_geo": "Rajshahi", "account_age_days": 1460, "last_active_days": 1},
    "C-2": {"id": "C-2", "segment": "ELDERLY", "age_band": "60+", "avg_monthly_out": 0,
            "home_geo": "Dhaka", "account_age_days": 9000, "last_active_days": 400},
}


class Night:
    """Builds events for one session with auto-incrementing seq."""

    def __init__(self, rules=None, balances=None, capacity=5, gap_ms=300):
        self.sid = f"T-{uuid.uuid4().hex[:8]}"
        self.seq = 0
        self.balances = balances or {"A-1": 100000, "A-2": 5000}
        self.capacity = capacity
        self.gap_ms = gap_ms
        self.rules = rules or ruleset()

    def ev(self, type_, t, seq=None, **fields):
        if seq is None:
            self.seq += 1
            seq = self.seq
        return {"session_id": self.sid, "seq": seq, "type": type_, "ts": t, "received_at": t, **fields}

    def start(self):
        accounts = [{"account_id": a, "customer_id": "C-" + a[2:], "balance": b} for a, b in self.balances.items()]
        return self.ev("SESSION_START", ts(22, 0), config={
            "night_start": ts(22, 0), "night_end": ts(4, 0, day=11), "hold_capacity_per_hour": self.capacity,
            "gap_timeout_ms": self.gap_ms, "accounts": accounts, "rules": self.rules})

    def transfer(self, t, amount, acc="A-1", payee="X-9", first_seen=None, rail="NPSB", device="D-1", **kw):
        cust = CUSTOMERS["C-" + acc[2:]]
        return self.ev("TRANSFER", t, customer=cust, account_id=acc, amount=amount, rail=rail, device_id=device,
                       geo=kw.pop("geo", "Dhaka"), counterparty={"account_id": payee, "bank": "B", "name": "N",
                                                                 "first_seen": first_seen}, **kw)

    def cashout(self, t, amount, acc="A-1", agent="AG-1", **kw):
        return self.ev("MFS_CASHOUT", t, customer=CUSTOMERS["C-" + acc[2:]], account_id=acc, amount=amount,
                       agent_id=agent, geo="Dhaka", **kw)

    def card(self, t, amount, acc="A-1", card="CARD-1", **kw):
        return self.ev("CARD_TXN", t, customer=CUSTOMERS["C-" + acc[2:]], account_id=acc, amount=amount,
                       card_id=card, merchant={"id": "M", "category": "GROCERY", "country": "BD"},
                       entry_mode="ONLINE", **kw)

    def login(self, t, success, acc="A-1", device="D-1"):
        return self.ev("LOGIN", t, customer=CUSTOMERS["C-" + acc[2:]], device_id=device, geo="Dhaka",
                       success=success)

    def salary(self, t, amount, acc="A-1"):
        return self.ev("SALARY_CREDIT", t, customer=CUSTOMERS["C-" + acc[2:]], account_id=acc, amount=amount,
                       source="ACME")

    def verdict(self, t, ref, verdict):
        return self.ev("ANALYST_VERDICT", t, ref_seq=ref, verdict=verdict)

    def simple(self, type_, t, acc="A-1", **kw):
        return self.ev(type_, t, customer=CUSTOMERS["C-" + acc[2:]], **kw)


async def post(client, ev):
    r = await client.post("/decide", json=ev)
    return r.status_code, r.json()


async def start(client, night):
    status, body = await post(client, night.start())
    assert status == 200, body
    return body
