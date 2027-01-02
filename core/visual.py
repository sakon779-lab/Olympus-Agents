# -*- coding: utf-8 -*-
"""Visual regression — real screenshots against baselines a person approved (5 Nov 2026).

A text assertion ("Screen shows ['4500 THB']") stays green while the screen is broken: a button
under the keyboard, a price drawn over an error, white text on white. So every UI flow ends with a
screenshot, and the QA repo declares in `.olympus/gates.json`:

    "visual": [{"name": "node_demo_mobile-visual",
                "shots": "results/maestro/shots",          # what this run captured (gitignored)
                "baselines": "baselines/node_demo_mobile",  # what a person approved (committed)
                "threshold": 0.01}]                         # share of pixels allowed to differ

`run_visual_gates` (called by core/tools/repo_gates after the command gates) compares every
`<name>.png` written by THIS run under `<shots>` with `<baselines>/<name>.png`. Where under: at
the top (Playwright's `page.screenshot({path: '<shots>/<name>.png'})`) or in Maestro's own layout —
`maestro test --test-output-dir <shots>` writes `takeScreenshot: <name>` as
`<shots>/<timestamp>/<flow name>/takeScreenshot/<name>.png` (measured on 2.12.1, 5 Nov 2026: a
relative path is NOT resolved against the cwd, so without the flag the picture lands in
~/.maestro/tests/ and a run that "took" 11 screenshots left the shots folder empty). Only PNGs at
the top or under a `takeScreenshot/` folder count — Maestro's failure captures
(`<flow>/screenshot-❌-….png`) are not cases:
    passed          the pictures agree within the threshold
    failed          they differ — a diff image is written next to the shot (…diff.png)
    needs-approval  no baseline yet — the gate is not ok until a person approves the picture
Approval is a human act: `python -m tools.visual_approve <qa_repo> …` copies the actual into
baselines/, and the commit of that file (in a PR a person reviews) IS the approval. Artemis may
PROPOSE new baselines (copy a shot that has none) so the first PR carries them for review, but
`git_commit` refuses a MODIFIED baseline from him (`tool.visual_baseline_immutable`): a test that
redraws its own reference proves nothing.
"""
import fnmatch
import json
import os
import shutil
import time

GATES_FILE = os.path.join(".olympus", "gates.json")
DEFAULT_THRESHOLD = 0.01
PIXEL_TOLERANCE = 16          # per-channel difference below this is "the same" (anti-aliasing)


def load_visual(workspace: str) -> list:
    """The repo's declared visual gates, [] when none; ValueError on a broken declaration."""
    path = os.path.join(workspace, GATES_FILE)
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            visual = json.load(f).get("visual", [])
    except (OSError, ValueError, AttributeError) as e:
        raise ValueError(f"{GATES_FILE} is unreadable: {e}")
    if not isinstance(visual, list):
        raise ValueError(f"{GATES_FILE}: 'visual' must be a list")
    out = []
    for i, v in enumerate(visual):
        if not isinstance(v, dict) or not v.get("shots") or not v.get("baselines"):
            raise ValueError(f"{GATES_FILE}: visual[{i}] needs 'shots' and 'baselines' folders")
        th = v.get("threshold", DEFAULT_THRESHOLD)
        if not isinstance(th, (int, float)) or not 0 <= th <= 1:
            raise ValueError(f"{GATES_FILE}: visual[{i}].threshold must be a number in 0..1")
        match = v.get("match", "*")
        if not isinstance(match, str) or not match:
            raise ValueError(f"{GATES_FILE}: visual[{i}].match must be a name pattern such as \"ONODE-*\"")
        out.append({"name": str(v.get("name") or f"visual-{i + 1}"), "shots": str(v["shots"]),
                    "baselines": str(v["baselines"]), "threshold": float(th), "match": match})
    return out


def compare_png(actual_path: str, baseline_path: str, threshold: float, diff_path: str = None) -> dict:
    """{"ratio": share of differing pixels, "status": passed|failed, "note"}; a size mismatch is a
    whole-picture difference (ratio 1.0). Writes a diff image (differences in red) when asked."""
    from PIL import Image, ImageChops
    a = Image.open(actual_path).convert("RGB")
    b = Image.open(baseline_path).convert("RGB")
    if a.size != b.size:
        return {"ratio": 1.0, "status": "failed", "note": f"size {a.size[0]}x{a.size[1]} vs baseline {b.size[0]}x{b.size[1]}"}
    diff = ImageChops.difference(a, b).convert("L").point(lambda p: 255 if p > PIXEL_TOLERANCE else 0)
    hist = diff.histogram()
    changed = sum(hist[1:])
    total = a.size[0] * a.size[1]
    ratio = changed / total if total else 0.0
    status = "passed" if ratio <= threshold else "failed"
    if diff_path and status == "failed":
        try:
            os.makedirs(os.path.dirname(diff_path), exist_ok=True)
            red = Image.new("RGB", a.size, (255, 0, 0))
            faded = Image.blend(b, Image.new("RGB", a.size, (255, 255, 255)), 0.6)
            Image.composite(red, faded, diff).save(diff_path)
        except Exception:  # noqa: BLE001 — the verdict stands without the picture
            pass
    return {"ratio": ratio, "status": status, "note": f"{ratio:.2%} of pixels differ (threshold {threshold:.2%})"}


def shots_of(workspace: str, gate: dict, since: float = 0.0) -> dict:
    """{name: path} of the PNGs this run wrote under the gate's shots folder (mtime ≥ since):
    `<shots>/<name>.png`, or `<shots>/**/takeScreenshot/**/<name>.png` (Maestro, see module doc).
    The same name in several run folders → the newest picture. Only names the gate's `match`
    pattern admits (default every name): projects that share a QA repo share its shots folder, and
    a DECO picture is not an ONODE baseline waiting for approval (2 Jan 2027)."""
    d = os.path.join(workspace, gate["shots"])
    out, when = {}, {}
    if not os.path.isdir(d):
        return out
    for root, dirs, files in os.walk(d):
        rel = os.path.relpath(root, d).replace("\\", "/")
        parts = [] if rel == "." else rel.split("/")
        if parts and "takeScreenshot" not in parts:
            continue
        for fn in sorted(files):
            if not fn.lower().endswith(".png") or fn.lower().endswith(".diff.png"):
                continue
            p = os.path.normpath(os.path.join(root, fn))
            m = os.path.getmtime(p)
            name = fn[:-4]
            if not fnmatch.fnmatchcase(name.upper(), gate.get("match", "*").upper()):
                continue
            if m >= since and m >= when.get(name, -1.0):
                out[name], when[name] = p, m
    return dict(sorted(out.items()))


def run_visual_gates(workspace: str, since: float = 0.0) -> list:
    """One result per declared visual gate: {"name", "status", "output", "cases": {...}}.
    status = passed | failed | needs-approval | skipped (no shot this run)."""
    results = []
    for g in load_visual(workspace):
        shots = shots_of(workspace, g, since)
        if not shots:
            results.append({"name": g["name"], "status": "skipped", "cases": {},
                            "output": f"no screenshot written under {g['shots']} this run"})
            continue
        cases, lines = {}, []
        for name, actual in shots.items():
            base = os.path.join(workspace, g["baselines"], name + ".png")
            if not os.path.isfile(base):
                cases[name] = {"status": "needs-approval"}
                lines.append(f"  🆕 {name}: no baseline yet — a person approves this picture "
                             f"(or propose_baselines copies it into {g['baselines']}/ for the PR)")
                continue
            diff_path = actual[:-4] + ".diff.png"
            r = compare_png(actual, base, g["threshold"], diff_path)
            cases[name] = r
            if r["status"] == "failed":
                lines.append(f"  ❌ {name}: {r['note']} — diff: {os.path.relpath(diff_path, workspace)}")
            else:
                lines.append(f"  ✅ {name}: {r['note']}")
        statuses = {c["status"] for c in cases.values()}
        status = ("failed" if "failed" in statuses else
                  "needs-approval" if "needs-approval" in statuses else "passed")
        head = (f"visual {g['name']}: {sum(1 for c in cases.values() if c['status'] == 'passed')} agree, "
                f"{sum(1 for c in cases.values() if c['status'] == 'failed')} differ, "
                f"{sum(1 for c in cases.values() if c['status'] == 'needs-approval')} need approval "
                f"(threshold {g['threshold']:.2%})")
        results.append({"name": g["name"], "status": status, "cases": cases, "output": "\n".join([head] + lines)})
    return results


def approve(workspace: str, gate_name: str = None, names=None, overwrite: bool = False,
            since: float = 0.0) -> dict:
    """Copy shots into baselines. New ones always; an EXISTING baseline only with overwrite=True
    (the human CLI) — never from an agent. Returns {"added": [...], "replaced": [...], "refused": [...]}."""
    out = {"added": [], "replaced": [], "refused": []}
    for g in load_visual(workspace):
        if gate_name and g["name"] != gate_name:
            continue
        for name, actual in shots_of(workspace, g, since).items():
            if names and name not in names:
                continue
            dest = os.path.join(workspace, g["baselines"], name + ".png")
            rel = os.path.relpath(dest, workspace).replace("\\", "/")
            if os.path.isfile(dest):
                if not overwrite:
                    out["refused"].append(rel)
                    continue
                shutil.copyfile(actual, dest)
                out["replaced"].append(rel)
            else:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copyfile(actual, dest)
                out["added"].append(rel)
    return out


def baseline_dirs(workspace: str) -> list:
    try:
        return [g["baselines"].replace("\\", "/").strip("/") for g in load_visual(workspace)]
    except ValueError:
        return []


def now() -> float:
    return time.time()
