# -*- coding: utf-8 -*-
"""A/B: Artemis in TEXT mode vs NATIVE tool-calling — live model, tools faked (6 Nov 2026).

    python -m tools.ab_artemis_tool_mode [--rounds N] [--key ONODE-24] [--max-steps 30]

Why a second harness next to tools/ab_tool_mode (Apollo): Artemis is the agent that answers in
DeepSeek's DSML markup on ~95% of her turns (5-6 Nov 2026: 47/50, 48/50) and lives on
core/parser.py's six shape translators; every new shape cost a round. Her work is also the one
native mode was said to need the reference pattern for — a 250-line spec inside the call's args.
This measures exactly that, with the model real and the world fixed:

  - the QA repo's REAL files are served read-only (the card's CSV, the project's
    playwright.config.ts, the fixtures, one example spec) from the checkout on this machine
  - write_file / append_file record the content (and write it to a throwaway workspace so the
    spec-fidelity note can read it); run_project_checks answers PASSED once a spec with every
    CSV case exists, FAILED (listing the missing cases) before that; commit / push / PR succeed
  - per run: finished, LLM calls, tokens in/out, turns that produced no runnable action
    (parse failures: DSML the parser could not read, truncated JSON), turn of the first write,
    cases written, bytes written, seconds

The number that decides ARTEMIS_TOOL_MODE: wasted turns and finished, at what token cost.
"""
import argparse
import contextlib
import io
import os
import re
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("RECORD_HISTORY", "0")
os.environ["LOOP_CHECKPOINT"] = "0"
os.environ["RUN_TOKEN_CAP"] = "0"
os.environ["ARTEMIS_SKIP_DEPLOY_GATE"] = "true"   # the world is faked; no Hermes deploy signal
import core.network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402
from core.utils import force_utf8_output  # noqa: E402
force_utf8_output()
settings.CURRENT_AGENT_NAME = "Artemis"
os.environ.setdefault("ARTEMIS_STACK", "playwright")
import core.llm_client as lc  # noqa: E402
import agents.artemis.agent as aa  # noqa: E402

QA_REPO = os.environ.get("AB_QA_REPO", r"D:\Project\qa-automation-repo")
SERVICE = os.environ.get("AB_SERVICE", "node_demo")


def _read(rel):
    p = os.path.join(QA_REPO, rel)
    with open(p, encoding="utf-8") as f:
        return f.read()


def _csv_cases(csv_text):
    return re.findall(r"^(TC-\d{3})", csv_text, flags=re.M)


class World:
    """One fixed, read-only world per run; writes go to a throwaway workspace."""

    def __init__(self, key):
        self.key = key
        self.csv = _read(f"test_designs/{key}.csv")
        self.cases = _csv_cases(self.csv)
        self.ws = tempfile.mkdtemp(prefix=f"ab_artemis_{key}_")
        os.makedirs(os.path.join(self.ws, "test_designs"), exist_ok=True)
        with open(os.path.join(self.ws, "test_designs", f"{key}.csv"), "w", encoding="utf-8") as f:
            f.write(self.csv)
        self.spec_rel = f"tests/{SERVICE}/{key}.spec.ts"
        self.written = ""
        self.tools_run = []
        self.first_write_turn = None
        self.turn = 0

    def exec(self, action, args):
        self.tools_run.append(action)
        a = args or {}
        try:
            if action == "git_setup_workspace":
                return ok("✅ Workspace Ready! (branch feature/%s-Artemis-ab)" % self.key)
            if action == "get_jira_issue":
                return ok("{'success': True, 'issue_key': '%s', 'summary': '(card text served by the "
                          "A/B harness — the CSV is your command)'}" % self.key)
            if action == "read_file":
                rel = str(a.get("file_path", "")).replace("\\", "/")
                if rel == f"test_designs/{self.key}.csv":
                    return ok(self.csv)
                if rel == self.spec_rel and self.written:
                    return ok(self.written)
                p = os.path.join(QA_REPO, rel)
                if os.path.isfile(p):
                    with open(p, encoding="utf-8") as f:
                        return ok(f.read()[:12000])
                return bad(f"❌ Error: File not found at {rel}")
            if action == "list_files":
                d = str(a.get("directory", ".")).replace("\\", "/")
                p = os.path.join(QA_REPO, d)
                if os.path.isdir(p):
                    names = sorted(n for n in os.listdir(p) if n not in ("node_modules", ".git"))
                    return ok("\n".join(names[:60]))
                return bad(f"❌ Error: directory not found: {d}")
            if action in ("write_file", "append_file"):
                rel = str(a.get("file_path", "")).replace("\\", "/")
                content = str(a.get("content", ""))
                if len(content) < 10:
                    return bad("Error: content missing.")
                if rel == self.spec_rel:
                    self.written = (self.written + "\n" + content) if action == "append_file" else content
                    if self.first_write_turn is None:
                        self.first_write_turn = self.turn
                p = os.path.join(self.ws, rel)
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "a" if action == "append_file" else "w", encoding="utf-8") as f:
                    f.write(content if action == "write_file" else "\n" + content)
                return ok(f"✅ File Written: {p}")
            if action == "run_project_checks":
                have = set(re.findall(r"test\(\s*['\"`](TC-\d{3})", self.written))
                missing = [c for c in self.cases if c not in have]
                if not self.written or missing:
                    return bad("Repo gates: FAILED\n- %s-e2e: failed\n  missing cases: %s" % (SERVICE, ", ".join(missing) or "(no spec written)"))
                return ok("Repo gates: PASSED\n- %s-e2e: passed (%d tests)\n- %s-visual: passed\nTest files the passing gates ran: %s"
                          % (SERVICE, len(have), SERVICE, self.spec_rel))
            if action == "propose_baselines":
                return ok("✅ proposed 0 new baseline(s) (the harness takes no screenshots)")
            if action in ("git_commit", "git_push", "create_pr", "git_pull"):
                return ok(f"✅ {action} done (harness)")
            return ok(f"✅ {action} done (harness)")
        except Exception as e:  # noqa: BLE001
            return bad(f"Error executing {action}: {e}")


def ok(text):
    return {"success": True, "output": text}


def bad(text):
    return {"success": False, "output": text}


def run_one(key, mode, max_steps):
    os.environ["ARTEMIS_TOOL_MODE"] = mode
    world = World(key)
    usage, calls, unparsed = [0, 0], [0], [0]
    orig_q, orig_exec = aa.query_qwen_with_retry, aa.execute_tool_dynamic

    def counted(*a, **k):
        calls[0] += 1
        world.turn = calls[0]
        return orig_q(*a, **k)

    lc._record_usage = lambda cfg, m, p, i, o, td, ed, cached_in=None: (
        usage.__setitem__(0, usage[0] + i), usage.__setitem__(1, usage[1] + o))
    aa.query_qwen_with_retry = counted
    aa.execute_tool_dynamic = world.exec
    settings.__class__.AGENT_WORKSPACE = property(lambda self: world.ws)
    buf = io.StringIO()
    t0 = time.perf_counter()
    try:
        with contextlib.redirect_stdout(buf):
            out = aa.run_artemis_task(f"Automate the test cases for ticket {key} against the deployed QA env.",
                                      job_id=f"ab_{mode}_{int(t0) % 10**6}", max_steps=max_steps)
    finally:
        aa.query_qwen_with_retry, aa.execute_tool_dynamic = orig_q, orig_exec
    log = buf.getvalue()
    unparsed[0] = log.count("no action JSON") + log.count("content missing")   # (the Sanitize line is DEBUG now)
    finished = bool(out) and not str(out).startswith(("❌", "⛔", "Error"))
    cases_written = len(set(re.findall(r"test\(\s*['\"`](TC-\d{3})", world.written)))
    wasted = max(0, calls[0] - len(world.tools_run) - (1 if finished else 0))
    return dict(mode=mode, finished=finished, calls=calls[0], tin=usage[0], tout=usage[1], wasted=wasted,
                unparsed=unparsed[0], first_write=world.first_write_turn or "-", cases=cases_written,
                total=len(world.cases), bytes=len(world.written), sec=time.perf_counter() - t0,
                result=str(out or "")[:80].replace("\n", " "))


def main():
    ap_ = argparse.ArgumentParser()
    ap_.add_argument("--rounds", type=int, default=1)
    ap_.add_argument("--key", default="ONODE-24")
    ap_.add_argument("--max-steps", type=int, default=30)
    a = ap_.parse_args()
    rows = []
    for _ in range(a.rounds):
        for mode in ("text", "native"):
            r = run_one(a.key, mode, a.max_steps)
            rows.append(r)
            print(f"{mode:<7} {'✅' if r['finished'] else '❌'} calls={r['calls']:<3} first_write=turn {r['first_write']:<3} "
                  f"cases={r['cases']}/{r['total']} bytes={r['bytes']:<6} wasted={r['wasted']} unparsed={r['unparsed']} "
                  f"tok={r['tin']}/{r['tout']} {r['sec']:.0f}s | {r['result']}", flush=True)
    print("\nmode    finished  calls  wasted  unparsed  first-write  cases     tokens-in  tokens-out")
    for mode in ("text", "native"):
        rs = [r for r in rows if r["mode"] == mode]
        fw = [r["first_write"] for r in rs if r["first_write"] != "-"]
        print(f"{mode:<7} {sum(r['finished'] for r in rs):>4}/{len(rs):<4} {sum(r['calls'] for r in rs):>5} "
              f"{sum(r['wasted'] for r in rs):>7} {sum(r['unparsed'] for r in rs):>9} "
              f"{(sum(fw) / len(fw)) if fw else 0:>11.1f} {sum(r['cases'] for r in rs):>5}/{sum(r['total'] for r in rs):<4}"
              f"{sum(r['tin'] for r in rs):>12} {sum(r['tout'] for r in rs):>11}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
