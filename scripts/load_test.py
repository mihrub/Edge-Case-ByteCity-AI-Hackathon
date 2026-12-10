"""Latency load test: N nights in parallel, each a 30-request burst plus sequential rule-heavy traffic.

Usage: python scripts/load_test.py [--base-url URL] [--nights 20] [--pid SERVER_PID]

Reports p50/p95/p99/max client latency per request kind, errors, and the server's memory (Windows
tasklist or /proc when --pid is given). No gaps are left, so no request waits for gap_timeout_ms.
Each night uses different thresholds, so every ruleset is compiled fresh (no compile-cache hits).
"""
import argparse
import asyncio
import json
import os
import random
import statistics
import subprocess
import time
import uuid

import httpx

RULES = [
    "If this card has made {a} or more card payments of 100 Taka or less in the 10 minutes before this one, decline "
    "it as card testing, freeze the account, and don't check any further rules.",
    "If the customer's last successful login was {b} minutes ago or less, hold it for the analysts as an account "
    "takeover, and keep checking the rest.",
    "If the total amount of this account's outgoing payments (transfers, MFS cash-outs, card payments or bill "
    "payments) in the 30 minutes before this one, counting this one too, is {c} Taka or more, hold it for the "
    "analysts as mule activity, and keep checking the rest.",
    "If 5 or more different accounts have sent transfers to this payee in the 30 minutes before this one, counting "
    "this one too, hold it for the analysts as mule activity, and keep checking the rest.",
    "If the account has already made {d} or more outgoing payments (transfers, MFS cash-outs, card payments or bill "
    "payments) in the 10 minutes before this one, hold it for the analysts as mule activity, and keep checking the rest.",
    "If what the customer could still spend from the account just before this event is less than {e} Taka, decline "
    "it as a dormant reactivation, and keep checking the rest.",
]


def ts(i):
    return f"2026-12-11T{1 + i // 60:02d}:{i % 60:02d}:00+06:00"


def night_events(sid, k):
    cust = {"id": "C-1", "segment": "GENERAL", "age_band": "26-35", "account_age_days": 500, "last_active_days": 1,
            "avg_monthly_out": 20000, "home_geo": "Dhaka"}
    rules = [{"id": f"R{i}", "priority": i, "enabled": True,
              "text": t.format(a=50 + k, b=k % 3, c=10_000_000 + k, d=500 + k, e=1 + k)} for i, t in enumerate(RULES)]
    start = {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
             "config": {"night_start": ts(0), "night_end": ts(300), "hold_capacity_per_hour": 1000,
                        "gap_timeout_ms": 1500, "accounts": [{"account_id": "A-1", "customer_id": "C-1",
                                                              "balance": 100_000_000}],
                        "rules": {"version": "L", "default": {"decision": "APPROVE", "reason": "NONE"},
                                  "rules": rules}}}
    evs = []
    for s in range(2, 92):
        base = {"session_id": sid, "seq": s, "ts": ts(s), "received_at": ts(s), "customer": cust}
        kind = s % 3
        if kind == 0:
            evs.append(dict(base, type="TRANSFER", account_id="A-1", amount=1000 + s, rail="NPSB", device_id="D-1",
                            geo="Dhaka", counterparty={"account_id": f"X-{s % 7}", "bank": "B", "name": "N",
                                                       "first_seen": None}, memo="rent"))
        elif kind == 1:
            evs.append(dict(base, type="CARD_TXN", account_id="A-1", amount=50 + s, card_id="K-1",
                            merchant={"id": "M", "category": "GROCERY", "country": "BD"}, entry_mode="POS"))
        else:
            evs.append(dict(base, type="LOGIN", device_id="D-1", geo="Dhaka", success=bool(s % 2)))
    return start, evs


async def run_night(http, k, lat, errors):
    sid = f"LOAD-{k}-{uuid.uuid4().hex[:6]}"
    start, evs = night_events(sid, k)

    async def post(ev, kind):
        t0 = time.perf_counter()
        try:
            r = await http.post("/decide", content=json.dumps(ev))
            if r.status_code != 200:
                errors.append((kind, r.status_code, r.text[:80]))
        except httpx.HTTPError as e:
            errors.append((kind, 0, repr(e)))
        lat.setdefault(kind, []).append((time.perf_counter() - t0) * 1000)

    await post(start, "SESSION_START (compile 6 rules)")
    burst = evs[:30]
    random.shuffle(burst)
    await asyncio.gather(*(post(e, "burst of 30 (out of order)") for e in burst))
    for e in evs[30:]:
        await post(e, "sequential, growing history")


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def memory_mb(pid):
    if not pid:
        return None
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True,
                             text=True).stdout
        try:
            return int(out.strip().split('","')[-1].strip('"').replace(",", "").split()[0]) / 1024
        except (ValueError, IndexError):
            return None
    with open(f"/proc/{pid}/status") as f:
        for line in f:
            if line.startswith("VmRSS"):
                return int(line.split()[1]) / 1024


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--nights", type=int, default=20)
    ap.add_argument("--pid", type=int)
    a = ap.parse_args()
    lat, errors = {}, []
    mem0 = memory_mb(a.pid)
    limits = httpx.Limits(max_connections=1000, max_keepalive_connections=200)
    async with httpx.AsyncClient(base_url=a.base_url, timeout=8.0, limits=limits) as http:
        t0 = time.perf_counter()
        await asyncio.gather(*(run_night(http, k, lat, errors) for k in range(a.nights)))
        wall = time.perf_counter() - t0
    allv = [x for v in lat.values() for x in v]
    print(f"{a.nights} nights in parallel, {len(allv)} requests in {wall:.2f} s ({len(allv) / wall:.0f} req/s)")
    print(f"{'kind':<34}{'n':>6}{'mean':>8}{'p50':>8}{'p95':>8}{'p99':>8}{'max':>8}  (ms)")
    for kind, v in list(lat.items()) + [("ALL", allv)]:
        print(f"{kind:<34}{len(v):>6}{statistics.mean(v):>8.1f}{pct(v, 50):>8.1f}{pct(v, 95):>8.1f}"
              f"{pct(v, 99):>8.1f}{max(v):>8.1f}")
    print(f"errors: {len(errors)}" + ("" if not errors else f"  first: {errors[:3]}"))
    mem1 = memory_mb(a.pid)
    if mem1:
        print(f"server memory: {mem0:.0f} MB before, {mem1:.0f} MB after")


if __name__ == "__main__":
    asyncio.run(main())
