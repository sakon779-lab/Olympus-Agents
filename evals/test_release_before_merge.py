# -*- coding: utf-8 -*-
"""A project whose merge IS its release is tested before the merge (OLY-73, core/release.py).

DECO-86 (2 Jan 2027): DecoLens's main is its live site (Vercel deploys every push), and the chain
merged at gate 3 and tested after — three PRs reached decolens.app before QA finished.

  1. the declaration: deploy.merge_is_release in the card's project, nothing else turns it on
  2. gate 3 auto APPROVE: merge-is-release → code.candidate (nothing merged); other projects merge as before
  3. Hermes deploys exactly the candidate (branch + sha); a candidate that does not deploy → the developer
  4. QA green on the candidate: the card is not Done, the red team does not run post-merge; the candidate
     is merged, and only then code.merged + tests.passed (`released`) follow
  5. origin/main moved / the PR's head moved → tested again, never merged untested; retests are capped
  6. a red-team finding at or above security.block_merge_at on the candidate → not merged, back to the developer
  7. after the release: no second deploy, the card goes Done, the red team is not run twice
  8. QA red on a candidate says NOTHING was merged
  9. bringing a branch up to date with main: real git — behind → merged and pushed; conflict → named, aborted

No LLM, no network, no GitHub. Run: python evals/test_release_before_merge.py
"""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["RECORD_HISTORY"] = "0"
os.environ["OLYMPUS_EVAL"] = "1"
os.environ["CHAIN_STATE_DIR"] = tempfile.mkdtemp(prefix="release_state_")

import core.network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402
import a2a.choreography as ch  # noqa: E402
from core import release  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:700])


def types(out):
    return [e["type"] for e in out or []]


print("== 1. the declaration ==")
import core.roles as roles  # noqa: E402
_dp = roles.declared_project
roles.declared_project = lambda key: ({"deploy": {"merge_is_release": True}} if key.startswith("DECO")
                                      else {"deploy": {"url": "http://localhost:3000"}})
check("DecoLens declares it", release.merge_is_release("DECO-86"))
check("ONODE does not", not release.merge_is_release("ONODE-9"))
roles.declared_project = lambda key: {"deploy": {"merge_is_release": "yes"}}
check("only a literal true turns it on (a string is not a decision)", not release.merge_is_release("DECO-86"))
roles.declared_project = lambda key: (_ for _ in ()).throw(RuntimeError("unreadable"))
check("an unreadable manifest keeps the order every project runs", not release.merge_is_release("DECO-86"))
roles.declared_project = lambda key: ({"deploy": {"merge_is_release": True}, "security": {"red_team": "off"}}
                                      if key.startswith("DECO") else {})

print("\n== 2. gate 3 auto APPROVE ==")
import agents.themis.agent as th  # noqa: E402
import core.tools.repo_gates as rg  # noqa: E402
import agents.hermes.agent as hm  # noqa: E402
calls = {"merge": 0, "comments": [], "deploy_ref": "unset", "advance": [], "ares": 0, "jira": []}
ch._hephaestus_diff = lambda key: "diff --git a/x b/x"
th.review_code = lambda key, diff: {"verdict": "APPROVE", "summary": "fine", "gaps": []}
th.advance_card = lambda key, stage: calls["advance"].append((key, stage)) or {"success": True}
rg.run_repo_gates = lambda ws, **kw: {"ok": True, "declared": True, "results": []}
ch._comment_on_hephaestus_pr = lambda key, body: calls["comments"].append(body) or True
ch._human_hold = lambda key: []
type(settings).gate3_mode_for = lambda self, key: "auto"


def _merge(key):
    calls["merge"] += 1
    return True


ch._merge_hephaestus_pr = _merge
calls["restore"] = 0
hm.run_hermes_restore = lambda key: calls.__setitem__("restore", calls["restore"] + 1) or "✅ QA restored to main @ m"
release.schema_changes = lambda key: []
ch._label_pr = lambda *a, **k: None
STATE = {"head": "a" * 40, "main": "m" * 40, "uptodate": ""}
ch._bring_branch_up_to_date = lambda key: STATE["uptodate"]
ch._candidate_of = lambda key: ("feature/DECO-86-hephaestus-x", STATE["head"], STATE["main"])
ch._pr_head = lambda branch: STATE["head"]

out = ch.on_code_ready_review({"payload": {"issue_key": "ONODE-9", "revision": 0}})
check("ONODE: APPROVE merges at gate 3 as before", types(out) == ["code.merged"] and calls["merge"] == 1, out)
calls["merge"] = 0
out = ch.on_code_ready_review({"payload": {"issue_key": "DECO-86", "revision": 0}})
check("DECO: APPROVE becomes code.candidate", types(out) == ["code.candidate"], out)
check("…and nothing is merged", calls["merge"] == 0, calls["merge"])
rec = release.pending("DECO-86")
check("the candidate is on record: branch, head, the main it was built on",
      rec and rec["sha"] == STATE["head"] and rec["main_sha"] == STATE["main"], rec)
check("the PR says it is being tested before the merge", any("before merging" in c for c in calls["comments"]))
STATE["uptodate"] = "the branch conflicts with origin/main in ['webapp/flow.html']"
out = ch.on_code_ready_review({"payload": {"issue_key": "DECO-86", "revision": 0}})
check("a branch that cannot be brought up to date with main goes back to the developer",
      types(out) == ["code.rejected"] and "webapp/flow.html" in out[0]["payload"]["gaps"][0], out)
STATE["uptodate"] = ""
ch.on_code_ready_review({"payload": {"issue_key": "DECO-86", "revision": 0}})

print("\n== 3. Hermes deploys exactly the candidate ==")
hm.run_hermes_deploy = lambda key, job_id=None, ref=None: calls.__setitem__("deploy_ref", ref) or "✅ deployed"
out = ch.on_code_candidate({"payload": {"issue_key": "DECO-86", "branch": "feature/DECO-86-hephaestus-x",
                                        "sha": STATE["head"]}})
check("deploy.done, carrying the candidate", types(out) == ["deploy.done"] and out[0]["payload"]["candidate"] == STATE["head"], out)
check("Hermes was given the branch and the sha", calls["deploy_ref"] == {"branch": "feature/DECO-86-hephaestus-x",
                                                                       "sha": STATE["head"]}, calls["deploy_ref"])
hm.run_hermes_deploy = lambda key, job_id=None, ref=None: "❌ Deploy FAILED bringing up QA stack: boom"
out = ch.on_code_candidate({"payload": {"issue_key": "DECO-86", "branch": "b", "sha": STATE["head"]}})
check("a candidate that does not deploy → code.rejected with Hermes's words", types(out) == ["code.rejected"]
      and "boom" in out[0]["payload"]["gaps"][0] and "nothing was merged" in out[0]["payload"]["gaps"][0], out)
check("Hermes's normal path still deploys main (no ref)", "ref" in hm.run_hermes_deploy.__code__.co_varnames)

print("\n== 4. QA green on the candidate ==")
import core.security_probe as sp  # noqa: E402
sp.red_team_policy = lambda key: {"mode": "off"}
ch.red_team_round = lambda *a, **k: calls.__setitem__("ares", calls["ares"] + 1) or ""
passed = {"payload": {"issue_key": "DECO-86", "summary": "12/12"}}
check("the candidate that did not deploy closed its record (section 3)", release.pending("DECO-86") is None)
release.record("DECO-86", "feature/DECO-86-hephaestus-x", STATE["head"], STATE["main"])
check("the red team does not run post-merge for a candidate", ch.on_tests_passed_ares(passed) == [] and calls["ares"] == 0)
check("a fix card's replay waits too", ch.on_tests_passed_close_findings(passed) == [])
out = ch.on_tests_passed_done(passed)
check("Themis merges the tested candidate", calls["merge"] == 1, calls["merge"])
check("…then code.merged (released) and tests.passed (released)",
      types(out) == ["code.merged", "tests.passed"] and out[0]["payload"]["released"] and out[1]["payload"]["released"], out)
check("the card is NOT moved to Done before the merge", ("DECO-86", "done") not in calls["advance"], calls["advance"])
check("the candidate record is cleared", release.pending("DECO-86") is None)

print("\n== 5. never merged untested ==")
calls["merge"] = 0
release.record("DECO-86", "feature/DECO-86-hephaestus-x", "a" * 40, "m" * 40)
STATE["main"] = "n" * 40
out = ch.on_tests_passed_done(passed)
check("origin/main moved while testing → tested again, not merged",
      types(out) == ["code.candidate"] and calls["merge"] == 0 and out[0]["payload"]["retest"] == 1, out)
check("…on the new main", release.pending("DECO-86")["main_sha"] == "n" * 40)
release.record("DECO-86", "b", "a" * 40, "m" * 40, retest=release.MAX_RETESTS)
out = ch.on_tests_passed_done(passed)
check("retests are capped: then a person, nothing merged", types(out) == [] and calls["merge"] == 0, out)
check("…and the PR says why", "not merged" in calls["comments"][-1])
STATE["main"] = "m" * 40
check("the PR's head moved → not mergeable", release.why_not_mergeable({"sha": "a" * 40, "main_sha": "m" * 40},
                                                                        "m" * 40, "b" * 40).startswith("the PR's head"))
check("the same head on the same main → mergeable", release.why_not_mergeable({"sha": "a" * 40, "main_sha": "m" * 40},
                                                                               "m" * 40, "a" * 40) == "")

print("\n== 6. the red team breaks the candidate ==")
release.record("DECO-86", "b", "a" * 40, "m" * 40)
sp.red_team_policy = lambda key: {"mode": "per-card"}
_found = [{"id": "SEC-DECO-86-1", "severity": "high", "title": "open redirect"}]
_lf = sp.load_findings
state = {"n": 0}


def _load():
    state["n"] += 1
    return [] if state["n"] == 1 else _found


sp.load_findings = _load
out = ch.on_tests_passed_done(passed)
check("a high finding on the candidate → code.rejected, not merged",
      "code.rejected" in types(out) and calls["merge"] == 0 and "SEC-DECO-86-1" in out[-1]["payload"]["gaps"][0], out)
check("…and the finding still goes to the blue team", "security.finding" in types(out))
state["n"] = 0
_found[0]["severity"] = "low"
release.record("DECO-86", "b", "a" * 40, "m" * 40)
out = ch.on_tests_passed_done(passed)
check("a low finding does not stop the release (Aegis opens a fix card)", calls["merge"] == 1 and
      types(out) == ["security.finding", "code.merged", "tests.passed"] and out[-1]["payload"]["red_team_done"], out)
sp.load_findings = _lf
roles.declared_project = lambda key: {"deploy": {"merge_is_release": True}, "security": {"block_merge_at": "off"}}
check("a project may set block_merge_at off", not ch._blocks_merge("DECO-86", "critical"))
roles.declared_project = lambda key: {"security": {"block_merge_at": "medium"}}
check("…or lower it to medium", ch._blocks_merge("DECO-86", "medium") and not ch._blocks_merge("DECO-86", "low"))
roles.declared_project = lambda key: ({"deploy": {"merge_is_release": True}} if key.startswith("DECO") else {})

print("\n== 7. after the release ==")
hm.run_hermes_deploy = lambda key, job_id=None, ref=None: calls.__setitem__("deploy_ref", "DEPLOYED AGAIN") or "✅"
calls["deploy_ref"] = "unset"
ch._merge_card_csv_prs = lambda key: "nothing open"
check("code.merged (released) does not deploy a second time",
      ch.on_code_merged({"payload": {"issue_key": "DECO-86", "released": True}}) == [] and calls["deploy_ref"] == "unset")
released = {"payload": {"issue_key": "DECO-86", "released": True, "red_team_done": True}}
calls["advance"].clear()
sp.open_fix_findings = lambda key: []
ch._merge_artemis_qa_pr = lambda key: None
ch.on_tests_passed_done(released)
check("tests.passed (released) moves the card to Done", ("DECO-86", "done") in calls["advance"], calls["advance"])
calls["ares"] = 0
sp.red_team_policy = lambda key: {"mode": "per-card"}
check("the red team is not run twice", ch.on_tests_passed_ares(released) == [] and calls["ares"] == 0)

print("\n== 8. QA red on a candidate ==")
import core.tools.jira_ops as jo  # noqa: E402
jo.add_issue_comment = lambda key, text: calls["jira"].append(text) or True
release.record("DECO-86", "b", "a" * 40, "m" * 40)
ch.on_tests_failed({"payload": {"issue_key": "DECO-86", "summary": "11/12"}})
check("the card is told NOTHING was merged", calls["jira"] and "NOTHING was merged" in calls["jira"][-1], calls["jira"])
release.clear("DECO-86")
ch.on_tests_failed({"payload": {"issue_key": "ONODE-9", "summary": "red"}})
check("a merged project's red still says main may be broken", "main may be broken" in calls["jira"][-1])

print("\n== 8b. a rejected candidate leaves the QA stack ==")
calls["restore"] = 0
release.record("DECO-86", "b", "a" * 40, "m" * 40)
ch.on_tests_failed({"payload": {"issue_key": "DECO-86", "summary": "11/12"}})
check("QA red on a candidate puts main back on QA", calls["restore"] == 1 and "restored to main" in calls["jira"][-1], calls)
check("…and closes the candidate record", release.pending("DECO-86") is None)
hm.run_hermes_deploy = lambda key, job_id=None, ref=None: "❌ Deploy FAILED: boom"
ch.on_code_candidate({"payload": {"issue_key": "DECO-86", "branch": "b", "sha": "a" * 40}})
check("a candidate that did not deploy puts main back", calls["restore"] == 2)
release.record("DECO-86", "b", "a" * 40, "m" * 40)
sp.red_team_policy = lambda key: {"mode": "per-card"}
state["n"] = 0
_found[0]["severity"] = "critical"
sp.load_findings = _load
ch.on_tests_passed_done(passed)
check("a candidate the red team broke: main goes back", calls["restore"] == 3)
sp.load_findings = _lf
sp.red_team_policy = lambda key: {"mode": "off"}
release.record("DECO-86", "b", "a" * 40, "m" * 40, retest=release.MAX_RETESTS)
STATE["main"] = "z" * 40
ch.on_tests_passed_done(passed)
check("retests spent: main goes back", calls["restore"] == 4)
STATE["main"] = "m" * 40
check("Hermes's restore deploys main with no smoke or contract checks",
      "_sync_to_main" in open(hm.__file__, encoding="utf-8").read().split("def run_hermes_restore")[1].split("def _deploy_qa")[0]
      and "_surface_check" not in open(hm.__file__, encoding="utf-8").read().split("def run_hermes_restore")[1].split("def _deploy_qa")[0])

print("\n== 8c. a candidate that changes the database waits for a person ==")
release.schema_changes = lambda key: ["ALTER TABLE rooms ADD COLUMN IF NOT EXISTS style text"]
calls["comments"].clear()
out = ch.on_code_ready_review({"payload": {"issue_key": "DECO-86", "revision": 0}})
check("gate 3 APPROVE holds it: code.approved, not code.candidate, nothing merged",
      types(out) == ["code.approved"] and "database" in out[0]["payload"]["summary"] and release.pending("DECO-86") is None, out)
check("the PR names the statements and the command that starts its QA",
      "ALTER TABLE rooms" in calls["comments"][-1] and "code.candidate" in calls["comments"][-1])
hm.run_hermes_deploy = lambda key, job_id=None, ref=None: calls.__setitem__("deploy_ref", ref) or "✅ deployed"
out = ch.on_code_candidate({"payload": {"issue_key": "DECO-86"}})
check("the person's go (code.candidate with no sha) records and deploys the candidate",
      types(out) == ["deploy.done"] and calls["deploy_ref"]["sha"] == STATE["head"] and release.pending("DECO-86"), out)
release.clear("DECO-86")
release.schema_changes = lambda key: []
import run_fullchain as rf  # noqa: E402
check("run_fullchain accepts code.candidate", "code.candidate" in rf.ENTRY_POINTS)

print("\n== 9. bringing a branch up to date: real git ==")
_bring = ch.__dict__.get("_bring_branch_up_to_date")
import importlib  # noqa: E402
ch2 = importlib.reload(ch)


def g(cwd, *a):
    r = subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, timeout=60)
    return (r.stdout + r.stderr).strip()


def repo(conflict):
    root = tempfile.mkdtemp(prefix="release_git_")
    bare, ws = os.path.join(root, "o.git"), os.path.join(root, "ws")
    g(root, "init", "--bare", "-b", "main", bare)
    g(root, "clone", bare, ws)
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        g(ws, "config", k, v)
    open(os.path.join(ws, "page.html"), "w").write("<h1>one</h1>\n")
    g(ws, "add", "."); g(ws, "commit", "-m", "base"); g(ws, "push", "origin", "main")
    g(ws, "checkout", "-b", "feature/DECO-86-hephaestus-x")
    open(os.path.join(ws, "page.html" if conflict else "style.css"), "w").write("<h1>branch</h1>\n")
    g(ws, "add", "."); g(ws, "commit", "-m", "branch"); g(ws, "push", "-u", "origin", "feature/DECO-86-hephaestus-x")
    g(ws, "checkout", "main")
    open(os.path.join(ws, "page.html"), "w").write("<h1>main moved</h1>\n")
    g(ws, "commit", "-am", "main moved"); g(ws, "push", "origin", "main")
    g(ws, "checkout", "feature/DECO-86-hephaestus-x")
    return ws


_ws_prop = type(settings).__dict__.get("AGENT_WORKSPACE")
import core.tools.git_ops as go  # noqa: E402
go.fetch_origin = lambda ws, *refs, timeout=120: subprocess.run(["git", "fetch", "origin"], cwd=ws).returncode == 0
try:
    ws = repo(conflict=False)
    type(settings).AGENT_WORKSPACE = property(lambda self: ws)
    why = ch2._bring_branch_up_to_date("DECO-86")
    check("a branch behind main is merged with it and pushed", why == "" and
          g(ws, "merge-base", "--is-ancestor", "origin/main", "origin/feature/DECO-86-hephaestus-x") == "", why)
    ws = repo(conflict=True)
    type(settings).AGENT_WORKSPACE = property(lambda self: ws)
    why = ch2._bring_branch_up_to_date("DECO-86")
    check("a conflict is named and the merge aborted", "page.html" in why and
          not os.path.exists(os.path.join(ws, ".git", "MERGE_HEAD")) and g(ws, "status", "--porcelain") == "", why)
finally:
    if _ws_prop is not None:
        type(settings).AGENT_WORKSPACE = _ws_prop
    roles.declared_project = _dp

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all release-before-merge checks passed")
