# -*- coding: utf-8 -*-
"""What this project's earlier rounds were refused for, told to the next round (core/lessons.py, OLY-47).

Experiential memory without an LLM: every refusal is a guardrail's own words, so the log is ground
truth, not a model's reflection. Real LangGraph loop, a scripted turn, a temp log. No network.

Run: python evals/test_lessons.py
"""
import json
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="olympus_lessons_")
os.environ["LESSONS_DIR"] = TMP
os.environ["LOOP_CHECKPOINT"] = "0"

import core.lessons as L  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:600])


COVERS = ("[ERROR] CSV Validation Failed (2 error(s)). Fix ALL issues and call save_test_design again:\n"
          "  - [TC-004] Covers only ['E3', 'B5'] — the developer's unit layer. An acceptance row must prove E or B.\n"
          "  - [TC-020] Post-Assertions query is not scoped to this test: `SELECT 1 FROM passes WHERE plate = 'AB1'`.\n")
COVERS2 = COVERS.replace("TC-004", "TC-011").replace("['E3', 'B5']", "['W2']").replace("TC-020", "TC-002")

try:
    print("== 1. one rule refusing two cards reads as one lesson ==")
    a, b = L.items(COVERS), L.items(COVERS2)
    check("a refusal that lists problems is one lesson per problem", len(a) == 2, a)
    check("…and the case-specific parts fold away (row ids, quoted values, lists)",
          [s for s, _ in a] == [s for s, _ in b], ([s for s, _ in a], [s for s, _ in b]))
    check("…while each lesson keeps the rule's own words", "acceptance row must prove E or B" in a[0][1])
    check("a single refusal stays whole", len(L.items("❌ REJECTED: You have NOT created a Pull Request yet")) == 1)

    print("\n== 2. what is NOT a lesson ==")
    check("a success is not", L.rows("Athena", "save_test_design", "✅ saved", "ONODE-1", 1) == [])
    check("a file that is not there is navigation, not a lesson",
          L.rows("Artemis", "read_file", "❌ Error: File not found at D:\\x", "ONODE-1", 1) == [])
    check("…but a wrong argument to a read IS (the model keeps calling it wrong)",
          len(L.rows("Athena", "read_file", "[ERROR] Invalid arguments: ['path']. Allowed: ['file_path']",
                     "ONODE-1", 1)) == 1)
    msgs = [{"role": "assistant", "content": '{"action": "run_command", "args": {"command": "npx vitest run"}}'},
            {"role": "user", "content": "Tool Output: [ERROR] Command Failed (Exit 1)"}]
    check("a red test run is TDD at work, never a lesson", list(L.refusals_in(msgs)) == [])

    print("\n== 3. ranking: two cards at least, recent first ==")
    now = time.time()
    p = os.path.join(TMP, "refusals.jsonl")
    L.record("Athena", "save_test_design", COVERS, key="ZZL-1", ts=now - 3 * 86400)
    L.record("Athena", "save_test_design", COVERS2, key="ZZL-2", ts=now - 86400)
    L.record("Athena", "create_pr", "❌ PR Error: only on one card", key="ZZL-2", ts=now)
    L.record("Athena", "save_test_design", COVERS, key="ZZL-3", ts=now - 90 * 86400)   # too old
    L.record("Hephaestus", "save_test_design", COVERS, key="ZZL-4", ts=now)            # another agent
    ls = L.lessons("Athena", "ZZL", now=now)
    check("the two rules seen on two cards are the lessons; a one-card refusal is not",
          len(ls) == 2 and all(len(x["cards"]) == 2 for x in ls), [(x["sig"], x["cards"]) for x in ls])
    check("…a refusal older than the window and another agent's are left out",
          all("ZZL-3" not in x["cards"] and "ZZL-4" not in x["cards"] for x in ls))
    text = L.brief("Athena", "ZZL-9")
    check("the brief names each rule with its latest words and the cards it cost",
          "ZZL-1, ZZL-2" in text and "acceptance row must prove E or B" in text and "TC-011" in text, text)
    check("another project's round gets nothing", L.brief("Athena", "ONODE-1") == "")
    os.environ["LESSONS"] = "0"
    check("LESSONS=0 turns it off", L.brief("Athena", "ZZL-9") == "")
    del os.environ["LESSONS"]

    print("\n== 4. through the real loop: a refusal a turn produced is recorded; a fresh round is told ==")
    from core import loop_graph as lg
    open(p, "w").close()
    for k in ("ZZL-1", "ZZL-2"):
        L.record("Athena", "save_test_design", COVERS, key=k, ts=now - 3600)
    replies = iter(['{"action": "save_test_design", "args": {}}', '{"action": "task_complete", "args": {}}'])

    def initial(task, job_id, max_steps):
        return {"history": [{"role": "system", "content": "you are Athena"},
                            {"role": "user", "content": task}], "step": 0, "max_steps": max_steps, "done": False}

    def turn(st):
        hist = st["history"]
        hist.append({"role": "assistant", "content": next(replies)})
        if '"save_test_design"' in hist[-1]["content"]:
            hist.append({"role": "user", "content": "Tool Output (save_test_design): " + COVERS2})
            st["step"] += 1
        else:
            st["done"] = True
        return st

    # "athena", as every agent names its own loop — the log says "Athena". With one spelling on
    # both sides this eval passed on 14 Nov while no live round was ever told a lesson.
    final = lg.run_loop("athena", "job-zzl", 5, "Design test cases for ZZL-7", ("history",), initial, turn)
    first_user = next(m for m in final["history"] if m["role"] == "user")["content"]
    check("the fresh round's first message carries the lessons", "What earlier ZZL rounds were refused for" in
          first_user and "acceptance row must prove E or B" in first_user, first_user[:300])
    check("…the system prompt is untouched", final["history"][0]["content"] == "you are Athena")
    rs = [json.loads(x) for x in open(p, encoding="utf-8")]
    mine = [r for r in rs if r.get("card") == "ZZL-7"]
    check("the turn's refusal was recorded, one row per rule, with the card",
          len(mine) == 2 and all(r["action"] == "save_test_design" for r in mine), mine)

    print("\n== 5. backfill from the recorded LLM calls, once ==")
    hd = os.path.join(TMP, "history")
    os.makedirs(hd)
    with open(os.path.join(hd, "Athena_job1_20261109-101010.jsonl"), "w", encoding="utf-8") as f:
        f.write(json.dumps({"kind": "meta", "agent": "Athena", "started": "2026-11-09T10:10:10"}) + "\n")
        f.write(json.dumps({"kind": "call", "messages": [
            {"role": "system", "content": "s"}, {"role": "user", "content": "Design test cases for ZZB-3"},
            {"role": "assistant", "content": '{"action": "save_test_design", "args": {}}'},
            {"role": "user", "content": "Tool Output (save_test_design): " + COVERS}]}) + "\n")
    out = os.path.join(TMP, "bf.jsonl")
    s1 = L.backfill(hd, out_path=out)
    s2 = L.backfill(hd, out_path=out)
    got = [json.loads(x) for x in open(out, encoding="utf-8") if '"sig"' in x]
    check("a recorded refusal becomes rows with the card the round was given",
          s1["refusals"] == 2 and {r["card"] for r in got} == {"ZZB-3"}, (s1, got[:1]))
    check("…and a second backfill reads nothing twice", s2["skipped"] == 1 and s2["refusals"] == 0, s2)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print()
if FAILURES:
    print(f"FAILED {len(FAILURES)}: {FAILURES}")
    sys.exit(1)
print("ALL PASS")
