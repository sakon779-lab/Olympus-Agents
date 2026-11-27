# -*- coding: utf-8 -*-
"""The vulnerability KB's kept results as a JUnit report — what Jenkins shows (OLY-48, 27 Nov 2026).

    python -m tools.vuln_report --junit results/vuln/vulnerabilities.xml --text results/vuln/report.txt

The user: the results should be visible on Jenkins like the functional and performance runs. Job
`Olympus-Vulnerabilities` (jenkins/host/jobs) runs this after every KB-sync round; it reads what
`tools/vuln_watch` and `tools/vuln_prove` kept (core/vuln_kb state + core/vuln_results) — no network,
no second round, nothing written to the KB.

JUnit layout (one suite per project, then one for the red team's proofs):
  * one test per shipped package version that carries a published hole
      failure — a hole a branch would be stopped by (vuln_kb.stops_branch), with the fix card if any
      skipped — holes that only get told (a dev tool, below the block severity, no fixed release yet),
                 and every case of a project that only reports (not in VULN_CARD_PROJECTS: MVPIT)
  * one test per project, "no hole a branch would be stopped by" — so a clean project is a green
    test, and the trend shows it
  * one test per red-team proof: proven (a finding not closed yet) = failure, not shown = passed
    with Ares's conclusion, a round that did not attack = skipped

exit: 0 nothing blocking in OUR projects · 3 something is (the job reads it as UNSTABLE) ·
2 the KB state could not be read
"""
import argparse
import os
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from core import vuln_kb as vk  # noqa: E402
from core import vuln_results as vr  # noqa: E402


def _case(suite, classname: str, name: str, *, failure: str = None, skipped: str = None, out: str = ""):
    c = ET.SubElement(suite, "testcase", classname=classname, name=name, time="0")
    if failure is not None:
        ET.SubElement(c, "failure", message=failure[:300], type="vulnerability").text = failure
    elif skipped is not None:
        ET.SubElement(c, "skipped", message=skipped[:300])
    if out:
        ET.SubElement(c, "system-out").text = out
    return c


def build(state: dict, proofs: list, findings: dict, projects: list) -> tuple:
    """(ElementTree root, blocking count in our projects, summary lines)."""
    root = ET.Element("testsuites", name="vulnerabilities")
    exposures = list((state.get("exposures") or {}).values())
    cards = {g: r for g, r in (state.get("cards") or {}).items() if not r.get("gone_at")}
    by_repo: dict = {}
    for e in exposures:
        by_repo.setdefault(e["repo"], []).append(e)
    blocking, lines = 0, []
    for repo in sorted(by_repo):
        ours = repo.upper() in projects
        suite = ET.SubElement(root, "testsuite", name=f"{repo} shipped dependencies")
        groups: dict = {}
        for e in vk.order(by_repo[repo]):
            groups.setdefault(vk.group_of(e), []).append(e)
        stopped = 0
        for g, es in groups.items():
            e0 = es[0]
            name = f"{e0['package']}@{e0['version']} ({e0['file']}{', dev' if e0.get('dev') else ''})"
            detail = "\n".join(vk.line(e) for e in es)
            stop = [e for e in es if vk.stops_branch(e)]
            card = (cards.get(g) or {}).get("card")
            if stop and ours:
                stopped += 1
                msg = (f"{len(stop)} hole(s) a branch would be stopped by: "
                       + ", ".join(f"{e['id']} [{e.get('severity')}{' · KEV' if e.get('kev') else ''}]" for e in stop)
                       + f" → fixed in {', '.join(sorted({f for e in stop for f in e.get('fixed') or []})[:4])}"
                       + (f" · fix card {card}" if card else " · no fix card (in the baseline: a person's batch)"))
                _case(suite, repo, name, failure=msg, out=detail)
            elif stop:
                stopped += 1
                _case(suite, repo, name, skipped=f"{repo} is report-only (not in VULN_CARD_PROJECTS): {len(stop)} hole(s) "
                                                 f"that would stop a branch", out=detail)
            else:
                why = sorted({"a dev tool" if e.get("dev") else ("no fixed release yet" if not e.get("fixed")
                                                                  else "below the block severity") for e in es})
                _case(suite, repo, name, skipped=f"{len(es)} hole(s), told not blocking: {', '.join(why)}", out=detail)
        summary = f"{repo}: {len(groups)} package version(s) with a published hole, {stopped} that would stop a branch"
        if ours:
            _case(suite, repo, "no hole a branch would be stopped by",
                  failure=summary if stopped else None, out=summary)
            blocking += stopped
        lines.append(summary + ("" if ours else " (report only)"))
        suite.set("tests", str(len(suite)))
    ps = ET.SubElement(root, "testsuite", name="red-team proofs on QA")
    for p in proofs:
        name = f"{p['issue_key']} {p.get('package')}@{p.get('version')} ({', '.join(a['id'] for a in p.get('advisories') or [])[:80]})"
        a = p.get("ares") or {}
        out = (f"{p['ts']} · Ares {a.get('outcome')} · {a.get('probes')} probes · {a.get('steps')} steps · log {p.get('log')}\n"
               + (p.get("conclusion") or ""))
        open_f = [f for f in p.get("findings") or [] if (findings.get(f["id"]) or {}).get("status") not in ("closed", "false_positive")]
        if p["outcome"] == "proven" and open_f:
            blocking += 1
            _case(ps, p["issue_key"], name, failure="proven reachable on QA, finding not closed yet: "
                  + ", ".join(f"{f['id']} [{f.get('severity')}] {f.get('title')}" for f in open_f), out=out)
        elif p["outcome"] == "not-an-attack":
            _case(ps, p["issue_key"], name, skipped="the red-team round did not attack — nothing known", out=out)
        else:
            _case(ps, p["issue_key"], name, out=out)
    ps.set("tests", str(len(ps)))
    lines.append(f"red-team proofs kept: {len(proofs)}")
    return root, blocking, lines


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--junit", default=os.path.join("results", "vuln", "vulnerabilities.xml"))
    ap.add_argument("--text", default=os.path.join("results", "vuln", "report.txt"))
    a = ap.parse_args()
    state = vk._load()
    if not state.get("exposures") and not state.get("last_round"):
        print(f"❌ no vulnerability KB state at {vk.state_path()}")
        return 2
    try:
        from core import security_probe as sp
        findings = {f["id"]: f for f in sp.load_findings()}
    except Exception:                            # noqa: BLE001 — a proof's finding then reads as open
        findings = {}
    root, blocking, lines = build(state, vr.proofs(), findings, vk.card_projects())
    for path in (a.junit, a.text):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    ET.ElementTree(root).write(a.junit, encoding="utf-8", xml_declaration=True)
    last = state.get("last_round") or {}
    head = (f"vulnerability KB — last round {last.get('at', 'never')}, {last.get('deps', 0)} dependencies, "
            f"KEV {((state.get('kev') or {}).get('version')) or '—'}")
    text = "\n".join([head, *lines, "", vr.report("", last=20)])
    with open(a.text, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print(text)
    print(f"\nJUnit → {a.junit}")
    return 3 if blocking else 0


if __name__ == "__main__":
    sys.exit(main())
