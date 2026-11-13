"""A project's code lives under its EPIC — never under a card.

The user's rule (12 Nov 2026, said again after it had been lost): a project's KB starts from its
epic. Order is epic → its cards → code; every card is a child of the epic, every CodeNode
BELONGS_TO the epic, and a card reaches code only through IMPLEMENTS.

What had happened instead: a project with no epic (ONODE) bound its code to "the card that
merged it", then to "the newest published design". 782 ONODE CodeNodes ended up BELONGING_TO
up to 21 Story cards each, the exact-match pass (which reads the epic's children) found the
Story's Design subtasks instead of cards, and the semantic mapper was left to guess for
everything. OLY had its epic, but 17 of its 46 cards were never under it, so the exact-match
never read them.

`code_epic(prefix)` is the ONE answer for "which ticket does this project's code belong to":
  1. `CODESYNC_EPIC_<PREFIX>` in .env (a project with several epics must say which),
  2. else the project's single Epic in the graph,
  3. else None — and `epic_problem(prefix)` says why. Nobody binds code to a card instead.
"""
from __future__ import annotations

EPIC_TYPE = "Epic"


def _kb_epics(prefix: str) -> list[str]:
    """Epic tickets of the project in the graph (seam for the evals)."""
    from core.tools.neo4j_ops import get_neo4j_driver
    d = get_neo4j_driver()
    try:
        with d.session() as s:
            return sorted(r["id"] for r in s.run(
                "MATCH (e:Ticket) WHERE e.id STARTS WITH $p AND e.type = $t RETURN e.id AS id",
                p=f"{prefix}-", t=EPIC_TYPE))
    finally:
        d.close()


def code_epic(prefix: str) -> str | None:
    prefix = (prefix or "").upper()
    if not prefix:
        return None
    from core.config import env_value
    declared = (env_value(f"CODESYNC_EPIC_{prefix}") or "").strip().upper()
    if declared:
        return declared
    try:
        epics = _kb_epics(prefix)
    except Exception:  # noqa: BLE001 — no graph = no answer, never a guess
        return None
    return epics[0] if len(epics) == 1 else None


def epic_problem(prefix: str) -> str:
    """Why `code_epic` answered None, in words a person can act on ("" when it did not)."""
    prefix = (prefix or "").upper()
    if code_epic(prefix):
        return ""
    try:
        epics = _kb_epics(prefix)
    except Exception as e:  # noqa: BLE001
        return f"{prefix}: the graph cannot be asked ({str(e).splitlines()[0][:120]})"
    if not epics:
        return (f"{prefix}: no Epic in the KB — create the project's epic in Jira, put its cards "
                f"under it, sync it (python -m tools.sync_jira_pipeline <EPIC>); code is never "
                f"bound to a card instead")
    return (f"{prefix}: {len(epics)} epics in the KB ({', '.join(epics)}) — declare which one the "
            f"code belongs to: CODESYNC_EPIC_{prefix}=<EPIC> in .env")


def retired_projects() -> set:
    """Projects that have ended (`KB_RETIRED_PROJECTS=SOB2,…`, 13 Nov 2026): the KB keeps nothing of
    them, so no sync may bring them back — Jira's `updated >= -Nh` sweep reads every project, and
    one edit on an old card would re-create its ticket. A team retires a project here, no code change."""
    from core.config import env_value
    return {p.strip().upper() for p in str(env_value("KB_RETIRED_PROJECTS") or "").split(",") if p.strip()}


def is_retired(key_or_prefix: str) -> bool:
    return str(key_or_prefix or "").split("-")[0].upper() in retired_projects()

