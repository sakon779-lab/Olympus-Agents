# -*- coding: utf-8 -*-
"""A refusal the round meets again carries how earlier rounds got past it (20 Dec 2026, OLY-47).

After REM (arXiv 2610.27377, NeurIPS 2026 CLEA workshop): a compact memory at the start, the costly
detail withheld until the agent is seen struggling, evicted after one exposure — 27.6% vs 24.9%
resolved at 17% lower cost, while dumping the detail up front did not help. Olympus had the first
half (core/lessons' brief in a fresh round's first message) and the counts of the second
(core/worked: how many tries each rule took), but not the detail: WHAT the accepted call changed.
ONODE-80's Athena (19 Dec 2026) sent the identical refused save three times.

Now core/worked records a `fix` row when a refused action is accepted — the diff from the last
refused call to the accepted one (a reply's fenced block counted as an argument, text diffed line
by line, a call on another target not counted) — and core/guard_runtime appends the recorded
fixes of a rule to its JIT_AFTER-th refusal in a round, once per rule per round.

No LLM, no git, no network.   Run: python evals/test_recall.py
"""
import json
import os
import sys
import tempfile
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
os.environ["RECORD_HISTORY"] = "0"
STORE = tempfile.mkdtemp(prefix="recall_")
os.environ["LESSONS_DIR"] = STORE          # every read and write goes to this eval's own record

from core import lessons as L  # noqa: E402
from core import worked as W  # noqa: E402
from core import guard_runtime as gr  # noqa: E402
import core.agent_context as ac  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:900])


print("\n== 1. the diff of a fix ==")
check("a call on another target is the agent moving on, not a fix",
      W.fix_diff({"file_path": "a.ts", "x": 1}, {"file_path": "b.ts", "x": 2}) == [])
check("the same call accepted the second time → nothing to show",
      W.fix_diff({"filename": "K.csv", "x": 1}, {"filename": "K.csv", "x": 1}) == [])
long_a = "line one\n" + "\n".join(f"same {i}" for i in range(30)) + "\nthe old ending"
long_b = long_a.replace("the old ending", "the new ending")
d = W.fix_diff({"description": long_a}, {"description": long_b})
check("a change at the end of a long text is ONE line each way (not a 200-char head that never differs)",
      d == ["-  the old ending", "+  the new ending"], d)
d = W.fix_diff({"filename": "K.csv", "a": "x"}, {"filename": "K.csv", "a": "y"})
check("a short argument shows key and both values", any("a:" in x and "x" in x for x in d) and any("y" in x for x in d), d)
big = W.fix_diff({"t": "\n".join(f"a{i}" for i in range(50))}, {"t": "\n".join(f"b{i}" for i in range(50))})
check(f"never more than {W.FIX_LINES} lines", len(big) == W.FIX_LINES, len(big))

reply = ('{"action": "save_test_design", "args": {"filename": "ZZQ-1.csv"}}\n\n```json\n'
         '[{"CaseID": "TC-001", "TestType": "Negative"}]\n```')
act, args = W._parse(reply)
check("Athena's save (filename only, rows in the reply's block): the block is an argument of the diff",
      act == "save_test_design" and '"Negative"' in args.get(W.BLOCK, ""), args)
detached = '{"action": "write_file", "args": {"file_path": "a.ts", "content": "LAST_CODE_BLOCK"}}\n```ts\nexport const a = 1;\n```'
check("a LAST_CODE_BLOCK argument is the block itself", W._parse(detached)[1]["content"].strip() == "export const a = 1;")

print("\n== 2. digest: a refused action that is then accepted leaves a fix ==")
refusal = "[ERROR] [TC-001] TestType=Positive but ExpectedResult is an error (HTTP 409). Per TESTTYPE RULE it must be Negative."
sig = L.items(refusal)[0][0]
r1 = ('{"action": "save_test_design", "args": {"filename": "ZZQ-1.csv"}}\n```json\n'
      '[{"CaseID": "TC-001", "TestType": "Positive"}]\n```')
r2 = r1.replace("Positive", "Negative")
streaks = {}
rows = W.digest([("save_test_design", W._parse(r1)[1], refusal),
                 ("save_test_design", W._parse(r2)[1], "[SUCCESS] Test Design Saved")], streaks)
fx = [r for r in rows if r["k"] == "fix"]
check("one fix row: the action, its tries, the rule it got past, and what changed — row by row for test rows",
      len(fx) == 1 and fx[0]["action"] == "save_test_design" and fx[0]["tries"] == 1 and sig in fx[0]["sigs"]
      and fx[0]["diff"] == ["~ TC-001 TestType: Positive → Negative"], fx)
rd = W.fix_diff({W.BLOCK: json.dumps([{"CaseID": "TC-001", "Covers": "W1"}, {"CaseID": "TC-002", "Covers": "B1"}])},
                {W.BLOCK: json.dumps([{"CaseID": "TC-002", "Covers": "B1"}, {"CaseID": "TC-003", "Covers": "B2"},
                                      {"CaseID": "TC-009", "retire": True}])})
check("test rows: a row left out, a row added, a row retired — one line each, with what it covers",
      rd == ["- TC-001 left out (Covers W1)", "+ TC-003 added (Covers B2)", "+ TC-009 retired"], rd)
check("…next to the pass row it always wrote", any(r["k"] == "pass" for r in rows), rows)
check("…and the slot holding the refused call is cleared", not (streaks.get(W._LAST) or {}).get("save_test_design"), streaks)

print("\n== 3. the recall: the 2nd refusal of a rule in a round carries the record, once ==")
now = time.time()
with open(os.path.join(STORE, "worked.jsonl"), "w", encoding="utf-8") as f:
    for card, age, diff in (("ZZQ-7", 3, ['-  "TestType": "Positive",', '+  "TestType": "Negative",']),
                            ("ZZQ-5", 9, ['-  "TestType": "Positive"', '+  "TestType": "Negative"']),
                            ("ZZQ-5", 10, ['-  old', '+  older'])):
        f.write(json.dumps({"ts": now - age * 86400, "agent": "Athena", "project": "ZZQ", "card": card,
                            "k": "fix", "action": "save_test_design", "tries": 2, "sigs": [sig], "diff": diff,
                            "verified": True}) + "\n")
ac.set_issue_key("ZZQ-9")
gr.reset()
outs = [gr._recall("athena", "save_test_design", {"success": False, "output": refusal})["output"] for _ in range(3)]
check("1st refusal: the rule's own words only (the refusal may teach by itself)", W_MARK := L.JIT_MARK not in outs[0], outs[0][:200])
check("2nd refusal: + how earlier rounds got past it — newest first, one per card, the diff verbatim",
      L.JIT_MARK in outs[1] and outs[1].index("ZZQ-7") < outs[1].index("ZZQ-5") and outs[1].count("ZZQ-5") == 1
      and '+  "TestType": "Negative",' in outs[1] and "older" not in outs[1], outs[1])
check("3rd refusal: evicted — shown once per rule per round", L.JIT_MARK not in outs[2], outs[2][-300:])
check("the refusal's own text is untouched in front of it", outs[1].startswith(refusal))

gr.reset()
other = "[ERROR] Acceptance ids no row covers: B3"
o = [gr._recall("athena", "save_test_design", {"output": x})["output"] for x in (refusal, other, other)]
check("another rule's refusals count on their own (no record for it → nothing to add)", all(L.JIT_MARK not in x for x in o), o)

gr.reset()
blocked = {"success": False, "blocked": True, "guardrail": "tool.x", "output": refusal.replace("[ERROR] ", "")}
o = [gr._recall("athena", "save_test_design", dict(blocked))["output"] for _ in range(2)]
check("a hook's Block (no ❌ prefix) is a refusal too", L.JIT_MARK in o[1], o[1][:300])

gr.reset()
ok = [gr._recall("athena", "save_test_design", {"success": True, "output": "[SUCCESS] saved"})["output"] for _ in range(3)]
check("an answer that is no refusal is never touched", all(L.JIT_MARK not in x for x in ok))

gr.reset()
os.environ["LESSONS_JIT"] = "0"
o = [gr._recall("athena", "save_test_design", {"output": refusal})["output"] for _ in range(2)]
os.environ.pop("LESSONS_JIT")
check("LESSONS_JIT=0 turns it off", L.JIT_MARK not in o[1])

gr.reset()
ac.set_issue_key("QQZ-1")
o = [gr._recall("athena", "save_test_design", {"output": refusal})["output"] for _ in range(2)]
check("another project's record is not this one's", L.JIT_MARK not in o[1])

gr.reset()
state = {}
prev = gr.bind(state)
ac.set_issue_key("ZZQ-9")
gr._recall("athena", "save_test_design", {"output": refusal})
gr._recall("athena", "save_test_design", {"output": refusal})
gr.unbind(prev)
check("what was seen and shown lives in the guard state (checkpointed — a resume remembers)",
      state.get("_recall", {}).get("shown") == [f"save_test_design|{sig}"], state)
json.dumps(state)
check("…and that state is plain JSON", True)

print("\n== 4. run_tool hands every answer to the recall; the recall is not a lesson ==")
_orig = gr._run_tool
gr._run_tool = lambda agent, action, args, execute, **info: {"success": False, "output": refusal}
gr.reset()
try:
    o = [gr.run_tool("athena", "save_test_design", {}, None)["output"] for _ in range(2)]
finally:
    gr._run_tool = _orig
check("run_tool's 2nd refusal carries the recall", L.JIT_MARK in o[1], o[1][:200])
check("the refusal log reads the rule, not the recall riding it",
      [s for s, _ in L.items(o[1])] == [s for s, _ in L.items(refusal)], L.items(o[1]))

print("\n== 5. backfill_fixes: from recorded conversations, once per file ==")
hist = tempfile.mkdtemp(prefix="recall_hist_")
frame = "Tool Output (save_test_design): "
calls = [{"kind": "call", "messages": [{"role": "user", "content": "Design test cases for ZZQ-3"}], "response": r1},
         {"kind": "call", "messages": [{"role": "user", "content": frame + refusal}], "response": r2},
         {"kind": "call", "messages": [{"role": "user", "content": frame + "[SUCCESS] saved"}],
          "response": '{"action": "task_complete", "args": {"summary": "done"}}'}]
with open(os.path.join(hist, "Athena_x_20261219-000000.jsonl"), "w", encoding="utf-8") as f:
    f.write(json.dumps({"kind": "meta", "agent": "Athena", "started": "2026-12-19T00:00:00"}) + "\n")
    for c in calls:
        f.write(json.dumps(c) + "\n")
out = os.path.join(STORE, "bf.jsonl")
s1 = W.backfill_fixes(hist, out_path=out)
s2 = W.backfill_fixes(hist, out_path=out)
rows = [json.loads(x) for x in open(out, encoding="utf-8")]
check("one fix mined, tagged by its card from the file's own task, verified by the file's own end",
      s1["fixes"] == 1 and any(r["k"] == "fix" and r["card"] == "ZZQ-3" and r["src"].startswith("fix:")
                               and r["verified"] is True for r in rows), (s1, rows))
check("a second run mines nothing again", s2["files"] == 0 and s2["skipped"] == 1, s2)

print("\n== 6. S-Code: only verified fixes are shown; each recall is judged; a fix that helps is shared ==")
WK = os.path.join(STORE, "worked.jsonl")


def seed(rows):
    with open(WK, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(dict({"ts": now - 86400, "agent": "Athena", "project": "ZZQ"}, **r)) + "\n")


def fixrow(card, run, **kw):
    return dict({"card": card, "run": run, "k": "fix", "action": "save_test_design", "tries": 1, "sigs": [sig],
                 "diff": [f"~ TC-001 TestType: Positive → Negative ({card})"]}, **kw)


seed([fixrow("ZZQ-20", "jobA"), fixrow("ZZQ-21", "jobB"), {"card": "ZZQ-20", "run": "jobA", "k": "round", "ok": True},
      {"card": "ZZQ-21", "run": "jobB", "k": "round", "ok": False}])
fs = W.fixes("Athena", "ZZQ", "save_test_design", sig)
check("a live fix counts once its round finished well; one from a round that ended badly is a dead end",
      [f["card"] for f in fs] == ["ZZQ-20"], fs)
seed([fixrow("ZZQ-22", "jobC")])
check("…and one whose round has not finished is not shown yet", W.fixes("Athena", "ZZQ", "save_test_design", sig) == [])
seed([fixrow("ZZQ-23", "x", verified=False)])
check("a mined fix carries its file's verdict: verified False is not shown",
      W.fixes("Athena", "ZZQ", "save_test_design", sig) == [])

# the evaluators: a recall judged by the next call of the same action
seed([fixrow("ZZQ-20", "jobA", verified=True)])
ac.set_issue_key("ZZQ-30")
gr.reset()
for _ in range(2):
    gr._recall("athena", "save_test_design", {"output": refusal})
gr._recall("athena", "save_test_design", {"success": True, "output": "[SUCCESS] saved"})
ev = [json.loads(x) for x in open(WK, encoding="utf-8") if '"helped"' in x or '"missed"' in x]
check("recall shown, the next save accepted → one `helped` row naming the fix's card",
      len(ev) == 1 and ev[0]["k"] == "helped" and ev[0]["fix_cards"] == ["ZZQ-20"] and ev[0]["card"] == "ZZQ-30", ev)
gr._recall("athena", "save_test_design", {"success": True, "output": "[SUCCESS] saved again"})
ev2 = [x for x in open(WK, encoding="utf-8") if '"helped"' in x or '"missed"' in x]
check("…judged once: a later accepted save adds nothing", len(ev2) == 1, ev2)

seed([fixrow("ZZQ-20", "jobA", verified=True)])
ac.set_issue_key("ZZQ-31")
gr.reset()
for _ in range(3):
    gr._recall("athena", "save_test_design", {"output": refusal})
ev = [json.loads(x) for x in open(WK, encoding="utf-8") if '"helped"' in x or '"missed"' in x]
check("recall shown, the same rule refuses again → one `missed` row", len(ev) == 1 and ev[0]["k"] == "missed", ev)

# sharing and discrediting
helped = lambda card: {"card": card, "k": "helped", "action": "save_test_design", "sig": sig, "fix_cards": ["ZZQ-20"]}
missed = lambda card: {"card": card, "k": "missed", "action": "save_test_design", "sig": sig, "fix_cards": ["ZZQ-20"]}
seed([fixrow("ZZQ-20", "jobA", verified=True), helped("ZZQ-40")])
check("helped on ONE other card: still this project's and this agent's only",
      W.fixes("Athena", "QQZ", "save_test_design", sig) == [] and W.fixes("Hephaestus", "ZZQ", "save_test_design", sig) == [])
seed([fixrow("ZZQ-20", "jobA", verified=True), helped("ZZQ-40"), helped("ZZQ-41"), helped("ZZQ-20")])
other = W.fixes("Hephaestus", "QQZ", "save_test_design", sig)
check(f"helped on {W.SHARE_AFTER} OTHER cards (its own card does not count): every project and agent meeting the rule sees it",
      [f["card"] for f in other] == ["ZZQ-20"] and other[0]["shared"] and other[0]["helped"] == ["ZZQ-40", "ZZQ-41"], other)
note, cards = W.jit_recall("Hephaestus", "QQZ-1", "save_test_design", sig)
check("…and its note says it helped and whose it is", "helped 2 later round(s)" in note and "shared across projects" in note
      and cards == ["ZZQ-20"], note)
seed([fixrow("ZZQ-20", "jobA", verified=True), fixrow("ZZQ-24", "x", verified=True, ts=now - 3600),
      helped("ZZQ-40")])
fs = W.fixes("Athena", "ZZQ", "save_test_design", sig)
check("a fix that has helped ranks above a newer one that has not",
      [f["card"] for f in fs] == ["ZZQ-20", "ZZQ-24"], fs)
seed([fixrow("ZZQ-20", "jobA", verified=True), missed("ZZQ-50"), missed("ZZQ-51")])
check(f"missed {W.DISCREDIT_AFTER} times and never helped: no longer shown",
      W.fixes("Athena", "ZZQ", "save_test_design", sig) == [])
seed([fixrow("ZZQ-20", "jobA", verified=True), missed("ZZQ-50"), missed("ZZQ-51"), helped("ZZQ-52")])
check("…but one that also helped somewhere stays", [f["card"] for f in W.fixes("Athena", "ZZQ", "save_test_design", sig)] == ["ZZQ-20"])

print("\n== 7. a refusal the LOOP gives (no tool ran) is recorded and recalled too (ONODE-86) ==")
MD = ("🛑 ERROR: You used 'LAST_CODE_BLOCK' but didn't write a Markdown block before this. "
      "Please write the Markdown block first.")
bare = '{"action": "edit_file", "args": {"file_path": "src/a.ts", "target_text": "x", "replacement_text": "LAST_CODE_BLOCK"}}'
fixed = "```ts\nexport const a = 2;\n```\n" + bare
conv = [{"role": "system", "content": "s"}, {"role": "user", "content": "go"},
        {"role": "assistant", "content": bare}, {"role": "user", "content": MD},
        {"role": "assistant", "content": fixed}, {"role": "user", "content": "Tool Output: ✅ edited src/a.ts"}]
ex = list(W.exchanges(conv))
check("the unframed refusal is an exchange, and the framed answer still is",
      [(a, b[:8]) for a, _, b in ex] == [("edit_file", MD[:8]), ("edit_file", "✅ edited")], ex)
rows = W.digest(ex, {})
fx = [r for r in rows if r.get("k") == "fix"]
check("refused → accepted leaves a fix that says the block was missing and what it then carried",
      fx and any("no fenced block in this reply" in ln for ln in fx[0]["diff"])
      and any("export const a = 2;" in ln for ln in fx[0]["diff"]), fx)

fenced_call = '```json\n{"action": "edit_file", "args": {"file_path": "src/a.ts", "target_text": "x"}}\n```'
act, a1 = W._parse(fenced_call)
check("a fence that holds the action JSON itself is the call, never its content (ONODE-78/80)",
      act == "edit_file" and W.BLOCK not in a1 and "replacement_text" not in a1, a1)
d2 = W.fix_diff(a1, W._parse("```ts\nexport const a = 2;\n```\n" + fenced_call)[1])
check("…so the fix reads: the accepted call carried the code", any("export const a = 2;" in ln for ln in d2)
      and not any('"action"' in ln for ln in d2), d2)

seed([{"card": "ZZQ-30", "run": "jobM", "k": "fix", "agent": "Hephaestus", "action": "edit_file", "tries": 1,
       "sigs": [L.items(MD)[0][0]], "diff": fx[0]["diff"] if fx else [], "verified": True}])
ac.set_issue_key("ZZQ-31")
gr.reset()
hist = [{"role": "user", "content": "go"}]
added = []
for _ in range(2):
    before = list(hist)
    hist += [{"role": "assistant", "content": bare}, {"role": "user", "content": MD}]
    added.append(gr.recall_unframed("Hephaestus", before, hist))
check("1st loop refusal: nothing added; 2nd: the record of how ZZQ-30 got past it",
      added == [False, True] and L.JIT_MARK in hist[-1]["content"] and "ZZQ-30" in hist[-1]["content"]
      and hist[-1]["content"].startswith(MD), (added, hist[-1]["content"][:300]))
before = list(hist)
hist += [{"role": "assistant", "content": bare}, {"role": "user", "content": "Tool Output: ✅ edited src/a.ts"}]
check("a framed answer is left to run_tool (never touched here)", gr.recall_unframed("Hephaestus", before, hist) is False
      and hist[-1]["content"] == "Tool Output: ✅ edited src/a.ts")

print("\n== 8. REM's numbers: every opening of the gate is counted, and compared with before REM ==")
# the gate opens with a fix to show → `recall` shown; with none → `recall` empty (the coverage gap)
seed([fixrow("ZZQ-20", "jobA", verified=True)])
ac.set_issue_key("ZZQ-60")
gr.reset()
for _ in range(2):
    gr._recall("athena", "save_test_design", {"output": refusal})
gr._recall("athena", "save_test_design", {"success": True, "output": "[SUCCESS] saved"})
rec = [json.loads(x) for x in open(WK, encoding="utf-8") if '"recall"' in x]
check("the gate opened once with something to show → one `recall` row, shown, naming the fix card",
      len(rec) == 1 and rec[0]["shown"] is True and rec[0]["fix_cards"] == ["ZZQ-20"] and rec[0]["card"] == "ZZQ-60", rec)
seed([])
ac.set_issue_key("ZZQ-61")
gr.reset()
for _ in range(4):
    gr._recall("athena", "save_test_design", {"output": refusal})
rec = [json.loads(x) for x in open(WK, encoding="utf-8") if '"recall"' in x]
check("nothing on record: counted ONCE per rule per round as empty (not on every later refusal)",
      len(rec) == 1 and rec[0]["shown"] is False and rec[0]["fix_cards"] == [], rec)

pre = W.REM_SINCE - 86400
base_rows = ([{"k": "pass", "action": "save_test_design", "sig": sig, "tries": 2, "ts": pre}] * 3
             + [{"k": "pass", "action": "save_test_design", "sig": sig, "tries": 5, "ts": pre}] * 4
             + [{"k": "stuck", "action": "save_test_design", "sig": sig, "tries": 3, "ts": pre}] * 3
             + [{"k": "pass", "action": "save_test_design", "sig": sig, "tries": 1, "ts": pre}] * 9)
recall = lambda card, shown: {"card": card, "k": "recall", "action": "save_test_design", "sig": sig,
                              "fix_cards": ["ZZQ-20"] if shown else [], "shown": shown}
seed(base_rows + [recall("ZZQ-70", True), helped("ZZQ-70"), recall("ZZQ-71", True), missed("ZZQ-71"),
                  recall("ZZQ-72", True), recall("ZZQ-73", False),
                  {"card": "QQZ-1", "project": "QQZ", **recall("QQZ-1", True)}])
st = W.recall_stats("ZZQ", days=30)
t = st["totals"]
check("totals: opened 4 · shown 3 · empty 1 · helped 1 · missed 1 · no verdict 1 (another project left out)",
      (t["opened"], t["shown"], t["empty"], t["helped"], t["missed"], t["open"]) == (4, 3, 1, 1, 1, 1), t)
check("help rate = helped / judged; coverage = shown / opened", t["help_rate"] == 0.5 and t["coverage"] == 0.75, t)
check("before REM: 10 second refusals (tries ≥ 2), the next try passed 3 times (tries == 2); tries 1 never counts",
      (t["before_judged"], t["before_next_ok"], t["before_rate"]) == (10, 3, 0.3), t)
check("the rule's own before-REM rate rides its line", st["rules"][0]["before_judged"] == 10
      and st["rules"][0]["before_next_ok"] == 3, st["rules"])
check("per fix card: how often its fix helped", st["fixes"].get("ZZQ-20") == {"helped": 1, "missed": 1}, st["fixes"])
seed([helped("ZZQ-80")])
t = W.recall_stats("ZZQ", days=30)["totals"]
check("an outcome recorded before recalls were counted still proves a showing", t["shown"] == 1 and t["opened"] == 1
      and t["open"] == 0, t)
txt = W.format_recall_stats(W.recall_stats("ZZQ", days=30))
check("the report names the bar a recall must beat", "the rate a recall must beat" in txt and "helped 1" in txt, txt)

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
