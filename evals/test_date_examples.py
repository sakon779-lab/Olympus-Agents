# -*- coding: utf-8 -*-
"""A rule that IS date arithmetic can state its dates (agents/prometheus, 16 Nov 2026, ONODE-58).

ONODE-58 — "GET /passes/{id} says when the pass expires: created_at + months calendar months; 31
Jan + 1 month = 28 Feb" — was the first card fired after the lessons/worked/gate-0 work. Gate 0
passed, the lessons reached the round, and Prometheus was refused three times by one line of the
structure gate: "worked_examples[i] contains an absolute date". He ended BLOCKED in two minutes,
saying exactly why: the card's whole deliverable is arithmetic on absolute dates.

The rule dates from when every worked example became a QA row (PLRS-25: a report example keyed on
"2023-10-05" against a NOW()-relative seed). Since the test layers a worked example is the UNIT
layer by default, where the developer's test pins the clock. So:

  * an absolute date is refused only in an example the contract puts at ACCEPTANCE;
  * the other half: `rules_code` never reads the wall clock — `now` is an input, or the oracle
    agrees with its examples today and stops on a day nobody chose.

No LLM, no git.   Run: python evals/test_date_examples.py
"""
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Prometheus"
import agents.prometheus.agent as pa  # noqa: E402
from core.test_obligations import assign_ids  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:700])


ORACLE = '''
from datetime import datetime, timezone
import calendar

def _parse(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))

def expected(payload):
    created = _parse(payload["created_at"])
    months = payload["months"]
    y, m = divmod(created.month - 1 + months, 12)
    year, month = created.year + y, m + 1
    day = min(created.day, calendar.monthrange(year, month)[1])
    expires = created.replace(year=year, month=month, day=day)
    now = _parse(payload["now"])
    status = payload["stored_status"]
    if status == "ACTIVE" and now >= expires:
        status = "EXPIRED"
    return {"expires_at": expires.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"), "status": status}
'''


def contract(**over):
    c = {
        "ticket": "ZZD-58",
        "worked_examples": [
            {"input": {"created_at": "2026-01-15T08:30:00Z", "months": 2, "stored_status": "ACTIVE",
                       "now": "2026-02-01T00:00:00Z"},
             "expected": {"expires_at": "2026-03-15T08:30:00.000Z", "status": "ACTIVE"}},
            {"input": {"created_at": "2026-01-31T10:00:00Z", "months": 1, "stored_status": "ACTIVE",
                       "now": "2026-02-28T10:00:00Z"},
             "expected": {"expires_at": "2026-02-28T10:00:00.000Z", "status": "EXPIRED"}},
            {"input": {"created_at": "2024-01-31T10:00:00Z", "months": 1, "stored_status": "ACTIVE",
                       "now": "2024-02-29T09:59:59Z"},
             "expected": {"expires_at": "2024-02-29T10:00:00.000Z", "status": "ACTIVE"}},
        ],
        "business_rules": ["expires_at is created_at plus months calendar months, clamped to the month's last day",
                           "status is EXPIRED once now >= expires_at for a stored ACTIVE pass"],
        "error_contract": [{"condition": "no such pass", "status": 404, "body": {"detail": "pass not found"}}],
        "rules_code": ORACLE,
    }
    c.update(over)
    return assign_ids(c, None)[0]


def said(c, needle):
    return [e for e in pa._validate_contract(c) if needle in e]


print("== 1. a unit-layer example states its dates ==")
c = contract()
check("ONODE-58's shape: three examples on absolute dates, none refused for the date",
      said(c, "absolute date") == [], said(c, "absolute date"))
check("…the oracle and its examples agree, and it is no lookup table",
      not pa._check_worked_examples(c) and pa.lookup_table_oracle(c) is None,
      (pa._check_worked_examples(c), pa.lookup_table_oracle(c)))

print("\n== 2. the same example at ACCEPTANCE is still refused, with the way out ==")
at_qa = contract(test_layers={"W2": "both"})
errs = said(at_qa, "absolute date")
check("only the example the contract moved to acceptance is refused",
      len(errs) == 1 and errs[0].startswith("worked_examples[1]"), errs)
check("…and the refusal says to leave it at the unit layer, where the clock is pinned",
      "ACCEPTANCE layer" in errs[0] and "leave the example at the unit layer" in errs[0]
      and "NOW() ± INTERVAL" in errs[0], errs[0])
real = pa._example_reaches_qa


def _boom(contract_, index):
    raise RuntimeError("layers unreadable")


import core.test_obligations as to  # noqa: E402
_real_obl = to.obligations
to.obligations = lambda c_: (_ for _ in ()).throw(RuntimeError("unreadable"))
try:
    check("a contract whose layers cannot be read is judged the old, strict way",
          len(said(contract(), "absolute date")) == 3)
finally:
    to.obligations = _real_obl

print("\n== 3. the oracle never reads the wall clock ==")
for label, line in (("datetime.now()", "    now = datetime.now(timezone.utc)"),
                    ("datetime.utcnow()", "    now = datetime.utcnow()"),
                    ("datetime.datetime.now()", "    import datetime as _d\n    now = datetime.datetime.now()"),
                    ("date.today()", "    from datetime import date\n    today = date.today()"),
                    ("time.time()", "    import time\n    t = time.time()")):
    clocked = contract(rules_code=ORACLE.replace('    now = _parse(payload["now"])', line))
    errs = said(clocked, "wall clock")
    check(f"{label} in rules_code is refused, and told to take `now` as an input",
          len(errs) == 1 and '"now"' in errs[0] and "EVERY example" in errs[0], errs or clocked["rules_code"][-300:])
quiet = contract(rules_code=ORACLE + '\n# never datetime.now() here: the caller passes "now"\nNOTE = "datetime.utcnow() is banned"\n')
check("a comment or a string that only mentions it is not code", said(quiet, "wall clock") == [], said(quiet, "wall clock"))
check("an oracle that reads `now` from the payload is fine", said(contract(), "wall clock") == [])
check("no rules_code at all: nothing to say here (the structure check names the missing key)",
      pa._check_oracle_clock({"ticket": "ZZD-1"}) == [] and pa._check_oracle_clock(None) == [])

print("\n== 4. Prometheus is told how to write such a card ==")
prompt = pa.build_system_prompt("node-ts") if hasattr(pa, "build_system_prompt") else pa.SYSTEM_PROMPT
check("the skill says: dates and `now` are inputs, the examples are unit, a fixed-date rule goes to unit",
      "A RULE THAT IS DATE ARITHMETIC" in prompt and "never reads the wall clock" in prompt
      and "goes to `unit` in `test_layers`" in prompt)

print()
if FAILURES:
    print(f"FAILED {len(FAILURES)}: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
