# -*- coding: utf-8 -*-
"""Visual regression: real screenshots against baselines a person approved (5 Nov 2026).

  1. compare_png: identical → passed; a small change under the threshold → passed; a real change →
     failed with a diff image; a size mismatch → failed (whole picture)
  2. run_visual_gates on a repo that declares "visual": no baseline → needs-approval (not ok);
     stale shots from an earlier run are ignored; after approval → passed; a changed screen → failed
  3. run_repo_gates carries the visual result and its ok reflects it; a broken declaration is loud
  4. approve: new only by default; an existing baseline is refused unless overwrite (the human CLI)
  5. git_commit (Artemis): a NEW baseline commits; a MODIFIED one is refused and restored, the
     rest stays staged
  6. flow fidelity: a flow without its takeScreenshot is named when the repo declares a visual gate
  7. propose_baselines: proposes the card's new pictures, never replaces

No LLM, no network. Run: python evals/test_visual_regression.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
os.environ["RECORD_HISTORY"] = "0"

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Artemis"
FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:500])


from PIL import Image, ImageDraw  # noqa: E402
from core import visual  # noqa: E402


def png(path, w=200, h=120, color=(255, 255, 255), box=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    im = Image.new("RGB", (w, h), color)
    if box:
        ImageDraw.Draw(im).rectangle(box, fill=(0, 0, 0))
    im.save(path)
    return path


tmp = tempfile.mkdtemp(prefix="visual_eval_")
A = png(os.path.join(tmp, "a.png"), box=(10, 10, 60, 40))
B_same = png(os.path.join(tmp, "b.png"), box=(10, 10, 60, 40))
B_tiny = png(os.path.join(tmp, "c.png"), box=(10, 10, 61, 40))          # one column more
B_big = png(os.path.join(tmp, "d.png"), box=(10, 10, 150, 100))
B_size = png(os.path.join(tmp, "e.png"), w=100, h=60)

print("== 1. compare_png ==")
check("identical → passed, 0%", visual.compare_png(A, B_same, 0.01)["status"] == "passed")
r = visual.compare_png(A, B_tiny, 0.01)
check("a change under the threshold → passed (anti-aliasing is not a regression)", r["status"] == "passed" and 0 < r["ratio"] < 0.01, r)
diff = os.path.join(tmp, "a.diff.png")
r = visual.compare_png(A, B_big, 0.01, diff)
check("a real change → failed, with a diff image", r["status"] == "failed" and r["ratio"] > 0.1 and os.path.isfile(diff), r)
r = visual.compare_png(A, B_size, 0.5)
check("a size mismatch is the whole picture", r["status"] == "failed" and r["ratio"] == 1.0 and "size" in r["note"], r)

print("\n== 2/3. a repo that declares a visual gate ==")


def git(cwd, *a):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t"))


ws = os.path.join(tmp, "qa")
bare = os.path.join(tmp, "qa.git")
git(tmp, "init", "-q", "--bare", "--initial-branch=main", bare)
git(tmp, "clone", "-q", bare, ws)
os.makedirs(os.path.join(ws, ".olympus"))
# the fake suite "writes" this run's pictures by touching them — a real suite writes them during the gate
TOUCH = ("python -c \"import pathlib,os; [os.utime(p) for p in pathlib.Path('results/maestro/shots').glob('X-1-TC-00[123].png')]\"")
gates = {"gates": [{"name": "mobile-e2e", "run": TOUCH}],
         "visual": [{"name": "mobile-visual", "shots": "results/maestro/shots", "baselines": "baselines/mobile", "threshold": 0.01}]}
open(os.path.join(ws, ".olympus", "gates.json"), "w").write(json.dumps(gates))
open(os.path.join(ws, ".gitignore"), "w").write("results/\n")
git(ws, "add", ".")
git(ws, "commit", "-q", "-m", "init")
git(ws, "push", "-q", "origin", "main")
git(ws, "checkout", "-q", "-b", "feature/X-1-Artemis-rf_1")
shots = os.path.join(ws, "results", "maestro", "shots")
stale = png(os.path.join(shots, "X-1-TC-009.png"))
os.utime(stale, (time.time() - 3600, time.time() - 3600))
time.sleep(0.05)
started = time.time()
png(os.path.join(shots, "X-1-TC-001.png"), box=(10, 10, 60, 40))
png(os.path.join(shots, "X-1-TC-002.png"), box=(20, 20, 80, 80))
res = visual.run_visual_gates(ws, since=started)
check("no baseline → needs-approval, naming the new pictures; the stale shot is ignored",
      res and res[0]["status"] == "needs-approval" and set(res[0]["cases"]) == {"X-1-TC-001", "X-1-TC-002"}
      and "2 need approval" in res[0]["output"], res)
from core.tools.repo_gates import run_repo_gates, format_gate_report  # noqa: E402
rg = run_repo_gates(ws)
vis = [r for r in rg["results"] if r["name"] == "mobile-visual"]
check("run_repo_gates carries the visual gate and is NOT ok while pictures wait for a person",
      vis and vis[0]["status"] == "needs-approval" and rg["ok"] is False, (vis, rg["ok"]))
check("the report says so", "mobile-visual" in format_gate_report(rg) and "FAILED" in format_gate_report(rg), format_gate_report(rg))

print("\n== 2b. Maestro's own layout: --test-output-dir <shots> → <ts>/<flow>/takeScreenshot/<name>.png ==")
flow_dir = os.path.join(shots, "2026-11-05_160359", "X-1 TC-004 car 13 months shows the API detail error")
png(os.path.join(flow_dir, "takeScreenshot", "X-1-TC-004.png"), box=(5, 5, 50, 50))
png(os.path.join(flow_dir, "screenshot-❌-1762330000-(X-1 TC-004).png"))      # Maestro's failure capture
old_run = png(os.path.join(shots, "2026-11-05_150000", "X-1 TC-001 old", "takeScreenshot", "X-1-TC-001.png"), box=(0, 0, 199, 119))
os.utime(old_run, (time.time() - 7200, time.time() - 7200))
found = visual.shots_of(ws, {"shots": "results/maestro/shots"}, since=started)
check("a picture under takeScreenshot/ is a case; the failure capture is not; the top-level ones still are",
      set(found) == {"X-1-TC-001", "X-1-TC-002", "X-1-TC-004"} and found["X-1-TC-004"].endswith("X-1-TC-004.png"), sorted(found))
check("the same name in an older run folder loses to this run's picture",
      os.path.normpath(found["X-1-TC-001"]) == os.path.normpath(os.path.join(shots, "X-1-TC-001.png")), found["X-1-TC-001"])
check("and the stale run is not resurrected without since",
      os.path.normpath(visual.shots_of(ws, {"shots": "results/maestro/shots"})["X-1-TC-001"]) == os.path.normpath(os.path.join(shots, "X-1-TC-001.png")))
os.remove(os.path.join(flow_dir, "takeScreenshot", "X-1-TC-004.png"))

print("\n== 4. approve ==")
a = visual.approve(ws, since=started)
check("new pictures become baselines", sorted(a["added"]) == ["baselines/mobile/X-1-TC-001.png", "baselines/mobile/X-1-TC-002.png"]
      and os.path.isfile(os.path.join(ws, "baselines", "mobile", "X-1-TC-001.png")), a)
started = time.time()
time.sleep(0.05)
png(os.path.join(shots, "X-1-TC-001.png"), box=(10, 10, 60, 40))
png(os.path.join(shots, "X-1-TC-002.png"), box=(20, 20, 80, 80))
rg = run_repo_gates(ws)
vis = [r for r in rg["results"] if r["name"] == "mobile-visual"][0]
check("the same screens again → passed, gates ok", vis["status"] == "passed" and rg["ok"], (vis["output"], rg["ok"]))
png(os.path.join(shots, "X-1-TC-002.png"), box=(20, 20, 180, 110))
rg = run_repo_gates(ws)
vis = [r for r in rg["results"] if r["name"] == "mobile-visual"][0]
check("a changed screen → failed with the diff named", vis["status"] == "failed" and "X-1-TC-002" in vis["output"]
      and "diff:" in vis["output"] and os.path.isfile(os.path.join(shots, "X-1-TC-002.diff.png")), vis["output"])
a = visual.approve(ws, since=started)
check("approve without overwrite refuses the existing baseline", a["added"] == [] and "baselines/mobile/X-1-TC-002.png" in a["refused"], a)
a = visual.approve(ws, names={"X-1-TC-002"}, overwrite=True, since=started)
check("the human CLI's overwrite accepts the new picture", a["replaced"] == ["baselines/mobile/X-1-TC-002.png"], a)
rg = run_repo_gates(ws)
check("...and the gate is green again", [r for r in rg["results"] if r["name"] == "mobile-visual"][0]["status"] == "passed")

print("\n== 5. git_commit: a new baseline commits, a modified one is refused ==")
import core.tools.git_ops as go  # noqa: E402
settings.__class__.AGENT_WORKSPACE = property(lambda self: ws)
out = go.git_commit("test(X-1): flows + proposed baselines")
check("new baselines commit", out.startswith("✅"), out)
png(os.path.join(ws, "baselines", "mobile", "X-1-TC-001.png"), box=(0, 0, 199, 119))
open(os.path.join(ws, "tests_note.txt"), "w").write("other work")
out = go.git_commit("test(X-1): repaint")
st = subprocess.run(["git", "status", "--porcelain"], cwd=ws, capture_output=True, text=True).stdout
check("a modified baseline is refused by name and restored; the other change stays staged",
      out.startswith("❌") and "X-1-TC-001.png" in out and "visual_baseline_immutable" in out
      and "baselines/mobile/X-1-TC-001.png" not in st and "tests_note.txt" in st, (out, st))

print("\n== 6. flow fidelity demands the snapshot ==")
import agents.artemis.agent as art  # noqa: E402
os.makedirs(os.path.join(ws, "test_designs"))
open(os.path.join(ws, "test_designs", "X-1.csv"), "w", encoding="utf-8").write(
    "CaseID,TestType,Description,PreRequisites,Steps,ExpectedResult,Post-Assertions,Teardown\n"
    "TC-001,Positive,d,None,Launch; tap 'go',\"Screen shows ['Hi']\",None,None\n")
fd = os.path.join(ws, "tests", "mobile", "X-1")
os.makedirs(fd)
open(os.path.join(fd, "TC-001.yaml"), "w").write("- launchApp:\n    clearState: true\n- assertVisible: \"Hi\"\n")
p = art._check_flow_fidelity(fd, ws)
check("a flow with no takeScreenshot is named with the exact (bare-name) step", any("`takeScreenshot: X-1-TC-001`" in x for x in p), p)
open(os.path.join(fd, "TC-001.yaml"), "a").write("- takeScreenshot: X-1-TC-001\n")
check("with the snapshot the flow is sound", art._check_flow_fidelity(fd, ws) == [], art._check_flow_fidelity(fd, ws))

print("\n== 7. propose_baselines ==")
art._LAST_GATES_STARTED = time.time()
time.sleep(0.05)
png(os.path.join(shots, "X-1-TC-003.png"))
png(os.path.join(shots, "X-1-TC-002.png"), box=(20, 20, 80, 80))
out = art.propose_baselines("x-1")
check("proposes the card's NEW picture only, says an existing one was not replaced",
      "proposed 1 new" in out and "X-1-TC-003" in out and "NOT replaced" in out, out)
check("no shots for another card", art.propose_baselines("X-9").startswith("⚠️"))
print("\n== 7b. a baseline git ignores is not proposed (ONODE-14 #235 carried no picture) ==")
open(os.path.join(ws, ".gitignore"), "w").write("results/\n*.png\n")
png(os.path.join(shots, "X-1-TC-005.png"))
out = art.propose_baselines("X-1")
check("refused, naming the ignore rule and the un-ignore line, and the copy is withdrawn",
      out.startswith("❌") and "*.png" in out and "!baselines/mobile/**" in out
      and not os.path.exists(os.path.join(ws, "baselines", "mobile", "X-1-TC-005.png")), out)
open(os.path.join(ws, ".gitignore"), "a").write("!baselines/**\n")
out = art.propose_baselines("X-1")
st = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all", "baselines"], cwd=ws, capture_output=True, text=True).stdout
check("un-ignored → proposed and visible to git", "proposed 1 new" in out and "X-1-TC-005" in out and "baselines/mobile/X-1-TC-005.png" in st, (out, st))
from core.roles import load_role  # noqa: E402
check("the role grants it and declares the guard", "propose_baselines" in load_role("Artemis").tools
      and "tool.visual_baseline_immutable" in load_role("Artemis").guardrails)

print("\n== 8. the picture is checked against its row before it is proposed (6 Nov 2026) ==")
import json as _json  # noqa: E402
import core.vlm_client as _vlm  # noqa: E402
import core.visual_review as _vr  # noqa: E402
open(os.path.join(ws, "test_designs", "X-1.csv"), "a", encoding="utf-8").write(
    "TC-006,Negative,d,None,Launch; tap 'go',\"Screen shows ['Err']; Screen hides ['Buy']\",None,None\n")
ANSWERS = {}
_vlm.describe_image = lambda data, prompt="": ANSWERS.get("reply", "")
art._LAST_GATES_STARTED = time.time()
time.sleep(0.05)
png(os.path.join(shots, "X-1-TC-006.png"), box=(30, 30, 70, 70))
ANSWERS["reply"] = _json.dumps({"visible": ["Err", "Buy"], "not_visible": []})
out = art.propose_baselines("X-1")
check("a picture showing a hidden text is NOT proposed, named with the text, and withdrawn",
      "NOT proposed" in out and "contradict their row" in out and "HIDES" in out and "Buy" in out
      and not os.path.exists(os.path.join(ws, "baselines", "mobile", "X-1-TC-006.png")), out)
png(os.path.join(shots, "X-1-TC-006.png"), box=(30, 30, 70, 70))
ANSWERS["reply"] = _json.dumps({"visible": ["Err"], "not_visible": ["Buy"]})
out = art.propose_baselines("X-1")
check("the same picture with the hidden text absent is proposed, with its ✅ line",
      "proposed 1 new" in out and "X-1-TC-006" in out and "✅ TC-006" in out
      and os.path.exists(os.path.join(ws, "baselines", "mobile", "X-1-TC-006.png")), out)
os.remove(os.path.join(ws, "baselines", "mobile", "X-1-TC-006.png"))
png(os.path.join(shots, "X-1-TC-006.png"), box=(30, 30, 70, 70))
ANSWERS["reply"] = "I cannot tell"
out = art.propose_baselines("X-1")
check("a VLM that gives no readable answer = unreviewed: proposed, flagged ⚠️, never a pass",
      "proposed 1 new" in out and "⚠️ TC-006: unreviewed" in out, out)
v = _vr.review_shot(os.path.join(ws, "baselines", "mobile", "X-1-TC-006.png"), ["Err"], ["Buy"])
check("review_shot: unreviewed is ok=None", v["ok"] is None and v["error"])
ANSWERS["reply"] = _json.dumps({"visible": [], "not_visible": ["Err", "Buy"]})
v = _vr.review_shot(os.path.join(ws, "baselines", "mobile", "X-1-TC-006.png"), ["Err"], ["Buy"])
check("review_shot: a shown text not seen = missing, ok False", v["ok"] is False and v["missing"] == ["Err"] and v["forbidden"] == [])
_png = os.path.join(ws, "baselines", "mobile", "X-1-TC-006.png")
_seen = ['{"visible": ["Err"], "not_visible": ["Buy"]}', '{"visible": ["Err", "Buy"], "not_visible": []}',
         '{"visible": ["Err"], "not_visible": ["Buy"]}']
_orig_di = _vlm.describe_image
_vlm.describe_image = lambda data, prompt="": _seen.pop(0)
try:
    _vv = _vr.review_shot(_png, ["Err"], ["Buy"])
    check("review_shot: a 2–1 majority wins (the stray read that saw 'Buy' is outvoted)",
          _vv["ok"] is True and _vv["reads"] == 3 and not _seen, _vv)
    _seen[:] = ['{"visible": ["Err"], "not_visible": ["Buy"]}', '{"visible": [], "not_visible": ["Err", "Buy"]}', "no json"]
    _vv = _vr.review_shot(_png, ["Err"], ["Buy"])
    check("review_shot: readings that never agree are unreviewed (ok=None), never a pass",
          _vv["ok"] is None and "disagreed" in (_vv["error"] or ""), _vv)
finally:
    _vlm.describe_image = _orig_di
check("review_shot: no expectations = unreviewed", _vr.review_shot("nowhere.png", [], [])["ok"] is None)
check("report lines", any("⛔" in ln for ln in _vr.report([dict(v, case="TC-006")])))
check("the role declares the review guard", "tool.visual_review" in load_role("Artemis").guardrails)

print("\n== 9. projects sharing a QA repo share its shots folder: each gate takes only its own names ==")
_mws = tempfile.mkdtemp(prefix="vis_match_")
os.makedirs(os.path.join(_mws, ".olympus"))
os.makedirs(os.path.join(_mws, "results", "playwright", "shots"))
for _n in ("ONODE-5-TC-001", "DECO-86-TC-001", "deco-86-TC-002"):
    png(os.path.join(_mws, "results", "playwright", "shots", _n + ".png"))
with open(os.path.join(_mws, ".olympus", "gates.json"), "w", encoding="utf-8") as _f:
    json.dump({"gates": [], "visual": [
        {"name": "onode", "shots": "results/playwright/shots", "baselines": "baselines/onode", "match": "ONODE-*"},
        {"name": "deco", "shots": "results/playwright/shots", "baselines": "baselines/deco", "match": "DECO-*"},
        {"name": "all", "shots": "results/playwright/shots", "baselines": "baselines/all"}]}, _f)
_g = {g["name"]: g for g in visual.load_visual(_mws)}
check("match: ONODE's gate sees only ONODE's picture",
      sorted(visual.shots_of(_mws, _g["onode"])) == ["ONODE-5-TC-001"], visual.shots_of(_mws, _g["onode"]))
check("match: DECO's gate sees DECO's pictures, case of the key ignored",
      sorted(visual.shots_of(_mws, _g["deco"])) == ["DECO-86-TC-001", "deco-86-TC-002"])
check("match: a gate with no match keeps every name (unchanged default)", len(visual.shots_of(_mws, _g["all"])) == 3)
_res = {r["name"]: r for r in visual.run_visual_gates(_mws)}
check("match: DECO's pictures are not 'needs approval' under ONODE's baselines",
      set(_res["onode"]["cases"]) == {"ONODE-5-TC-001"}, _res["onode"]["cases"])
with open(os.path.join(_mws, ".olympus", "gates.json"), "w", encoding="utf-8") as _f:
    json.dump({"visual": [{"shots": "s", "baselines": "b", "match": ""}]}, _f)
try:
    visual.load_visual(_mws)
    check("match: an empty pattern is refused, loudly", False)
except ValueError as _e:
    check("match: an empty pattern is refused, loudly", "match" in str(_e))
shutil.rmtree(_mws, ignore_errors=True)

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("all passed")
