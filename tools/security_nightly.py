# -*- coding: utf-8 -*-
"""The nightly security round — run by the KB sync daemon once a day, or by hand.

    python -m tools.security_nightly              # regression + red-team sweep
    python -m tools.security_nightly --replay     # regression only (no LLM, no tokens)

1. REGRESSION (no LLM): every CLOSED finding is replayed against its project's QA stack. A
   closed hole that answers OPEN again is reopened (status "open", a dated note) and listed —
   a fix that a later change quietly undid is exactly what a nightly run is for. INCONCLUSIVE
   is reported, never counted as closed.
2. SWEEP: for every registered project whose red-team policy is per-card or nightly
   (core.security_probe.red_team_policy), one Ares round against the newest delivered card,
   each in its own process with ARES_NIGHTLY_TOKEN_CAP tokens. Every new finding goes to Aegis
   (triage + one fix card). ARES_NIGHTLY=0 on this machine skips the sweep.

Writes logs/security/nightly_<date>.json. Exit 1 when a closed finding reopened or a project that
should have been swept was not attacked (the round stalled or died), else 0.
"""
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Ares"

NIGHTLY_TOKEN_CAP = int(os.getenv("ARES_NIGHTLY_TOKEN_CAP", "1000000"))


def regression(sp=None) -> dict:
    """Replay every closed finding; reopen the ones that answer OPEN."""
    from core import security_probe as _sp
    sp = sp or _sp
    out = {"replayed": 0, "held": [], "reopened": [], "inconclusive": [], "skipped": []}
    for f in sp.load_findings():
        if f.get("status") != "closed":
            continue
        try:
            verdict, _ = sp.replay(f["steps"], sp.Session(f["issue_key"]))
        except Exception as e:  # noqa: BLE001 — a stack that is down is not a reopened hole
            out["skipped"].append(f"{f['id']}: {str(e)[:120]}")
            continue
        out["replayed"] += 1
        if verdict == sp.OPEN:
            sp.update_finding(f["id"], status="open",
                              note=f"reopened by the nightly regression {datetime.now():%Y-%m-%d}: "
                                   f"the replay shows the hole again")
            out["reopened"].append(f["id"])
        elif verdict == sp.INCONCLUSIVE:
            out["inconclusive"].append(f["id"])
        else:
            out["held"].append(f["id"])
    return out


def _newest_card(prefix: str):
    from core.contract_store import delivered_contracts
    rows = delivered_contracts(prefix)
    return rows[0][0] if rows else None


def _reachable(sp, card) -> bool:
    """Any HTTP answer from the project's target = up. A stack that is off at 02:00 (the machine
    slept, the project is parked) must not cost a red-team round that can only see errors."""
    import requests
    try:
        requests.get(sp.targets_for(card)["base"] + "/", timeout=5)
        return True
    except Exception:  # noqa: BLE001
        return False


def sweep(sp=None, run=None, reachable=None) -> dict:
    """One Ares round per opted-in project whose target answers, then Aegis on each new finding."""
    from core import security_probe as _sp
    from core.contract_store import project_prefixes
    sp = sp or _sp
    reachable = reachable or (lambda card: _reachable(sp, card))
    if run is None:
        from a2a.choreography import run_agent_process as run
    aegis_cap = int(os.getenv("AEGIS_RUN_TOKEN_CAP", "600000"))
    out = {"projects": {}, "new_findings": []}
    for prefix in [p for p in project_prefixes() if p]:
        card = _newest_card(prefix)
        if not card:
            out["projects"][prefix] = "no delivered card"
            continue
        try:
            mode = sp.red_team_policy(card)["mode"]
        except ValueError as e:
            out["projects"][prefix] = f"bad policy: {e}"
            continue
        if mode == "off":
            out["projects"][prefix] = "red team off"
            continue
        if not sp.red_team_policy(card).get("nightly_sweep", True):
            out["projects"][prefix] = "nightly sweep off (security.nightly_sweep: false) — per-card only; closed findings still replayed"
            continue
        if not reachable(card):
            out["projects"][prefix] = "target does not answer — skipped, no tokens spent"
            continue
        before = {f.get("id") for f in sp.load_findings()}
        task = (f"Nightly sweep of {prefix}: attack every endpoint its delivered contracts declare, "
                f"starting from {card}. Record only findings that reproduce.")
        from a2a.choreography import red_team_round
        gap = red_team_round(card, task, NIGHTLY_TOKEN_CAP, f"ares_nightly_{prefix}.log", run=run,
                             kind="nightly")
        new = [f["id"] for f in sp.load_findings() if f.get("id") not in before]
        # "0 new" after a round that never attacked is not a clean night (ONODE-58, 16 Nov 2026)
        out["projects"][prefix] = (f"NOT SWEPT via {card} — {gap}" if gap
                                   else f"swept via {card} ({len(new)} new)")
        if gap:
            out.setdefault("not_swept", []).append(prefix)
        for fid in new:
            run("run_aegis.py", fid, aegis_cap, f"aegis_{fid}.log")
        out["new_findings"] += new
    return out


def main() -> int:
    report = {"at": datetime.now().isoformat(timespec="seconds"), "regression": regression()}
    if "--replay" not in sys.argv and os.getenv("ARES_NIGHTLY", "1").strip() != "0":
        report["sweep"] = sweep()
    d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs", "security")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, f"nightly_{datetime.now():%Y%m%d}.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    reg = report["regression"]
    print(f"🔁 regression: {reg['replayed']} replayed · {len(reg['held'])} held · "
          f"{len(reg['reopened'])} REOPENED {reg['reopened']} · {len(reg['inconclusive'])} inconclusive"
          f" · {len(reg['skipped'])} skipped")
    if "sweep" in report:
        for p, s in report["sweep"]["projects"].items():
            print(f"🔴 {p}: {s}")
    not_swept = (report.get("sweep") or {}).get("not_swept") or []
    if not_swept:
        print(f"⚠️ NOT SWEPT: {not_swept} — the red team did not attack; tonight is not a clean result for them")
    return 1 if reg["reopened"] or not_swept else 0


if __name__ == "__main__":
    sys.exit(main())
