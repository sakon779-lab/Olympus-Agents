"""Every published design contract must also exist as a Design Contract subtask on its card.

    python -m tools.check_contract_mirror          # report
    python -m tools.check_contract_mirror --fix    # report, then create what is missing

Why this exists: the Jira mirror in `publish_design_contract` is deliberately best-effort — the KB
write must never fail because Jira is down — so when it does fail it leaves one warning line in a
log nobody re-reads and NOTHING on the card. PLRS-49 sat like that for a full pipeline run: the
contract was in the KB the whole time, but anyone opening the card saw no design at all and
reasonably concluded Prometheus had never run.

Silent failures need a sweep, because the whole point is that no one was told.
"""
import argparse
import json
import logging
import os
import sys
import urllib.parse

try:  # the report uses ✅/❌/⚠️ and a Windows console is cp1252 by default
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import core.network_fix  # noqa: F401  (import side effect: IPv4 + session policy)
from core.config import settings
from core.tools.jira_ops import _jira_api, create_or_update_design_subtask

logger = logging.getLogger("CheckContractMirror")

from core.contract_store import delivered_contracts, project_prefixes  # ที่เดียวที่รู้ว่า contract อยู่ไหน
JIRA_SUMMARY_MAX = 255


def _contracts(prefix: str):
    """(ticket, contract) for every contract on a project's origin/main (.olympus/contracts/);
    empty prefix = every project .env registers."""
    scopes = [prefix] if prefix else project_prefixes()
    seen = set()
    for scope in scopes:
        for ticket, contract, _t in sorted(delivered_contracts(f"{scope}-0" if scope else ""),
                                           key=lambda e: e[0]):
            if ticket in seen or (prefix and not ticket.startswith(prefix.upper() + "-")):
                continue
            seen.add(ticket)
            yield ticket, contract


def _has_design_subtask(ticket: str):
    """(found, error) — `found` is None when the query itself failed, so a Jira outage cannot be
    mistaken for a missing subtask."""
    jql = urllib.parse.quote(f'parent = "{ticket}" AND issuetype = Subtask')
    status, body = _jira_api(
        "GET", f"{settings.JIRA_URL}/rest/api/3/search/jql?jql={jql}&maxResults=50&fields=summary")
    if status != 200 or not isinstance(body, dict):
        return None, f"query failed: {status}"
    for issue in body.get("issues", []):
        if str(issue.get("fields", {}).get("summary", "")).startswith("Design Contract"):
            return True, None
    return False, None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fix", action="store_true", help="create the missing subtasks")
    parser.add_argument("--prefix", default="PLRS", help="project prefix (empty = all contracts)")
    args = parser.parse_args()

    missing, unreachable = [], []
    for ticket, contract in _contracts(args.prefix):
        found, err = _has_design_subtask(ticket)
        summary = f"Design Contract: {contract.get('summary', ticket)}"
        # a summary over Jira's cap is what broke PLRS-49 — report it even when the subtask exists,
        # because the NEXT publish of that card would be the one to fail
        long_note = (f"  ⚠️ summary is {len(summary)} chars (Jira caps at {JIRA_SUMMARY_MAX})"
                     if len(summary) > JIRA_SUMMARY_MAX else "")
        if found is None:
            unreachable.append(ticket)
            print(f"  ??  {ticket:<10} {err}")
        elif found:
            print(f"  OK  {ticket:<10}{long_note}")
        else:
            missing.append((ticket, contract))
            print(f"  ❌  {ticket:<10} no Design Contract subtask{long_note}")

    print()
    if unreachable:
        print(f"⚠️  {len(unreachable)} card(s) could not be checked: {unreachable}")
    if not missing:
        print("✅ every published contract is mirrored on its card")
        return 0 if not unreachable else 2

    print(f"❌ {len(missing)} contract(s) with no subtask: {[t for t, _ in missing]}")
    if not args.fix:
        print("   run again with --fix to create them")
        return 1

    for ticket, contract in missing:
        res = create_or_update_design_subtask(
            parent_key=ticket,
            summary=f"Design Contract: {contract.get('summary', ticket)}",
            body_text=json.dumps(contract, indent=2, ensure_ascii=False))
        print(f"   {ticket}: " + (f"{res['action']} {res['key']}" if res.get("success")
                                  else f"FAILED — {res.get('error')}"))
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s - %(message)s")
    sys.exit(main())
