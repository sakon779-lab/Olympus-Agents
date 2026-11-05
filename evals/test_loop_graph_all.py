# -*- coding: utf-8 -*-
"""ทุก agent วิ่งบน loop เดียวกัน (core/loop_graph.py): หยุดเพราะเหตุภายนอกแล้วกลับมาทำต่อที่เทิร์นเดิม

ทำไมมีไฟล์นี้ (1 พ.ย. 2026): Hephaestus นำร่องไปแล้วและพิสูจน์บน SOB2-12 จริง user สั่ง "ขึ้น LangGraph
ทุกตัว" — loop ของ Apollo/Athena/Artemis/Prometheus ถูกยกขึ้น _turn() ทั้งก้อนโดยไม่แก้ body ด่านนี้
ขับ loop ตัวจริงของแต่ละ agent ด้วย LLM ปลอม + tool ปลอม (ไม่เรียกโมเดล ไม่แตะ git/KB) แล้วถาม:
  1. เทิร์น 1 เรียก tool · เทิร์น 2 LLM ล่ม → รอบ HALTED, checkpoint ค้างที่ step 1
  2. resume → LLM เห็น history เดิม (มีผล tool ของเทิร์น 1) ไม่รัน tool ซ้ำ แล้วจบงานได้
     (Athena: pr_created ที่ได้จากเทิร์น 1 ยังอยู่ จึงไม่ถูกบล็อก task_complete)
  3. รอบที่จบแล้ว resume ซ้ำ = ถูกปฏิเสธพร้อมคำตัดสินเดิม (tombstone)
  4. Prometheus: รอบที่ตายด้วยคำตัดสินตัวเอง (stalled) ก็เป็น done ที่ resume ไม่ได้
  5. (5 พ.ย.) รอบที่จบแล้ว "ทำต่อ" ได้ด้วย follow_up: LLM เห็น history เดิมทั้งหมด + ข้อความใหม่เป็น
     ข้อความสุดท้าย, tool ของเทิร์น 1 ไม่รันซ้ำ, ตัวนับ stall เริ่มใหม่ (Prometheus ที่ stalled ที่ 3
     ต้องได้อีก 3 เทิร์นก่อน stall ซ้ำ — ไม่ใช่ตายทันที), budget = step เดิม + max_steps

    python evals/test_loop_graph_all.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["CHECKPOINT_DIR"] = tempfile.mkdtemp(prefix="loop_all_")
os.environ["RECORD_HISTORY"] = "0"
os.environ["ARTEMIS_SKIP_DEPLOY_GATE"] = "true"
os.environ["ARTEMIS_SERVICE_LG"] = "lg_service"   # Artemis refuses a project with no declared QA folder
os.environ["MAX_NO_ACTION_TURNS"] = "3"

from core.config import settings  # noqa: E402
from core.llm_client import LLMQueryError  # noqa: E402

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, str(extra)[:300]))


def drive(agent, module_name, run_name, tool, after_resume, expect, blank_tool_output=None,
          after_follow_up=None, expect2=None):
    """Script the LLM: turn 1 = tool call, turn 2 = outage (Halt), then `after_resume` replies."""
    settings.CURRENT_AGENT_NAME = agent
    mod = __import__(module_name, fromlist=["x"])
    run = getattr(mod, run_name)
    calls, tool_calls, seen_histories = [], [], []
    script = [f'{{"action": "{tool}", "args": {{"issue_key": "LG-1", "title": "t", "body": "b"}}}}',
              LLMQueryError("simulated outage")] + list(after_resume) + list(after_follow_up or [])

    def fake_llm(history, **kw):
        seen_histories.append([m["content"] for m in history])
        reply = script[len(calls)]
        calls.append(reply)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def fake_tool(action, args):
        tool_calls.append(action)
        return {"success": True, "output": blank_tool_output or f"FAKE OUTPUT of {action}"}

    mod.query_qwen_with_retry = fake_llm
    mod.execute_tool_dynamic = fake_tool
    job = f"lg_{agent.lower()}"

    print(f"== {agent}: tool, then outage ==")
    r1 = run(f"Do LG-1 for {agent}", job_id=job)
    check(f"{agent}: round returns None on halt", r1 is None, r1)
    saved = mod.checkpoint_state(job)
    check(f"{agent}: checkpoint halted at step 1", saved.get("halted") and saved.get("step") == 1,
          {k: saved.get(k) for k in ("halted", "step", "done")})
    check(f"{agent}: tool ran once", tool_calls == [tool], tool_calls)

    print(f"== {agent}: resume ==")
    r2 = run(f"Do LG-1 for {agent}", job_id=job, resume=True)
    check(f"{agent}: result as expected", expect(r2) if callable(expect) else r2 == expect, r2)
    check(f"{agent}: tool NOT re-run on resume", tool_calls == [tool], tool_calls)
    resumed_history = seen_histories[2] if len(seen_histories) > 2 else []
    check(f"{agent}: resumed LLM saw turn-1 tool output in history",
          any("FAKE OUTPUT" in c or "Tool Output" in c for c in resumed_history),
          [c[:60] for c in resumed_history])
    done = mod.checkpoint_state(job)
    check(f"{agent}: tombstone done=True", done.get("done") is True, done)
    r3 = run(f"Do LG-1 for {agent}", job_id=job, resume=True)
    check(f"{agent}: resume of a finished job refused", str(r3).startswith("❌ Cannot resume") and "follow_up" in str(r3), r3)
    if after_follow_up is None:
        return
    print(f"== {agent}: continue the finished job with a follow-up ==")
    n_before, step_before = len(seen_histories), done.get("step")
    r4 = run(f"Do LG-1 for {agent}", job_id=job, resume=True, max_steps=5, follow_up="The repo changed: baselines are no longer ignored. Propose again and finish.")
    check(f"{agent}: continued result as expected", expect2(r4) if callable(expect2) else r4 == expect2, r4)
    check(f"{agent}: tool NOT re-run on continue", tool_calls == [tool], tool_calls)
    cont = seen_histories[n_before] if len(seen_histories) > n_before else []
    check(f"{agent}: the LLM's first continued turn saw the follow-up LAST, after the whole history",
          cont and "FOLLOW-UP" in cont[-1] and "baselines are no longer ignored" in cont[-1]
          and any("FAKE OUTPUT" in c or "Tool Output" in c for c in cont), [c[:50] for c in cont][-3:])
    after = mod.checkpoint_state(job)
    check(f"{agent}: continued from the old step, budget extended, finished again",
          after.get("done") is True and (after.get("step") or 0) > (step_before or 0)
          and after.get("max_steps") == (step_before or 0) + 5 and after.get("history"),
          {k: after.get(k) for k in ("done", "step", "max_steps")})


print("######## Apollo ########")
drive("Apollo", "agents.apollo.agent", "run_apollo_task", "ask_guru",
      ['{"action": "task_complete", "args": {"summary": "apollo ok"}}'], "apollo ok",
      after_follow_up=['{"action": "task_complete", "args": {"summary": "apollo again"}}'], expect2="apollo again")

print("\n######## Artemis ########")
# the round resumes and completes — but it never ran a passing suite, so its result says so
# (_round_verdict, ONODE-14): the chain must not read a test round that tested nothing as a pass
drive("Artemis", "agents.artemis.agent", "run_artemis_task", "list_files",
      ['{"action": "task_complete", "args": {"summary": "artemis ok"}}'],
      lambda r: str(r).startswith("⛔ NOT A PASS") and "artemis ok" in str(r),
      after_follow_up=['{"action": "task_complete", "args": {"summary": "artemis again"}}'],
      expect2=lambda r: "artemis again" in str(r))

print("\n######## Athena ########")
# create_pr on turn 1 flips pr_created — the DoD gate must still be open after resume
drive("Athena", "agents.athena.agent", "run_athena_task", "create_pr",
      ['{"action": "task_complete", "args": {"summary": "athena ok"}}'], "athena ok",
      blank_tool_output="✅ PR Created: https://example/pr/1",
      after_follow_up=['{"action": "task_complete", "args": {"summary": "athena again"}}'], expect2="athena again")

print("\n######## Prometheus ########")
# after resume the model rambles three times → the round ends on its OWN verdict (stalled):
# done, and therefore not resumable either
drive("Prometheus", "agents.prometheus.agent", "run_prometheus_task", "get_jira_issue",
      ["thinking…", "still thinking…", "and more thinking…"],
      lambda r: str(r).startswith("❌ Stalled: 3"), blank_tool_output="{'description': 'card text'}",
      # the stall counter starts over: three MORE rambles before it stalls again (not one)
      after_follow_up=["hmm…", "hmm……", "hmm………"], expect2=lambda r: str(r).startswith("❌ Stalled: 3"))

print()
print("%d passed, %d failed" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
