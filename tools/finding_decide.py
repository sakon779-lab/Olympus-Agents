"""A person's decision on a finding the blue team did not confirm (12 Dec 2026, OLY-47).

Aegis's second check (core/finding_record.py, security.triage_facts) may say a finding is refuted,
not-security, a primitive or unclear. When the attacker's own steps reproduce it, no agent may
dismiss it (security.dismiss_not_reachable) — so it waits, status `refuted`, with no fix card, and
the attacked card carries a comment with the facts. This is the person's answer:

  python -m tools.finding_decide SEC-ONODE-90-1 --dismiss "the buyer's own receipt, by design"
      → false_positive in every copy, dated, with the reason (a fix card, if any, is closed on Jira)
  python -m tools.finding_decide SEC-ONODE-90-1 --uphold "a real leak: the id is guessable"
      → the triage becomes confirmed (the person's reason kept); then `python run_aegis.py <id>`
        designs the fix card
  python -m tools.finding_decide SEC-ONODE-90-1
      → shows the finding and its triage, changes nothing
"""
import argparse
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import finding_record as fr  # noqa: E402
from core import security_probe as sp  # noqa: E402


def _find(fid: str) -> dict:
    for f in sp.load_findings():
        if str(f.get("id", "")).upper() == fid.strip().upper():
            return f
    raise SystemExit(f"no finding {fid}")


def show(f: dict) -> str:
    t = f.get("triage") or {}
    lines = [f"{f['id']} [{f.get('severity')}] {f.get('status')} · {f.get('endpoint')} · {f.get('title')}",
             f"  fingerprint: {fr.fingerprint_of(f)}"]
    for k in ("attacker", "missing_control", "gain", "blast_radius"):
        if f.get(k):
            lines.append(f"  {k}: {f[k]}")
    if t:
        lines.append(f"  second check: {t.get('verdict')} ({t.get('severity')}) — {t.get('reason')}")
        for k in ("input_controller", "before", "gain", "blast_radius", "preconditions", "evidence"):
            lines.append(f"    {k}: {t.get(k)}")
    return "\n".join(lines)


def dismiss(f: dict, reason: str) -> str:
    stamp = datetime.now()
    sp.update_finding(f["id"], status="false_positive", closed_at=stamp.isoformat(timespec="seconds"),
                      note=f"dismissed {stamp:%Y-%m-%d %H:%M} as false positive (a person's decision): {reason}")
    card = f.get("fix_card")
    if not card:
        return f"⚪ {f['id']} dismissed as false positive"
    from core.tools.jira_ops import add_issue_comment, transition_issue
    add_issue_comment(card, f"🛡️ {f['id']} เป็น false positive (a person's decision) — ปิดการ์ดโดยไม่แก้โค้ด / "
                            f"closed without a code change.\n\n{reason}")
    res = transition_issue(card, ["Won't Do", "Cancelled", "Done"])
    return f"⚪ {f['id']} dismissed; fix card {card} → {res.get('to') if res.get('success') else 'NOT moved: ' + str(res.get('error'))}"


def uphold(f: dict, reason: str) -> str:
    t = dict(f.get("triage") or {})
    if not t:
        raise SystemExit(f"{f['id']} has no triage to uphold — run Aegis on it: python run_aegis.py {f['id']}")
    t.update(verdict="confirmed", upheld_by_person=reason, at=datetime.now().isoformat(timespec="seconds"))
    sp.update_finding(f["id"], triage=t, status="triaged",
                      note=f"upheld {datetime.now():%Y-%m-%d %H:%M} by a person: {reason}")
    return f"🔴 {f['id']} upheld as confirmed — design the fix card: python run_aegis.py {f['id']}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("finding")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dismiss", metavar="REASON")
    g.add_argument("--uphold", metavar="REASON")
    a = ap.parse_args(argv)
    f = _find(a.finding)
    reason = (a.dismiss or a.uphold or "").strip()
    if not (a.dismiss or a.uphold):
        print(show(f))
        return 0
    if len(reason) < 20:
        raise SystemExit("give a reason a reader can check (20 characters or more)")
    if f.get("status") in ("closed", "false_positive"):
        raise SystemExit(f"{f['id']} is already {f['status']}")
    print(dismiss(f, reason) if a.dismiss else uphold(f, reason))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
