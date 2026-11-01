# -*- coding: utf-8 -*-
"""A/B: the same prompt through LLM_CLIENT=native and =langchain, live, for one agent.

    python -m tools.ab_llm_client [Agent] [--rounds N]

Prints, per client: reply, wall time, tokens in/out, cached prompt tokens — the numbers that
have to match before the default flips from `native` to `langchain` (core/llm_langchain.py).
Costs one small DeepSeek call per client per round (the owner allows DeepSeek spend).
"""
import argparse
import contextlib
import io
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["RECORD_HISTORY"] = "0"

import core.network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402
from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()
import core.llm_client as lc  # noqa: E402

PROMPT = [{"role": "system", "content": "You are a terse assistant."},
          {"role": "user", "content": 'Reply with exactly this JSON and nothing else: '
                                      '{"action": "task_complete", "args": {"summary": "pong"}}'}]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("agent", nargs="?", default="Apollo")
    ap.add_argument("--rounds", type=int, default=1)
    a = ap.parse_args()
    settings.CURRENT_AGENT_NAME = a.agent
    recorded = []
    lc._record_usage = lambda cfg, model, provider, i, o, td, ed, cached_in=None: recorded.append(
        dict(model=model, provider=provider, i=i, o=o, cached=cached_in))
    rows = []
    for _ in range(a.rounds):
        for client in ("native", "langchain"):
            settings.LLM_CLIENT = client
            recorded.clear()
            buf = io.StringIO()
            t0 = time.perf_counter()
            with contextlib.redirect_stdout(buf):
                out = lc.query_qwen(PROMPT, agent=a.agent, think=False)
            dt = time.perf_counter() - t0
            u = recorded[-1] if recorded else {}
            rows.append((client, dt, u.get("i"), u.get("o"), u.get("cached"), out.strip()[:80].replace("\n", " ")))
    print(f"\nAgent {a.agent} · model {settings.get_llm_config(a.agent)['model']}")
    print(f"{'client':<10}{'sec':>7}{'in':>7}{'out':>6}{'cached':>8}  reply")
    for r in rows:
        print(f"{r[0]:<10}{r[1]:>7.2f}{str(r[2]):>7}{str(r[3]):>6}{str(r[4]):>8}  {r[5]}")
    same = len({r[5] for r in rows}) == 1
    print("\n" + ("✅ identical replies" if same else "⚠️ replies differ — read them before flipping the default"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
