# -*- coding: utf-8 -*-
"""Hermes's deploy smoke sends a HAPPY example — never one the contract says must fail (3 Nov 2026).

ONODE-6 was a validation card: every worked example was an error written bare,
`{"input": {"vehicle": 123, …}, "expected": {"detail": "vehicle must be car or motorcycle"}}`.
The smoke took the first as its happy path, got the 400 the contract promised, and halted a
correct deploy — and the LLM diagnosis then blamed a docker service named 'api' that nobody had.

No network. Run: python evals/test_hermes_smoke_pick.py
"""
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Hermes"

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:400])


from agents.hermes.agent import _is_happy_example as happy  # noqa: E402

check("a bare {detail} is an error (ONODE-6)",
      not happy({"input": {"vehicle": 123}, "expected": {"detail": "vehicle must be car or motorcycle"}}))
check("{status: 400, detail} is an error", not happy({"expected": {"status": 400, "detail": "x"}}))
check("{status: 409, body: {detail}} is an error", not happy({"expected": {"status": 409, "body": {"detail": "x"}}}))
check("{body: {detail}} with no status is an error", not happy({"expected": {"body": {"detail": "x"}}}))
check("a success body is happy", happy({"expected": {"price": 8100, "currency": "THB"}}))
check("a business 'status' string is happy (PLRS-5)", happy({"expected": {"status": "SOFT_LOCKED"}}))
check("a success body that also carries a detail field is happy",
      happy({"expected": {"detail": "booked", "booking_id": 7}}))
check("null / empty expected is not a happy path", not happy({"expected": None}) and not happy({"expected": {}}))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
