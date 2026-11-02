# -*- coding: utf-8 -*-
"""A/B: Apollo in TEXT mode vs NATIVE tool-calling, live model, tools faked (2 Nov 2026).

    python -m tools.ab_tool_mode [--rounds N]

The model is real (DeepSeek through the LangChain client); the tools are not — every tool returns
a fixed, plausible answer, so the two modes see the same world and the only variable is how the
model speaks. Per question and mode it records: did the round finish, which tool it chose
first, LLM calls, tokens in/out, and turns that produced no usable action. This is the number
that decides whether APOLLO_TOOL_MODE flips to native.
"""
import argparse
import contextlib
import io
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("RECORD_HISTORY", "0")
os.environ["LOOP_CHECKPOINT"] = "0"

import core.network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402
from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()
settings.CURRENT_AGENT_NAME = "Apollo"
import core.llm_client as lc  # noqa: E402
import agents.apollo.agent as ap  # noqa: E402

FAKE = {
    "ask_guru": "PLRS-50 (S7.9a): store a session's Web Push subscription — POST /push-subscriptions "
                "with session_id, endpoint (unique) and keys {p256dh, auth}; 201 on success, 400/404/409 "
                "with verbatim details.",
    "ask_database_analyst": "SQL: SELECT count(*) FROM reservations WHERE created_at::date = current_date - 1 "
                            "→ 37",
    "ask_tech_lead": "Check-in flow: POST /sessions/checkin (src/routers/sessions.py) validates the reservation, "
                     "the GPS geofence (PLRS-16) and opens a Session row.",
    "search_test_cases_by_vector": "Found 8 test cases for PLRS-71: TC-001 warn sends push, TC-002 already "
                                   "warned is idempotent, …",
    "get_ticket_automation_coverage": "PLRS-71: 8/8 cases automated (100%).",
    "trace_code_impact": "send_push is called by sessions.warn_session; covered by tests/test_warn_push.py "
                         "and PLRS-71.robot.",
    "get_test_results": "PLRS-50 latest run: 10/10 passed (Jenkins #47).",
}
QUESTIONS = [
    ("What does PLRS-50 require?", "ask_guru"),
    ("How many reservations were created yesterday?", "ask_database_analyst"),
    ("อธิบาย flow การ check-in ของระบบจอดรถหน่อย", "ask_tech_lead"),
    ("Which test cases cover PLRS-71?", "search_test_cases_by_vector"),
    ("What breaks if I change send_push?", "trace_code_impact"),
    ("PLRS-50 ล่าสุดเทสผ่านกี่เคส?", "get_test_results"),
]


def run_one(question, mode):
    os.environ["APOLLO_TOOL_MODE"] = mode
    tools_run, usage, calls = [], [0, 0], [0]
    orig_q = ap.query_qwen_with_retry

    def counted(*a, **k):
        calls[0] += 1
        return orig_q(*a, **k)

    lc._record_usage = lambda cfg, m, p, i, o, td, ed, cached_in=None: (
        usage.__setitem__(0, usage[0] + i), usage.__setitem__(1, usage[1] + o))
    ap.query_qwen_with_retry = counted
    ap.execute_tool_dynamic = lambda a, k: tools_run.append(a) or {
        "success": True, "output": FAKE.get(a, f"✅ {a} done")}
    t0 = time.perf_counter()
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            out = ap.run_apollo_task(question, job_id=f"ab_{mode}_{abs(hash(question)) % 10**6}")
    finally:
        ap.query_qwen_with_retry = orig_q
    finished = bool(out) and not str(out).startswith(("❌", "Error"))
    wasted = calls[0] - len(tools_run) - (1 if finished else 0)
    return dict(finished=finished, first=tools_run[0] if tools_run else "-", calls=calls[0],
                tin=usage[0], tout=usage[1], wasted=max(0, wasted), sec=time.perf_counter() - t0,
                answer=str(out or "")[:70].replace("\n", " "))


def main():
    ap_ = argparse.ArgumentParser()
    ap_.add_argument("--rounds", type=int, default=1)
    a = ap_.parse_args()
    rows = []
    for _ in range(a.rounds):
        for q, want in QUESTIONS:
            for mode in ("text", "native"):
                r = run_one(q, mode)
                r.update(q=q, mode=mode, right_tool=(r["first"] == want))
                rows.append(r)
                print(f"{mode:<7} {'✅' if r['finished'] else '❌'} tool={r['first']:<30} calls={r['calls']} "
                      f"tok={r['tin']}/{r['tout']} wasted={r['wasted']} {r['sec']:.1f}s | {q[:40]}", flush=True)
    print("\nmode    finished  right-tool  calls  wasted-turns  tokens-in  tokens-out")
    for mode in ("text", "native"):
        rs = [r for r in rows if r["mode"] == mode]
        print(f"{mode:<7} {sum(r['finished'] for r in rs):>4}/{len(rs):<4} {sum(r['right_tool'] for r in rs):>6}/{len(rs):<4}"
              f"{sum(r['calls'] for r in rs):>6} {sum(r['wasted'] for r in rs):>10} {sum(r['tin'] for r in rs):>12}"
              f" {sum(r['tout'] for r in rs):>10}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
