"""Check the LLM rule compiler against hand-compiled texts (uses the real API and LLM_* from .env).

Usage: python scripts/compile_check.py [-k substring]

Add a case whenever you find a phrasing that compiled wrong. Expected bodies
must follow Rule Language §1.7 exactly (they are our reading of the spec,
not grader output).
"""
import argparse
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))
os.environ["RULE_CACHE_FILE"] = ""
from app.rules import compiler  # noqa: E402
from tests.rule_cases import CASES  # noqa: E402


def canon(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-k", default="")
    args = ap.parse_args()
    ok = 0
    cases = [c for c in CASES if args.k in c[0]]
    for name, text, expected in cases:
        t = time.monotonic()
        try:
            got = await compiler.compile_rule_body({"id": name, "priority": 1, "enabled": True, "text": text},
                                                   time.monotonic() + 15)
        except Exception as e:
            got = {"error": str(e)}
        dt = time.monotonic() - t
        if canon(got) == canon(expected):
            ok += 1
            print(f"ok   {name} ({dt:.1f}s)")
        else:
            print(f"FAIL {name} ({dt:.1f}s)\n     expected {canon(expected)}\n     got      {canon(got)}")
    print(f"\n{ok}/{len(cases)} compiled as expected")


if __name__ == "__main__":
    asyncio.run(main())
