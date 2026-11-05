# -*- coding: utf-8 -*-
"""Does the board say what git says? A card whose contract ships on origin/main must be Done.

**Why (5 Nov 2026).** Every ONODE card delivered since 2 Nov — merged, deployed, QA green — still
read "To Do" three days later. No handler had moved a card (now Themis does: advance_card), and
the daemon's status drift check compares the KB with Jira only, so it copied the stale board into
both stores every 30 minutes and reported "clean". Two copies that are wrong the same way agree
with each other; the check has to look at the layer that cannot lie — what is on main.

Delivered = `core.contract_store.delivered_contracts(prefix)` (the contract on the project's
origin/main). For each delivered card: the card must be Done, and its "Design Contract" subtask
(Prometheus's deliverable) must be Done. Not covered: a card that is Done without a delivered
contract — a person may close a card for any reason.

    python -m tools.check_board_drift            # report only, every registered project
    python -m tools.check_board_drift --fix      # Themis moves each drifted card (and subtask) to Done
    python -m tools.check_board_drift ONODE      # one project

exit code (a crash is not a finding): 0 = no drift · 1 = drift · 2 = could not check
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

import core.network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402

# The board is Themis's to move; the check runs as the one who would fix it.
settings.CURRENT_AGENT_NAME = "Themis"

# the tool's contract with run_kb_sync — it compares this exact text
CLEAN_PHRASE = "board 0 drift"
DONE = "done"


def board(prefix: str) -> dict:
    """{key: {"status", "parent", "summary"}} for every issue in the project."""
    from core.tools.jira_ops import _jira_api
    base = settings.JIRA_URL.rstrip("/")
    jql = f"project%3D{prefix}%20ORDER%20BY%20key%20ASC"
    out, token = {}, None
    while True:
        url = f"{base}/rest/api/3/search/jql?jql={jql}&maxResults=100&fields=status,parent,summary"
        if token:
            url += f"&nextPageToken={token}"
        code, body = _jira_api("GET", url)
        if code != 200 or not isinstance(body, dict):
            raise RuntimeError(f"Jira search failed ({code}): {str(body)[:200]}")
        for iss in body.get("issues", []):
            f = iss.get("fields") or {}
            out[iss["key"]] = {"status": (f.get("status") or {}).get("name", ""),
                               "parent": (f.get("parent") or {}).get("key"),
                               "summary": f.get("summary") or ""}
        token = body.get("nextPageToken")
        if not token or body.get("isLast"):
            break
    return out


def delivered(prefix: str) -> set:
    from core.contract_store import delivered_contracts
    return {t[0] for t in delivered_contracts(prefix) or []}


def scan(prefixes: list, board_fn=board, delivered_fn=delivered) -> dict:
    """{"checked": n, "drift": [(key, status, why)], "errors": [(prefix, err)]}"""
    res = {"checked": 0, "drift": [], "errors": []}
    for prefix in prefixes:
        try:
            shipped = delivered_fn(prefix)
            if not shipped:
                continue                     # nothing on main yet = nothing to compare
            issues = board_fn(prefix)
        except Exception as e:  # noqa: BLE001 — "could not check" is reported, not counted
            res["errors"].append((prefix, str(e)[:200]))
            continue
        subtasks = {}
        for key, it in issues.items():
            if it["parent"] and it["summary"].startswith("Design Contract"):
                subtasks.setdefault(it["parent"], []).append(key)
        for key in sorted(shipped, key=lambda k: int(k.rsplit("-", 1)[1]) if k.rsplit("-", 1)[1].isdigit() else 0):
            res["checked"] += 1
            it = issues.get(key)
            if it is None:
                res["drift"].append((key, "?", "contract on main but no such card on the board"))
                continue
            if it["status"].lower() != DONE:
                res["drift"].append((key, it["status"], "contract on main, card not Done"))
            for sub in subtasks.get(key, []):
                if issues[sub]["status"].lower() != DONE:
                    res["drift"].append((sub, issues[sub]["status"], f"design subtask of delivered {key} not Done"))
    return res


def report(res: dict) -> str:
    lines = [f"delivered cards checked: {res['checked']}"]
    for key, status, why in res["drift"]:
        lines.append(f"  {key:<10} {status:<12} {why}")
    for prefix, err in res["errors"]:
        lines.append(f"  ⛔ {prefix}: could not check — {err}")
    if res["drift"]:
        lines.append("  👉 python -m tools.check_board_drift --fix  (Themis moves them; or run the card's chain)")
    lines.append(CLEAN_PHRASE if not res["drift"] else f"⚠️ board {len(res['drift'])} drift")
    return "\n".join(lines)


def fix(res: dict) -> list:
    """Themis closes every drifted card; a subtask follows its parent inside advance_card."""
    from agents.themis.agent import advance_card
    moved = []
    for key, _status, why in res["drift"]:
        if "subtask" in why:
            continue                         # advance_card on the parent closes it
        if advance_card(key, "done").get("success"):
            moved.append(key)
    return moved


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    do_fix = "--fix" in argv
    args = [a for a in argv if a != "--fix"]
    if args:
        prefixes = [a.upper() for a in args]
    else:
        from core.contract_store import project_prefixes
        prefixes = [p for p in project_prefixes() if p]
    try:
        res = scan(prefixes)
    except Exception as e:  # noqa: BLE001
        print(f"❌ could not check the board: {str(e)[:300]}")
        return 2
    print(report(res))
    if res["errors"] and not res["drift"]:
        return 2
    if do_fix and res["drift"]:
        moved = fix(res)
        print(f"fixed: {len(moved)} card(s) moved to Done by Themis — {', '.join(moved)}")
        res = scan(prefixes)
        print(report(res))
    return 0 if not res["drift"] else 1


if __name__ == "__main__":
    sys.exit(main())
