# -*- coding: utf-8 -*-
"""Ares proves a dependency fix card's holes on the project's QA stack, then the card moves on (OLY-48).

    python -m tools.vuln_prove ONODE-80          # the card vuln_watch opened (its record is in the KB state)

The user (27 Nov 2026): a hole found in what OUR project ships is proven by Ares on OUR QA stack
before the fix is built. One red-team round (its own process, ARES_RUN_TOKEN_CAP) told the
package, the version, the advisories — fenced, outsiders wrote them — and to find whether a
request anyone can send reaches the vulnerable behaviour. Whatever Ares records has already
replayed (record_finding's own gate); it is tied to the fix card (`fix_card`), so when the bump
passes QA the replay runs again and the finding closes only on CLOSED (on_tests_passed_close_findings).
Not proven is said as what it is: not shown reachable in this round — never "safe"; the bump still ships.

The round holds the machine's chain slot (core/chain_lock): it attacks the security stack a
chain's deploy would replace. Then the card's chain starts where its record says auto.

exit: 0 the round ran (proven or not) · 3 the round was not an attack (stalled / refused) ·
4 another chain holds the slot (vuln_watch tries again next round) · 2 no such card record
"""
import os
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

import core.network_fix  # noqa: E402,F401
from core import vuln_kb as vk  # noqa: E402


def task_for(card: str, es: list) -> str:
    from core.untrusted import fence
    e0 = es[0]
    advisories = "\n\n".join(
        f"{e['id']} [{e.get('severity')}{' · KEV' if e.get('kev') else ''}] {e.get('summary', '')}\n"
        f"{(vk._load().get('advisories', {}).get(e['id']) or {}).get('details', '')[:2500]}" for e in es[:6])
    return (
        f"Attack {card}: prove a PUBLISHED dependency hole on this project's QA deployment. "
        f"The project ships {e0['package']}@{e0['version']} ({e0['eco']}, {e0['file']}, "
        f"{'direct' if e0.get('direct') else 'transitive'}). Advisories for that version follow; "
        f"they say what the vulnerable behaviour is.\n\n"
        + fence(advisories, "osv.dev advisories", f"vuln_prove {card}") +
        "\n\nYour job, in this order: (1) ask_apollo which of the project's code uses "
        f"{e0['package']} and how (the endpoint, the parser, the option the advisory names); (2) "
        "get_attack_surface for the endpoints that reach that code; (3) send the requests the "
        "advisory describes (adapted to this app) and look for its effect. Record a finding ONLY if "
        f"its steps replay and show the effect, with the advisory id in the title (e.g. \"{es[0]['id']}: …\"). "
        "If no request anyone can send reaches the vulnerable part, finish with a summary that starts "
        "\"NOT REACHABLE:\" and says what you tried and why it does not reach — that is a result, not a "
        "failure. Never call the app safe: the package is bumped either way."
    )


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    card = sys.argv[1].strip().upper()
    found = vk.card_record(card)
    if not found:
        print(f"❌ {card}: no fix-card record in the vulnerability KB state")
        return 2
    group, rec = found
    from core import chain_lock
    if not chain_lock.claim(f"{card} (red team proof)"):
        print(f"⏳ {card}: another chain holds the slot ({chain_lock.holder() or '?'}) — next round")
        return 4
    vk.update_card(group, proof="running", proof_started=vk._now())
    es = vk.card_exposures(group)
    start = datetime.now().isoformat(timespec="seconds")
    from a2a import choreography as ch
    rc = ch.run_agent_process("run_ares.py", task_for(card, es), ch.ARES_RUN_TOKEN_CAP, f"ares_vuln_{card}.log",
                                kind="vuln-proof")
    from core import security_probe as sp
    mine = [f for f in sp.load_findings() if f.get("issue_key") == card and str(f.get("found_at") or "") >= start]
    for f in mine:
        sp.update_finding(f["id"], fix_card=card, status="fixing",
                          note=f"proven on QA for dependency fix card {card} ({', '.join(e['id'] for e in es[:4])})")
    outcome = "proven" if mine else ("not-an-attack" if rc not in (0,) else "not-shown")
    log = os.path.join("logs", "security", f"ares_vuln_{card}.log")
    if mine:
        text = ("🔴 Ares proved it on the QA stack: " + "; ".join(f"{f['id']} [{f['severity']}] {f['title']}" for f in mine)
                + ". Each finding replays; it closes only when the replay after this card's fix reads CLOSED.")
    elif outcome == "not-an-attack":
        text = (f"⚠️ The red-team round did NOT attack (exit {rc}, see {log}) — nothing is known about "
                "reachability. The bump goes ahead anyway.")
    else:
        text = ("🟡 Ares did not show the hole reachable on the QA stack in this round (see " + log +
                "). Not shown is not absent: the bump goes ahead.")
    vk.update_card(group, proof="done", proof_outcome=outcome, proof_findings=[f["id"] for f in mine],
                   proof_at=vk._now())
    try:                                         # the proof's result is kept, like a test run's
        from core import vuln_results
        ares = next((r for r in reversed(sp.rounds()) if r.get("issue_key") == card and str(r.get("ts", "")) >= start), None)
        try:
            target = sp.targets_for(card).get("base", "")
        except Exception:                        # noqa: BLE001
            target = ""
        rec = vuln_results.record_proof(card, es, outcome, mine, ares, target=target, log=log)
        vk.update_card(group, proof_id=rec["id"])
    except Exception as e:                       # noqa: BLE001
        print(f"⚠️ proof not kept: {type(e).__name__}: {str(e)[:160]}")
    text += f" Result kept: `python -m core.vuln_results {card}`."
    vk._jira_comment(card, text)
    print(text)
    chain_lock.release()
    for d in vk.advance_cards():
        print(f"  {d}")
    return 0 if outcome != "not-an-attack" else 3


if __name__ == "__main__":
    sys.exit(main())
