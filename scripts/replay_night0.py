"""Replay a practice night file against a running service and diff field by field.

Usage:
  python scripts/replay_night0.py [--base-url http://127.0.0.1:8000] [--file path/to/Night_Watch_Night_0.json]

Deliveries are sent in file order. A run of consecutive "ooo" deliveries with the
same "block" is sent concurrently, staggered by 50 ms, like the grader's waves.
The session_id gets a random suffix, so the script can be re-run against the same server.
`explanation` is not compared (it is not scored).
"""
import argparse
import asyncio
import json
import os
import sys
import uuid

import httpx

DEFAULT_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "BYTECITY_AIHackathon_RUET_CSEFEST_2K27",
                            "problem_set", "Night_Watch_Night_0.json")
GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "error")


def diff(expected_status, expected, status, got) -> list[str]:
    out = []
    if status != expected_status:
        out.append(f"status: expected {expected_status}, got {status}")
    for k in GRADED:
        if k in expected and expected.get(k) != got.get(k):
            out.append(f"{k}: expected {expected.get(k)!r}, got {got.get(k)!r}")
    for k, v in (expected.get("facts") or {}).items():
        gv = (got.get("facts") or {}).get(k, "<absent>")
        if gv != v or type(gv) is not type(v):
            out.append(f"facts.{k}: expected {v!r}, got {gv!r}")
    return out


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--file", default=DEFAULT_FILE)
    args = ap.parse_args()
    night = json.load(open(args.file, encoding="utf-8"))
    suffix = "-" + uuid.uuid4().hex[:6]

    groups, i, ds = [], 0, night["deliveries"]
    while i < len(ds):
        d = ds[i]
        if d.get("wave") == "ooo":
            j = i
            while j < len(ds) and ds[j].get("wave") == "ooo" and ds[j].get("block") == d.get("block"):
                j += 1
            groups.append(ds[i:j])
            i = j
        else:
            groups.append([d])
            i += 1

    failures = 0
    async with httpx.AsyncClient(base_url=args.base_url, timeout=10) as client:
        async def send(d, delay):
            await asyncio.sleep(delay)
            ev = dict(d["event"], session_id=d["event"]["session_id"] + suffix)
            r = await client.post("/decide", json=ev)
            return d, r.status_code, r.json()

        for g in groups:
            results = await asyncio.gather(*[send(d, k * 0.05) for k, d in enumerate(g)])
            for d, status, body in results:
                problems = diff(d["status"], d["body"], status, body)
                tag = f"seq {d['event']['seq']:>3} {d['event']['type']:<16} wave={d.get('wave')}"
                if problems:
                    failures += 1
                    print(f"FAIL {tag}")
                    for p in problems:
                        print(f"     {p}")
                    print(f"     got: {json.dumps(body)}")
                else:
                    print(f"ok   {tag}")
    print(f"\n{len(ds) - failures}/{len(ds)} deliveries match")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    asyncio.run(main())
