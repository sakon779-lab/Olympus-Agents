# -*- coding: utf-8 -*-
"""A developer who is right can say so: contest_defect (16 Nov 2026, ONODE-60).

QA reported "TC-004 expects the txn_id stored exactly as received" as an APP DEFECT. The card's
own B2 says the txn_id is stored trimmed. Hephaestus changed nothing — correctly — wrote a test
pinning B2, said why in his summary, and the Definition of Done refused his task_complete three
times ("You changed TEST files but NO source files"). The round ended, nobody held the row, and
the chain stopped. A sentence in a summary is something the chain cannot read.

What this proves, with no LLM and no network:
  1. the lines a contest travels as (core/amend_scope) reach the test designer as disputes
  2. contest_defect: only a defect the round was handed, only against an obligation the contract has
  3. the real loop: ONODE-60's round finishes on a contest — and is still refused without one
  4. the chain: a contest goes to the test designer and the developer is skipped; a second
     contest of the card is a person's; a row waiting as a dispute is not reported to him again

Run: python evals/test_defect_contest.py
"""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["RECORD_HISTORY"] = "0"
os.environ["CHECKPOINT_DIR"] = tempfile.mkdtemp(prefix="contest_eval_ckpt_")
os.environ["CHAIN_STATE_DIR"] = tempfile.mkdtemp(prefix="contest_eval_chain_")
os.environ["LESSONS_DIR"] = tempfile.mkdtemp(prefix="contest_eval_lessons_")
os.environ["HEPHAESTUS_STACK"] = "node-ts"
os.environ["OLYMPUS_TDD"] = "off"
os.environ["OLYMPUS_OBLIGATIONS"] = "off"

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail != "":
            print("        " + str(detail)[:900])


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t", GIT_TERMINAL_PROMPT="0")
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env)
    if r.returncode != 0:
        raise RuntimeError("git %s: %s%s" % (" ".join(args), r.stdout, r.stderr))
    return r.stdout.strip()


def put(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text)


import core.amend_scope as am  # noqa: E402

DEFECT = ("APP DEFECT: ZZH-60: TC-004 — the row expects \"201 with txn_id ' txn_<dynamic_id> ' stored and "
          "echoed EXACTLY as received\"; the app does 'echoes the trimmed txn_id'")
TASK = (f"REVISION for ZZH-60. The reviewer asked for these specific fixes:\n  - {DEFECT}\n"
        f"  - APP DEFECT: ZZH-60: TC-009 — the row expects '409'; the app does '201'\n")

print("== 1. the lines a contest travels as ==")
check("defect_cases reads the rows a task hands over", am.defect_cases(TASK) == [("ZZH-60", "TC-004"), ("ZZH-60", "TC-009")])
rows = [{"card": "ZZH-60", "case_id": "TC-004", "rule_id": "B2",
         "rule": "the gateway txn_id is trimmed once at the boundary and the trimmed value is stored and echoed",
         "reason": "the row describes the ONODE-29 behaviour this card replaces"}]
line = am.format_contests(rows)
check("one line per contested row: card, case, rule id, the rule's text, the reason",
      line.startswith("DEFECT CONTESTED: ZZH-60: TC-004 — B2: «the gateway txn_id is trimmed")
      and "this card replaces" in line, line)
check("…read back from a round's result", am.parse_contests("summary\n" + line + "\nmore") == [line])
disp = am.contests_as_disputes([line], "ZZH-60")
check("…and turned into the CSV DISPUTE line the test designer's round reads",
      len(disp) == 1 and disp[0].startswith("CSV DISPUTE: ZZH-60: TC-004 — the developer contests")
      and "of ZZH-60's contract B2: «" in disp[0] and am.disputed_cases(disp[0]) == {"ZZH-60": ["TC-004"]}, disp)

print("\n== 2. contest_defect: a handed defect, a real obligation ==")
from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Hephaestus"
tmp = tempfile.mkdtemp(prefix="contest_loop_")
bare = os.path.join(tmp, "app.git").replace("\\", "/")
git(tmp, "init", "-q", "--bare", "--initial-branch=main", bare)
ws = os.path.join(tmp, "ws")
git(tmp, "clone", "-q", bare, ws)
put(ws, "package.json", '{"name": "app", "type": "module", "scripts": {"test": "vitest run"}}\n')
put(ws, "src/passes.ts", "export const canonical = (t: string) => t.trim();\n")
git(ws, "add", ".")
git(ws, "commit", "-q", "-m", "init")
git(ws, "push", "-q", "origin", "main")
git(ws, "checkout", "-q", "-b", "feature/ZZH-60-hephaestus-x")
settings.__class__.AGENT_WORKSPACE = property(lambda self: ws)

import agents.hephaestus.agent as ha  # noqa: E402
import core.agent_context as ac  # noqa: E402
import core.contract_store as cs  # noqa: E402
import core.guard_runtime as gr  # noqa: E402

CONTRACT = {"ticket": "ZZH-60",
            "business_rules": ["B1 stand-in: lookup uses the trimmed txn_id",
                               "the gateway txn_id is trimmed once at the boundary and the trimmed value is stored and echoed"],
            "error_contract": [{"condition": "trimmed txn_id backs another purchase", "status": 409,
                                "body": {"detail": "txn_id already used for a different purchase"}}]}
_real_contract = cs.contract_from_git
cs.contract_from_git = lambda key: CONTRACT if str(key).upper() == "ZZH-60" else None
ac.set_issue_key("ZZH-60")
gr.reset()
try:
    ha._ROUND_TASK["text"] = "Implement ZZH-60. Read the design contract, code it."
    out = ha.contest_defect("TC-004", "B2", "the app trims on purpose")
    check("a round that was handed no defect cannot contest", out.startswith("❌ contest_defect refused")
          and "not handed an app defect" in out, out)
    ha._ROUND_TASK["text"] = TASK
    out = ha.contest_defect("TC-777", "B2", "x")
    check("a row that is not one of the handed defects is refused, naming them",
          out.startswith("❌") and "ZZH-60 TC-004, ZZH-60 TC-009" in out, out)
    out = ha.contest_defect("TC-004", "B9", "the app trims on purpose")
    check("an obligation the contract does not have is refused, with the ids it does have",
          out.startswith("❌") and "has no obligation B9" in out and "B1, B2, E1" in out and "fix the app" in out, out)
    check("…and so is a contest with no reason", ha.contest_defect("TC-004", "B2", "  ").startswith("❌"))
    check("nothing was recorded by the refusals", ha._contested_rows() == [])
    out = ha.contest_defect("tc-004", "b2", "the row describes the old stored-as-received behaviour")
    check("a handed defect against a real rule is recorded, quoting the rule",
          out.startswith("✅ Contest recorded: ZZH-60 TC-004 against ZZH-60 B2 — «the gateway txn_id is trimmed")
          and "Still yours to fix or contest: ZZH-60 TC-009" in out and "Do NOT change the code" in out, out)
    check("…one defect is still open, so the round is not all-contested", not ha._every_defect_contested(ha._contested_rows()))
    out = ha.contest_defect("TC-009", "E1", "the 409 fires on the trimmed key, as E1 says")
    check("…the last one contested: told to finish, no code and no PR expected",
          "Every defect handed to you is now contested" in out and ha._every_defect_contested(ha._contested_rows()), out)
    check("the tool is granted by the role, declared with its guardrail, and described to the model",
          "contest_defect" in ha.TOOLS and "contest_defect(case_id, rule_id, reason)" in ha.SYSTEM_PROMPT
          and "contest_defect" in ha.TOOL_SCHEMAS)

    print("\n== 3. the real loop: ONODE-60's round ==")
    ha.run_repo_gates = lambda workspace: {"ok": True, "results": [], "declared": True}
    ha._open_pr_count = lambda workspace, branch: 0
    ha.TOOLS["git_setup_workspace"] = lambda **kw: "✅ Workspace Ready!"
    ha.TOOLS["run_command"] = lambda command, **kw: "✅ Command Success:\n"
    script, seen = [], []

    def llm(history, **kw):
        seen.append(str(history[-1].get("content", "")))
        return script.pop(0)
    ha.query_qwen_with_retry = llm
    # what he had done on ONODE-60: a test pinning the contract's rule, committed, no source change
    put(ws, "tests/zzh-60-canonical.test.ts", "it('[B2] stores the trimmed txn_id', () => expect(' a '.trim()).toBe('a'));\n")
    git(ws, "add", ".")
    git(ws, "commit", "-q", "-m", "ZZH-60: pin TC-004 to contract B2")
    ONE = f"REVISION for ZZH-60. The reviewer asked for these specific fixes:\n  - {DEFECT}\n"
    done = '{"action": "task_complete", "args": {"summary": "TC-004 contradicts the contract (B2); nothing changed in src/."}}'
    setup = '{"action": "git_setup_workspace", "args": {"issue_key": "ZZH-60"}}'

    gr.reset()
    script[:] = [setup, done, done, done]
    out = ha.run_hephaestus_task(ONE, job_id="contest_eval_a", max_steps=6)
    check("WITHOUT a contest the tests-only round is refused as before — three times, then it ends stalled",
          str(out).startswith("❌") and "TEST files but NO source files" in str(out), str(out)[:400])

    gr.reset()
    script[:] = [setup,
                 '{"action": "contest_defect", "args": {"case_id": "TC-004", "rule_id": "B2", "reason": '
                 '"the row describes the stored-as-received behaviour this card replaces"}}',
                 done]
    seen.clear()
    out = ha.run_hephaestus_task(ONE, job_id="contest_eval_b", max_steps=6)
    check("WITH the contest the same round finishes: no code change, and the line the chain reads",
          str(out).startswith("↩️ DEFECTS CONTESTED — no code change")
          and "DEFECT CONTESTED: ZZH-60: TC-004 — B2: «the gateway txn_id is trimmed" in str(out), str(out)[:500])
    check("…he was told the contest was recorded before he finished", any("Contest recorded: ZZH-60 TC-004" in s for s in seen), seen[-2:])
    check("…and his own summary rides along", "nothing changed in src/" in str(out))

    print("\n== 4. the chain ==")
    import a2a.choreography as ch  # noqa: E402
    import core.tools.jira_ops as jo  # noqa: E402
    NOTES = []
    _orig_comment = jo.add_issue_comment
    jo.add_issue_comment = lambda key, body: NOTES.append((key, body)) or True
    res = str(out)
    ev = ch._contested_events("ZZH-60", res)
    check("a contest that changed no code → design.approved for the test designer, the dispute as the gap",
          isinstance(ev, list) and len(ev) == 1 and ev[0]["type"] == "design.approved"
          and ev[0]["payload"]["gaps"][0].startswith("CSV DISPUTE: ZZH-60: TC-004 — the developer contests")
          and ev[0]["payload"]["requested_by"] == "the developer (contest_defect)", ev)
    check("…the next round is CSV-only: the developer is skipped once the row is approved",
          ch._take_csv_only("ZZH-60") is True)
    check("…and the row is one this card may now amend (it was disputed)",
          "TC-004" in am.disputed_cases("\n".join(ev[0]["payload"]["gaps"])).get("ZZH-60", []))
    check("no contest in the result → None, the caller goes on as it always did",
          ch._contested_events("ZZH-60", "✅ PR opened, 3 tests added") is None)
    ev2 = ch._contested_events("ZZH-60", res)
    check("the SAME card contested a second time → no event, and the card says a person decides",
          ev2 == [] and NOTES and NOTES[-1][0] == "ZZH-60" and "a person decides" in NOTES[-1][1], (ev2, NOTES))
    mixed = "✅ fixed TC-009 in src/passes.ts, PR updated\n" + am.format_contests(rows)
    ch._DEFECT_CONTESTS.clear()
    ev3 = ch._contested_events("ZZH-61", mixed.replace("ZZH-60", "ZZH-61"))
    check("some fixed, some contested → None (the PR goes to review) and the contested row waits as a dispute",
          ev3 is None and ch._CSV_DISPUTES.get("ZZH-61") and "TC-004" in ch._CSV_DISPUTES["ZZH-61"][0], (ev3, ch._CSV_DISPUTES))
    src = open(os.path.join(ROOT, "a2a", "choreography.py"), encoding="utf-8").read()
    check("both developer rounds (the first after QA, the revision) read the contest before anything else",
          src.count("contested = _contested_events(key, res)") == 2)
    check("QA's next run does not send a waiting row to the developer again",
          "held = {(c, t) for c, ts in disputed_cases" in src and "if not (set(defect_cases(d)) & held)" in src)
    check("the developer is told the verb in the defect note itself",
          "contest_defect(case_id, rule_id, reason)" in ch.APP_DEFECT_NOTE)
    jo.add_issue_comment = _orig_comment
finally:
    cs.contract_from_git = _real_contract

print("== the developer's reason reaches the test designer whole (ONODE-94, 24 Dec 2026) ==")
from core.amend_scope import format_contests as _fc, contests_as_disputes as _cad, parse_contests as _pcs
_long = ("ONODE-94 B4 states the row is the ONLY row for that gateway call. " * 4
         + "TC-022 performs TWO gateway calls on the same canonical txn_id, so two rows are correct.")
_d = _cad(_pcs(_fc([{"card": "ZZC-60", "case_id": "TC-022", "rule_id": "B4", "rule": "one row per call", "reason": _long}])), "ZZC-94")
check("the contest's full reason survives into the CSV DISPUTE line", _d and "TWO gateway calls" in _d[0], _d)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
