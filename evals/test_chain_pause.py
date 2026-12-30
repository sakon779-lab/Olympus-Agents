# -*- coding: utf-8 -*-
"""OLY-59: a chain the provider's money stopped is paused, remembered and resumed.

ONODE-107 (29 Dec 2026): Prometheus's first call met DeepSeek's 402 "Insufficient Balance"; the retry
wrapper asked three times, the chain resumed once 90 s later into the same 402 and stopped, and the
card sat in To Do after the balance was topped up until a person asked what was left. No LLM, no
network, no Jira, no real chain (the spawn, the balance check, the board and the lock are stubbed;
the state file lives in a temp CHAIN_STATE_DIR).
"""
import os
import sys
import tempfile
import time

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["A2A_CHOREOGRAPHY"] = "off"
os.environ["CHAIN_STATE_DIR"] = tempfile.mkdtemp()
os.environ["CHAIN_RESUME_DELAY_S"] = "0"

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Apollo"
import a2a.choreography as ch  # noqa: E402
import core.llm_client as lc  # noqa: E402
from core import chain_pause as cp  # noqa: E402
from a2a.bus import CURRENT  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


BALANCE = ("Error: Server returned 402 - Error code: 402 - Insufficient Balance (request_id: x) - "
           "{'message': 'Insufficient Balance', 'type': 'insufficient_balance_error'}")
STUMBLE = "Error: Server returned 500 - upstream connect error"

print("== 1. the LLM client remembers a spent balance and does not ask again ==")
calls = []
_q = lc.query_qwen
try:
    def fake_query(messages, **kw):
        calls.append(kw.get("agent"))
        lc._note_spent(kw.get("agent"), {"model": "deepseek-reasoner", "base_url": "https://api.deepseek.com/v1"},
                       BALANCE)
        return BALANCE
    lc.query_qwen = fake_query
    t0 = time.time()
    _sleep = lc.time.sleep
    lc.time.sleep = lambda s: None
    try:
        lc.query_qwen_with_retry([{"role": "user", "content": "x"}], agent="Prometheus")
        check("a spent balance raises", False)
    except lc.LLMQueryError:
        check("a spent balance raises", True)
    finally:
        lc.time.sleep = _sleep
    check("…after ONE call, not three", len(calls) == 1, f"{len(calls)} calls")
    sp = lc.spent_since("prometheus", t0)
    check("spent_since finds it, case-insensitively", bool(sp) and sp["wait_s"] >= lc.LONG_SPENT_S, str(sp))
    check("…and not before it happened", lc.spent_since("Prometheus", time.time() + 5) is None)
    check("a 500 is not a spent quota", lc.quota_spent(STUMBLE) == 0)
finally:
    lc.query_qwen = _q
lc._LAST_SPENT.clear()

print("\n== 2. a halt on a spent balance is recorded, not resumed in the chain ==")
runs = []
comments = []
import core.tools.jira_ops as jo  # noqa: E402
_comment = jo.add_issue_comment
jo.add_issue_comment = lambda key, text: comments.append((key, text)) or True
try:
    def halts_spent(task, job_id=None, resume=False, **kw):
        runs.append((job_id, resume))
        lc._note_spent("Prometheus", {"model": "deepseek-reasoner", "base_url": "https://api.deepseek.com/v1"},
                       BALANCE)
        return None
    CURRENT.event = {"type": "design.requested", "payload": {"issue_key": "ZZP-107", "run_id": "r1",
                                                              "gaps": ["g"]}}
    res = ch._run_resuming(halts_spent, "Design ZZP-107", "Prometheus", "ZZP-107")
    check("the round halted (None)", res is None)
    check("no resume into the same 402", len(runs) == 1, str(runs))
    rec = cp.get("ZZP-107")
    check("the pause is recorded", bool(rec))
    check("…with the agent, its job and the event", rec and rec["agent"] == "Prometheus"
          and rec["job_id"] == runs[0][0] and rec["event"] == "design.requested", str(rec))
    check("…the payload kept, minus the old run id", rec and rec["payload"].get("gaps") == ["g"]
          and "run_id" not in rec["payload"], str(rec and rec["payload"]))
    check("the card gets one comment", len(comments) == 1 and comments[0][0] == "ZZP-107")

    print("\n== 3. a transport stumble is still resumed in the chain, and recorded nowhere ==")
    lc._LAST_SPENT.clear()
    seq = []
    def stumbles_once(task, job_id=None, resume=False, **kw):
        seq.append((job_id, resume))
        return None if not resume else "✅ done"
    CURRENT.event = {"type": "design.requested", "payload": {"issue_key": "ZZP-108"}}
    res = ch._run_resuming(stumbles_once, "Design ZZP-108", "Prometheus", "ZZP-108")
    check("resumed once from its checkpoint", res == "✅ done" and seq[1] == (seq[0][0], True), str(seq))
    check("…and not recorded as paused", cp.get("ZZP-108") is None)

    print("\n== 4. the resume pass waits for the provider, the lock and the board ==")
    spawned = []
    lines = cp.resume_pass(ask=lambda base, key: False, spawn=spawned.append,
                           done=lambda k: False, lock_held=lambda: False)
    check("DeepSeek says not available -> still paused", not spawned and "still paused" in lines[0], str(lines))
    lines = cp.resume_pass(ask=lambda base, key: True, spawn=spawned.append,
                           done=lambda k: False, lock_held=lambda: True)
    check("provider back but a chain runs -> next round", not spawned and "another chain" in lines[0], str(lines))
    rec_until = cp.get("ZZP-107")["until"]
    lines = cp.resume_pass(now=rec_until - 10, ask=lambda base, key: None, spawn=spawned.append,
                           done=lambda k: False, lock_held=lambda: False)
    check("balance cannot be asked, wait not over -> still paused", not spawned, str(lines))
    lines = cp.resume_pass(now=rec_until + 1, ask=lambda base, key: None, spawn=spawned.append,
                           done=lambda k: False, lock_held=lambda: False)
    check("…wait over -> resumed", spawned == ["ZZP-107"], str(lines))
    check("…the attempt is counted, the record kept until the chain takes it",
          cp.get("ZZP-107") and cp.get("ZZP-107")["attempts"] == 1)

    print("\n== 5. the resumed chain continues the halted job, then the record is gone ==")
    lc._LAST_SPENT.clear()
    seen = []
    def continues(task, job_id=None, resume=False, **kw):
        seen.append((job_id, resume))
        return "✅ contract published"
    res = ch._run_resuming(continues, "Design ZZP-107", "Prometheus", "ZZP-107")
    check("the paused job is resumed, not a fresh one", seen == [(runs[0][0], True)], str(seen))
    check("…and the record is consumed", cp.get("ZZP-107") is None)
    check("another agent's record is not taken", cp.take("ZZP-107", "Athena") is None)

    print("\n== 6. a paused job whose checkpoint cannot resume falls back to a fresh round ==")
    cp.record("ZZP-109", "Athena", "athe_zzp109_aaaaaa", {"type": "design.approved", "payload": {}},
              {"model": "m", "until": 0, "error": BALANCE})
    seen = []
    def refuses_resume(task, job_id=None, resume=False, **kw):
        seen.append((job_id, resume))
        return "❌ Cannot resume athe_zzp109_aaaaaa: no checkpoint" if resume else "✅ fresh"
    res = ch._run_resuming(refuses_resume, "Design ZZP-109", "Athena", "ZZP-109")
    check("resume tried, then a fresh job", res == "✅ fresh" and seen[0] == ("athe_zzp109_aaaaaa", True)
          and seen[1][1] is False and seen[1][0] != "athe_zzp109_aaaaaa", str(seen))

    print("\n== 7. a card already Done drops its record ==")
    cp.record("ZZP-110", "Prometheus", "prom_x", None, {"until": 0})
    lines = cp.resume_pass(ask=lambda b, k: True, spawn=spawned.append, done=lambda k: k == "ZZP-110",
                           lock_held=lambda: False)
    check("Done -> dropped, nothing started", cp.get("ZZP-110") is None and spawned == ["ZZP-107"], str(lines))
finally:
    jo.add_issue_comment = _comment

print("\n== 8. the KB sync round runs the pass ==")
import run_kb_sync as ks  # noqa: E402
asked = []
def fake_runner(args):
    asked.append(args[0])
    return 0, ""
_state = ks.STATE_PATH
ks.STATE_PATH = os.path.join(os.environ["CHAIN_STATE_DIR"], "state.json")
try:
    rep = ks.run_round(runner=fake_runner)
finally:
    ks.STATE_PATH = _state
check("core.chain_pause --resume is a step", "core.chain_pause" in asked and rep["steps"].get("paused", {}).get("ok"))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} failed: {FAILURES}")
    sys.exit(1)
print("✅ all chain-pause checks passed")
