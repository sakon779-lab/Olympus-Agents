# -*- coding: utf-8 -*-
"""What a project's FINISHED rounds did, told to the next round (core/worked.py, OLY-47).

The success half of experiential memory, with no LLM: a fact is what a tool answered. Three kinds,
after IBM's trajectory-informed memory: what finished rounds read and ran (strategy), what never
once worked (optimization), how many tries each rule took to get past (recovery).

Also here, because the first read of the record found them:
  * every loop names itself in lower case ("athena") while the log says "Athena" — the lessons
    brief shipped on 14 Nov reached no live round until this eval drove the loop the way agents do;
  * an eval's scripted round must not write into the project's record;
  * the chain told a Node repo to "run pytest"; Athena was refused 68 times for `path=`; every
    round spent a turn reading .olympus/gates.json.

Real LangGraph loop, a scripted turn, a temp store. No network.   Run: python evals/test_worked.py
"""
import json
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="olympus_worked_")
os.environ["LESSONS_DIR"] = TMP
os.environ["LOOP_CHECKPOINT"] = "0"
os.environ["RECORD_HISTORY"] = "0"

import core.lessons as L  # noqa: E402
import core.worked as W  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:700])


def said(action, **args):
    return {"role": "assistant", "content": json.dumps({"action": action, "args": args})}


def answered(text, action=""):
    return {"role": "user", "content": f"Tool Output{' (' + action + ')' if action else ''}: {text}"}


COVERS = ("[ERROR] CSV Validation Failed (2 error(s)). Fix ALL issues and call save_test_design again:\n"
          "  - [TC-004] Covers only ['E3', 'B5'] — the developer's unit layer. An acceptance row must prove E or B.\n"
          "  - [TC-020] Post-Assertions query is not scoped to this test: `SELECT 1 FROM passes WHERE plate = 'AB1'`.\n")
ONE_LEFT = ("[ERROR] CSV Validation Failed (1 error(s)). Fix ALL issues and call save_test_design again:\n"
            "  - [TC-009] Covers only ['W2'] — the developer's unit layer. An acceptance row must prove E or B.\n")
SIG_COVERS, SIG_SCOPE = [s for s, _ in L.items(COVERS)]
P = os.path.join(TMP, "worked.jsonl")


def put(agent, card, run, rows, ago_days=1.0, now=None):
    W._write(W._stamp(rows, agent, card, run, (now or time.time()) - ago_days * 86400), P)


try:
    print("== 1. a fact is what the tool answered, in a form two cards can share ==")
    check("an absolute path inside an agent's clone becomes the repo's own path",
          W.norm_path(r"D:\WorkSpace\olympus-node-demo_Hephaestus\src\app.ts") == "src/app.ts")
    check("a path outside any repo says nothing about the project",
          W.norm_path(r"C:\Users\x\notes.txt") == "" and W.norm_path("../other/x.ts") == "")
    check("a command's file argument folds: one way of running one test file",
          W.shape("npx vitest run tests/onode-56-buy.test.ts") == "npx vitest run <file>"
          and W.shape("npx vitest run tests\\a.test.ts 2>&1") == "npx vitest run <file>",
          (W.shape("npx vitest run tests/onode-56-buy.test.ts"), W.shape("npx vitest run tests\\a.test.ts 2>&1")))
    check("a piped command proves nothing about its first program (the exit code is the last one's)",
          W.shape("npx vitest run 2>&1 | tail -20") == "" and W.shape('findstr /n "a|b" src/x.ts') != "")
    check("shell plumbing is not worth telling; a build or test command is",
          not W.worth_telling("git status --short && git log --oneline -3")
          and W.worth_telling("cd mobile && npm test -- --ci") and W.worth_telling("npx tsc --noEmit"))

    print("\n== 2. one round, read turn by turn ==")
    convo = [
        {"role": "user", "content": "Design test cases for ZZW-1"},
        said("read_file", file_path=r"D:\WorkSpace\qa_Athena\test_designs\ZZW-1.csv"), answered("CaseID,…", "read_file"),
        said("read_file", path="missing.csv"), answered("[ERROR] Invalid arguments: ['path']. Allowed: ['file_path']", "read_file"),
        said("run_command", command="npx vitest run tests/a.test.ts"), answered("[SUCCESS] Command Success:\n ✓ 3"),
        said("run_command", command="python -m pytest -q"), answered("[ERROR] Command Failed (Exit Code 1):\nNo module named pytest"),
        said("run_command", command="npx vitest run"), answered("🔁 NOT RUN — `run_command` with exactly these args"),
        said("save_test_design"), answered(COVERS, "save_test_design"),
        said("save_test_design"), answered(ONE_LEFT, "save_test_design"),
        said("save_test_design"), answered("[SUCCESS] Saved 12 rows", "save_test_design"),
        said("task_complete"), answered("[ERROR] REJECTED: You have NOT created a Pull Request yet", "task_complete"),
    ]
    streaks = {}
    rows = W.digest(W.exchanges(convo), streaks)
    kinds = [(r["k"], r.get("what") or r.get("sig"), r.get("ok", r.get("tries"))) for r in rows]
    check("a read that worked is a fact; a refused one is not",
          ("read", "test_designs/ZZW-1.csv", None) in kinds and not any(k[1] == "missing.csv" for k in kinds), kinds)
    check("a command is a fact with its exit: 0, or failed; one that was not run is neither",
          ("cmd", "npx vitest run <file>", True) in kinds and ("cmd", "python -m pytest -q", False) in kinds
          and not any(k[1] == "npx vitest run" for k in kinds), kinds)
    check("recovery: the rule named in both refusals took 2 tries, the one fixed after the first took 1",
          ("pass", SIG_COVERS, 2) in kinds and ("pass", SIG_SCOPE, 1) in kinds, kinds)
    check("…and a refusal still waiting is carried, not yet judged",
          # (W._LAST is the slot holding each action's last refused arguments, for the fix diff)
          set(k for k in streaks if k != W._LAST) == {"read_file", "task_complete"}
          and "save_test_design" not in streaks, streaks)
    end_ok = {r["action"]: r["k"] for r in W.close(dict(streaks), True)}
    end_bad = {r["action"]: r["k"] for r in W.close(dict(streaks), False)}
    check("a refused task_complete on a round that then ended well was got past; on one that did not, never",
          end_ok["task_complete"] == "pass" and end_bad["task_complete"] == "stuck", (end_ok, end_bad))
    check("…and the wrong argument the round never tried again was never got past, either way",
          end_ok["read_file"] == "stuck" and end_bad["read_file"] == "stuck", (end_ok, end_bad))
    red = W.digest(W.exchanges([convo[0], said("run_project_checks"),
                                answered("[ERROR] Repo gates: FAILED", "run_project_checks")]), {})
    check("a red test run is the work, never a rule to get past", red == [], red)

    print("\n== 3. the brief: only what finished rounds on three cards share ==")
    now = time.time()
    for n in (1, 2, 3):
        card, run = f"ZZW-{n}", f"job-{n}"
        put("Hephaestus", card, run, [
            {"k": "read", "what": "src/app.ts"}, {"k": "read", "what": ".olympus/gates.json"},
            {"k": "read", "what": f"tests/zzw-{n}-thing.test.ts"}, {"k": "read", "what": f".olympus/contracts/ZZW-{n}.json"},
            {"k": "read", "what": "src/gone.ts"},
            {"k": "cmd", "what": "npx vitest run", "ok": True}, {"k": "cmd", "what": "git status --short", "ok": True},
            {"k": "round", "ok": True, "steps": 10 * n}], now=now)
    put("Hephaestus", "ZZW-1", "job-1", [{"k": "read", "what": "src/only-two.ts"}], now=now)
    put("Hephaestus", "ZZW-2", "job-2", [{"k": "read", "what": "src/only-two.ts"},
                                         {"k": "cmd", "what": "python -m pytest -q", "ok": False},
                                         {"k": "cmd", "what": "npx vitest run", "ok": False}], now=now)
    put("Hephaestus", "ZZW-4", "job-4", [{"k": "read", "what": "src/unfinished.ts"},
                                         {"k": "cmd", "what": "python -m pytest -q", "ok": False},
                                         {"k": "cmd", "what": "npx vitest run", "ok": False},
                                         {"k": "round", "ok": False, "steps": 75}], now=now)
    for n in (5, 6, 7):
        put("Hephaestus", f"ZZW-{n}", f"old-{n}", [{"k": "read", "what": "src/ancient.ts"},
                                                   {"k": "round", "ok": True, "steps": 9}], ago_days=90, now=now)
    s = W.summary("Hephaestus", "ZZW", now=now, path=P)
    files = dict(s["files"])
    check("files three finished cards read are the map; one two cards read is not",
          files.get("src/app.ts") == 3 and files.get(".olympus/gates.json") == 3 and "src/only-two.ts" not in files, files)
    check("a file named after a card is one fact about the layout",
          files.get(".olympus/contracts/<KEY>.json") == 3 and files.get("tests/<KEY>-thing.test.ts") == 3, files)
    check("what an unfinished round read, and what rounds read 90 days ago, are left out",
          "src/unfinished.ts" not in files and "src/ancient.ts" not in files and s["rounds"] == 3, (files, s["rounds"]))
    check("a command that exited 0 on three cards is told; git status is not",
          s["commands"] == [("npx vitest run", 3)], s["commands"])
    check("never worked = failed on two cards and exited 0 on none; a test run that was red twice is not that",
          s["never"] == [("python -m pytest -q", 2)], s["never"])
    check("the middle finished round's size is a number, not a guess", s["median"] == 20, s["median"])
    text = W.brief("hephaestus", "ZZW-9", now=now, path=P)
    check("the brief says whose record it is, the files, the commands and what never worked",
          "ZZW's finished rounds" in text and "src/app.ts (3)" in text and "`npx vitest run` (3)" in text
          and "`python -m pytest -q` (2)" in text and "3 Hephaestus round(s) on 3 ZZW cards" in text, text)
    check("the brief names THIS card's key, never a <KEY> a model can read as every card's file (ONODE-94)",
          ".olympus/contracts/ZZW-9.json (3)" in text and "<KEY>" not in text, text)
    for n in (11, 12, 13):          # three finished rounds that each read OTHER cards' CSVs
        put("Hephaestus", f"ZZO-{n}", f"oth-{n}", [{"k": "read", "what": "test_designs/ZZO-1.csv"},
                                                   {"k": "read", "what": f"test_designs/ZZO-{n + 50}.csv"},
                                                   {"k": "read", "what": f"test_designs/ZZO-{n}.csv"},
                                                   {"k": "round", "ok": True, "steps": 5}], now=now)
    oth = dict((W.summary("Hephaestus", "ZZO", now=now, path=P) or {}).get("files") or [])
    check("a file named after ANOTHER card is that card's business, not the layout: only the own card's counts",
          oth.get("test_designs/<KEY>.csv") == 3 and not any("ZZO-" in f for f in oth), oth)
    gone = W.summary("Hephaestus", "ZZW", now=now, path=P, exists=lambda p: p != "src/gone.ts")
    check("a file no longer on main is dropped (a card-named one cannot be looked up, and stays)",
          "src/gone.ts" not in dict(gone["files"]) and ".olympus/contracts/<KEY>.json" in dict(gone["files"]),
          gone["files"])
    other = W.summary("Hephaestus", "ZZW", now=now, path=P, exists=lambda p: False)
    check("…but a clone where NONE of them exists is another repo: nothing is dropped",
          "src/gone.ts" in dict(other["files"]), other["files"])
    check("two finished cards are not a pattern yet; another agent and another project get nothing",
          W.summary("Hephaestus", "ZZW", now=now, path=P, min_cards=4) == {}
          and W.brief("Athena", "ZZW-9", now=now, path=P) == "" and W.brief("Hephaestus", "ONODE-1", now=now, path=P) == "")
    os.environ["LESSONS_WORKED"] = "0"
    check("LESSONS_WORKED=0 turns it off", W.brief("Hephaestus", "ZZW-9", now=now, path=P) == "")
    del os.environ["LESSONS_WORKED"]

    print("\n== 4. recovery rides the rule's own line; the costly rules are ranked for people ==")
    for n, tries in ((1, 2), (2, 4)):
        L.record("Athena", "save_test_design", COVERS, key=f"ZZW-{n}", ts=now - 3600)
        put("Athena", f"ZZW-{n}", f"a-{n}", [{"k": "pass", "action": "save_test_design", "sig": SIG_COVERS, "tries": tries}],
            ago_days=0.1, now=now)
    put("Athena", "ZZW-3", "a-3", [{"k": "stuck", "action": "save_test_design", "sig": SIG_COVERS, "tries": 6}],
        ago_days=0.1, now=now)
    lesson = L.brief("athena", "ZZW-9", now=now)
    check("the lesson's line says how many tries the rounds that got past it needed, and how many never did",
          "needed 3 tries (median of 2); 1 ended still refused" in lesson, lesson[:600])
    check("…and a rule nobody recorded a recovery for says nothing extra",
          lesson.count("needed") == 1 and "Post-Assertions" in lesson, lesson)
    rank = W.costly("ZZW", path=P, now=now)
    check("--costly: the tries a rule cost, passed and stuck together, worst first",
          rank and rank[0]["sig"] == SIG_COVERS and rank[0]["lost"] == 12 and rank[0]["stuck"] == 1
          and rank[0]["passed"] == 2, rank[:2])
    check("…with the day the rule last stood in the way, and a window that can start after a fix",
          abs(rank[0]["last"] - (now - 0.1 * 86400)) < 5 and W.costly("ZZW", path=P, now=now + 3 * 86400, days=2) == [],
          rank[0])

    print("\n== 5. through the real loop, named the way agents name themselves ==")
    from core import loop_graph as lg
    script = iter([
        (said("read_file", file_path="resources/fixtures.ts"), answered("export const x = 1", "read_file")),
        (said("run_command", command="npx playwright test --list"), answered("[SUCCESS] Command Success:\n12 tests")),
        (said("save_test_design"), answered(COVERS, "save_test_design")),
        (said("save_test_design"), answered("[SUCCESS] Saved", "save_test_design")),
        (said("task_complete"), None),
    ])

    def initial(task, job_id, max_steps):
        return {"history": [{"role": "system", "content": "you are Athena"}, {"role": "user", "content": task}],
                "step": 0, "max_steps": max_steps, "done": False, "result": None}

    def turn(st):
        reply, tool = next(script)
        st["history"].append(reply)
        if tool is None:
            st["done"], st["result"] = True, "✅ MISSION ACCOMPLISHED: designed"
        else:
            st["history"].append(tool)
            st["step"] += 1
        return st

    for n in (1, 2, 3):          # Athena's own finished rounds, so the fresh one has a map to be given
        put("Athena", f"ZZW-{n}", f"a-{n}", [{"k": "read", "what": "test_designs/README.md"},
                                             {"k": "round", "ok": True, "steps": 8}], ago_days=0.2)
    final = lg.run_loop("athena", "job-live", 9, "Design test cases for ZZW-7", ("history",), initial, turn)
    first_user = next(m for m in final["history"] if m["role"] == "user")["content"]
    check("the fresh round is told what it was refused for — though the loop calls itself 'athena' (the 14 Nov bug)",
          "What earlier ZZW rounds were refused for" in first_user and "acceptance row must prove E or B" in first_user,
          first_user[:400])
    check("…and what the finished rounds read, after it",
          "ZZW's finished rounds" in first_user and "test_designs/README.md (3)" in first_user
          and first_user.index("refused for") < first_user.index("finished rounds did"), first_user[-500:])
    check("…with the system prompt untouched", final["history"][0]["content"] == "you are Athena")
    mine = [r for r in (json.loads(x) for x in open(P, encoding="utf-8")) if r.get("run") == "job-live"]
    by = {(r["k"], r.get("what") or r.get("sig")): r for r in mine}
    check("each turn's facts were recorded under the agent's one name, with the card and the job",
          {r["agent"] for r in mine} == {"Athena"} and {r["card"] for r in mine} == {"ZZW-7"}
          and ("read", "resources/fixtures.ts") in by and by[("cmd", "npx playwright test --list")]["ok"] is True, mine)
    check("…the rule it got past in one try, and the round's own verdict",
          by[("pass", SIG_COVERS)]["tries"] == 1 and by[("round", None)]["ok"] is True
          and by[("round", None)]["steps"] == 4, [r for r in mine if r["k"] in ("pass", "round")])
    live_refusals = [r for r in L._load() if r.get("card") == "ZZW-7"]
    check("…and the refusal log says 'Athena' too", live_refusals and {r["agent"] for r in live_refusals} == {"Athena"},
          live_refusals[:1])
    check("a round that ended on a failure is not a finished round",
          not W.good_end({"done": True, "result": "❌ Stalled: 3 consecutive save_test_design rejections"})
          and not W.good_end({"done": True, "result": "BLOCKED: contract gap — E4 cannot be induced on QA"})
          and not W.good_end({"done": False, "result": None}) and W.good_end({"done": True, "result": "✅ done"}))

    print("\n== 6. an eval's scripted round never writes into the project's record ==")
    from core import history_recorder as hr
    real_dir, saved_env = L._dir, os.environ.pop("LESSONS_DIR")
    L._dir = lambda: TMP                       # still the temp store; only the explicit switch is gone
    try:
        before_rows = len(L._load(P))
        check("no store of the caller's own and no recorded conversation: not recordable", not L.recordable("athena"))
        wrote = W.observe("athena", "job-eval", [], [{"role": "user", "content": "ZZW-8"},
                                                     said("read_file", file_path="a.ts"), answered("x", "read_file")])
        ended = W.round_end("athena", "job-eval", {"done": True, "result": "✅", "step": 1, "history": []}, key="ZZW-8")
        check("…so nothing is written", wrote == 0 and ended == 0 and len(L._load(P)) == before_rows, (wrote, ended))
        hr._STATE["Athena|job-real"] = {"n": 2}
        check("a round whose LLM calls the recorder wrote IS recordable, whatever case the loop uses",
              L.recordable("athena") and not L.recordable("iris"))
    finally:
        hr._STATE.pop("Athena|job-real", None)
        L._dir = real_dir
        os.environ["LESSONS_DIR"] = saved_env

    print("\n== 7. backfill from the recorded LLM calls, once, compaction-proof ==")
    hd = os.path.join(TMP, "history")
    os.makedirs(hd)
    task = {"role": "user", "content": "Implement ZZB-3. Read the design contract, code it."}
    calls = [
        ([{"role": "system", "content": "s"}, task], said("read_file", file_path="src/app.ts")["content"]),
        ([task, answered("import x")], said("run_command", command="npx tsc --noEmit")["content"]),
        # the history was compacted here: the earlier turns are gone from this call's messages
        ([{"role": "user", "content": "(summary of earlier turns)"}, answered("[SUCCESS] Command Success:\n")],
         said("task_complete")["content"]),
    ]
    with open(os.path.join(hd, "Hephaestus_job9_20261109-101010.jsonl"), "w", encoding="utf-8") as f:
        f.write(json.dumps({"kind": "meta", "agent": "Hephaestus", "started": "2026-11-09T10:10:10"}) + "\n")
        for msgs, reply in calls:
            f.write(json.dumps({"kind": "call", "messages": msgs, "response": reply}) + "\n")
    out = os.path.join(TMP, "bf.jsonl")
    s1 = W.backfill(hd, out_path=out)
    s2 = W.backfill(hd, out_path=out)
    got = L._load(out)
    check("each reply is paired with the answer the NEXT call opens on, so compaction loses nothing",
          [(r["k"], r.get("what")) for r in got] == [("read", "src/app.ts"), ("cmd", "npx tsc --noEmit"), ("round", None)],
          got)
    check("…the card is the one the file's task names, and a last reply of task_complete is a finished round",
          {r["card"] for r in got} == {"ZZB-3"} and got[-1]["ok"] is True and got[-1]["steps"] == 3
          and s1["finished"] == 1, (s1, got[-1]))
    check("…and a second backfill reads nothing twice", s2["skipped"] == 1 and s2["rows"] == 0, s2)

    print("\n== 8. what the first read of the record changed ==")
    src = open(os.path.join(ROOT, "a2a", "choreography.py"), encoding="utf-8").read()
    check("the chain's task names no test runner (it told a Node repo to run pytest)",
          all(ln.lstrip().startswith("#") for ln in src.splitlines() if "run pytest" in ln)
          and src.count("run the project's tests") >= 2)
    from core.tools.git_ops import _declared_checks_note
    repo = os.path.join(TMP, "repo")
    os.makedirs(os.path.join(repo, ".olympus"))
    check("a repo that declares no checks adds no line", _declared_checks_note(repo) == "")
    with open(os.path.join(repo, ".olympus", "gates.json"), "w", encoding="utf-8") as f:
        json.dump({"gates": [{"name": "typecheck", "run": "npx tsc --noEmit"},
                             {"name": "mobile", "run": "npm --prefix mobile test -- --ci", "if_exists": "mobile/package.json"},
                             {"name": "flows", "run": "maestro test flows", "when_changed": "mobile/"}]}, f)
    note = _declared_checks_note(repo)
    check("the workspace's first answer names the repo's declared checks, with each one's condition",
          "`npx tsc --noEmit`" in note and "`npm --prefix mobile test -- --ci` (only if mobile/package.json exists)" in note
          and "only when the branch touches mobile/" in note and note.startswith("\n"), note)
    with open(os.path.join(repo, ".olympus", "gates.json"), "w", encoding="utf-8") as f:
        f.write("{not json")
    check("a gates file nobody can read adds no line here (the gate run is where it fails loudly)",
          _declared_checks_note(repo) == "")
    from core.config import settings
    settings.CURRENT_AGENT_NAME = "Athena"
    import agents.athena.agent as athena
    seen = {}
    real_tools = dict(athena.TOOLS)
    athena.TOOLS["read_file"] = lambda file_path: seen.setdefault("read", file_path) and "content"
    athena.TOOLS["list_files"] = lambda directory=".": seen.setdefault("list", directory) and "a.csv"
    try:
        r1 = athena.execute_tool_dynamic("read_file", {"path": "test_designs/ZZW-1.csv"})
        r2 = athena.execute_tool_dynamic("list_files", {"path": "test_designs"})
        r3 = athena.execute_tool_dynamic("read_file", {"ref": "main"})
    finally:
        athena.TOOLS.clear()
        athena.TOOLS.update(real_tools)
    check("Athena's read_file / list_files take `path` as the tool's own word (68 refused turns in 45 days)",
          seen == {"read": "test_designs/ZZW-1.csv", "list": "test_designs"} and "Invalid" not in r1["output"] + r2["output"],
          (seen, r1, r2))
    check("…while a name that means something else is still refused", "Invalid arguments" in r3["output"], r3)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print()
if FAILURES:
    print(f"FAILED {len(FAILURES)}: {FAILURES}")
    sys.exit(1)
print("ALL PASS")
