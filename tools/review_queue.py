# -*- coding: utf-8 -*-
"""The human side of "AI merges, a human reviews after" (10 Nov 2026).

Every PR the chain merged on its own carries the `ai-merged` label until a person has looked.
Nothing helped that person look: 59 app PRs and 20 QA PRs were waiting with the label on the
day this was written. This tool is the review queue's two ends on this machine; the queue itself
is a page (a claude.ai Artifact) where the person reads and decides.

    python -m tools.review_queue collect [--out queue.json]       # every ai-merged PR, riskiest first
    python -m tools.review_queue apply decisions.json [--dry-run]  # carry the person's decisions out

`collect` reads each PR (title, branch, diff size, files, the Olympus merge record and the PR
body) and gives it a risk score with the reasons, so the riskiest are read first.
`apply` takes [{"id": "<repo>#<n>", "status": "reviewed"|"problem", "note": "..."}]:
  reviewed -> the `ai-merged` label is removed (the label's own meaning: a human has looked)
  problem  -> a comment carrying the note is posted, the label `review-problem` is added and
              `ai-merged` stays. Opening a fix card is the person's call, never done here.
"""
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

OWNER = os.getenv("REVIEW_QUEUE_OWNER", "sakon779-lab")
REPOS = {"app": "olympus-node-demo", "qa": "qa-automation-repo"}
LABEL = "ai-merged"
PROBLEM_LABEL = "review-problem"

_CARD_RE = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\b")
_CONCERN_RE = re.compile(r"⚠️|⛔|\bgaps?\b|could not|unreviewed|not reviewed|disagreed|flagged|"
                         r"human eye|a person decides", re.I)


def _gh(args, timeout=60):
    r = subprocess.run(["gh"] + args, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])}: {(r.stderr or '').strip()[:300]}")
    return r.stdout


def _kind(files):
    paths = [f.replace("\\", "/") for f in files]
    if any(p.startswith(("src/", "lib/", "app/", "mobile/src/", "mobile/app/")) for p in paths):
        return "code"
    if any(p.startswith(("tests/", "test_designs/", "baselines/", "resources/")) for p in paths):
        return "tests"
    if paths and all(p.startswith(".olympus/") for p in paths):
        return "design"
    return "other"


def _record(comments):
    """The Olympus merge record (the chain's own comment) and every earlier Olympus verdict."""
    mine = [c for c in comments if "Olympus" in (c.get("body") or "")[:200]]
    return mine[-1]["body"] if mine else "", mine


def score(pr: dict) -> dict:
    """Risk 0..100 with the reasons, from what the PR and its records say. A heuristic for the
    ORDER a person reads in, never a verdict."""
    risk, why = 0, []
    kind = pr["kind"]
    if kind == "code":
        risk += 30
        why.append("changes app code")
    elif kind == "tests":
        risk += 15
        why.append("changes tests or baselines")
    elif kind == "design":
        risk += 5
    size = pr["additions"] + pr["deletions"]
    if size > 500:
        risk += 20
        why.append(f"large diff ({size} lines)")
    elif size > 150:
        risk += 10
        why.append(f"{size} lines changed")
    if not pr["record"]:
        risk += 20
        why.append("no Olympus merge record on the PR")
    concerns = pr["concerns"]
    if any("⛔" in c for c in concerns):
        risk += 30
        why.append("a check said ⛔")
    if any(re.search(r"⚠️|could not|unreviewed|not reviewed|human eye|flagged|disagreed", c, re.I) for c in concerns):
        risk += 25
        why.append("something was left for a person")
    if pr["rejections"] > 0:
        risk += 10
        why.append(f"gate 3 rejected {pr['rejections']}× before approving")
    if pr["new_baselines"]:
        risk += 10
        why.append(f"{pr['new_baselines']} new screenshot baseline(s) to glance at")
    if "security" in pr["labels"] or "SEC-" in pr["title"]:
        risk += 20
        why.append("security fix")
    return dict(pr, risk=min(100, risk), risk_reasons=why)


def collect() -> list:
    out = []
    for short, repo in REPOS.items():
        full = f"{OWNER}/{repo}"
        listing = json.loads(_gh(["pr", "list", "--repo", full, "--state", "merged", "--label", LABEL,
                                  "--limit", "500", "--json", "number"]))
        for row in listing:
            n = row["number"]
            d = json.loads(_gh(["pr", "view", str(n), "--repo", full, "--json",
                                "number,title,url,mergedAt,headRefName,additions,deletions,files,labels,body,comments"]))
            files = [f["path"] for f in d.get("files") or []]
            record, verdicts = _record(d.get("comments") or [])
            text = (d.get("body") or "") + "\n" + record
            concerns = []
            for ln in text.splitlines():
                ln = ln.strip().lstrip("-* ").strip()
                if ln and _CONCERN_RE.search(ln) and "Label `ai-merged`" not in ln and "Review after the fact" not in ln \
                        and not ln.startswith("_"):
                    concerns.append(ln[:300])
            checks = [ln.strip()[2:].strip()[:200] for ln in record.splitlines() if ln.strip().startswith("- ")]
            # the reviewer's words: the paragraph(s) between the record's header and its check list
            # (agent PR bodies were cut to their first line until 10 Nov 2026, so this is often
            # the only description the PR has)
            verdict = []
            for ln in record.splitlines()[1:]:
                t = ln.strip()
                if t.startswith(("Machine checks", "- ", "_")):
                    break
                if t:
                    verdict.append(t)
            m = _CARD_RE.search(d.get("title") or "") or _CARD_RE.search(d.get("headRefName") or "")
            new_baselines = sum(1 for f in files if f.startswith("baselines/"))
            pr = {
                "id": f"{short}#{n}", "repo": short, "repo_full": full, "number": n,
                "url": d.get("url"), "title": d.get("title") or "", "card": m.group(1) if m else "",
                "merged_at": d.get("mergedAt") or "", "branch": d.get("headRefName") or "",
                "additions": d.get("additions") or 0, "deletions": d.get("deletions") or 0,
                "files_changed": len(files), "top_files": files[:8], "kind": _kind(files),
                "labels": [lb["name"] for lb in d.get("labels") or []],
                "record": record[:200].split("\n", 1)[0].replace("*", "").strip() if record else "",
                "checks": checks[:12], "concerns": list(dict.fromkeys(concerns))[:8],
                "verdict": " ".join(verdict)[:1200], "body": (d.get("body") or "").strip()[:600],
                "rejections": sum(1 for v in verdicts if "REJECT" in (v.get("body") or "")[:200]),
                "new_baselines": new_baselines,
            }
            out.append(score(pr))
    out.sort(key=lambda p: (-p["risk"], p["merged_at"]))
    return out


def apply(decisions: list, dry_run: bool = False) -> list:
    done = []
    for d in decisions:
        short, _, n = str(d.get("id") or "").partition("#")
        repo = REPOS.get(short)
        if not repo or not n.isdigit():
            done.append(f"skip {d.get('id')}: unknown id")
            continue
        full, status, note = f"{OWNER}/{repo}", d.get("status"), str(d.get("note") or "").strip()
        if status == "reviewed":
            cmd = ["pr", "edit", n, "--repo", full, "--remove-label", LABEL]
            if not dry_run:
                _gh(cmd)
            done.append(f"{d['id']}: reviewed — label {LABEL} removed")
        elif status == "problem":
            body = ("**👀 Human review after the AI merge: a problem.**\n\n" + (note or "(no note)")
                    + "\n\n_The `ai-merged` label stays until this is resolved; a fix card is the reviewer's call._")
            if not dry_run:
                _gh(["pr", "comment", n, "--repo", full, "--body", body])
                try:
                    _gh(["pr", "edit", n, "--repo", full, "--add-label", PROBLEM_LABEL])
                except RuntimeError:
                    _gh(["label", "create", PROBLEM_LABEL, "--repo", full, "--color", "D93F0B",
                         "--description", "a human review after an AI merge found a problem"])
                    _gh(["pr", "edit", n, "--repo", full, "--add-label", PROBLEM_LABEL])
            done.append(f"{d['id']}: problem — note commented, label {PROBLEM_LABEL} added")
        else:
            done.append(f"skip {d['id']}: status {status!r}")
    return done


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in ("collect", "apply"):
        print(__doc__)
        return 2
    if argv[0] == "collect":
        q = collect()
        if "--out" in argv:
            with open(argv[argv.index("--out") + 1], "w", encoding="utf-8") as f:
                json.dump(q, f, ensure_ascii=False, indent=1)
        print(f"{len(q)} PR(s) waiting for a human review: "
              + ", ".join(f"{p['id']} ({p['risk']})" for p in q[:10]) + (" …" if len(q) > 10 else ""))
        return 0
    if len(argv) < 2:
        print("apply needs a decisions.json")
        return 2
    with open(argv[1], encoding="utf-8") as f:
        decisions = json.load(f)
    for line in apply(decisions, dry_run="--dry-run" in argv):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
