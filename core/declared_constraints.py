# -*- coding: utf-8 -*-
"""A foreign key a contract's rules declare is created by some schema statement (26 Dec 2026, OLY-47).

ONODE-95's whole deliverable was "give pass_cancellations.pass_id a real foreign key to
passes_quarantine(id) with ON DELETE CASCADE" — the shape ONODE-74 had declared and never created.
Its `schema_changes` held one statement, the DROP of the old constraint; the generated changeset on
main is that DROP; the card merged, deployed and went Done with the key still missing — the same
mistake ONODE-74 made. Gate 3's LLM reviewer saw it in 1 of 3 replays (tools/ab_review_framing,
26 Dec 2026) and approved the rest; no machine check compared what the rules say the schema has
with what any statement creates.

Here: every "foreign key … references <table>(<col>)" a business rule, edge case or summary states
must be matched by a `REFERENCES <table>(<col>)` in this contract's schema_changes or schema_rollback,
or in the project's delivered schema (its Liquibase changelog on origin/main, else the schema_changes
of delivered contracts). When the rule names an ON DELETE action, the matching statement carries it.
No LLM. A rule can only be checked when it names the table and column; prose like "the FK to the
quarantine table" is not read.
"""
import re
from typing import Iterable, List, Optional, Tuple

_FK_RULE = re.compile(r"foreign\s+key(?P<mid>[^;\n]{0,200}?)\breferenc\w*\s+(?P<t>[a-z_][\w]*)\s*\(\s*(?P<c>[a-z_]\w*)\s*\)"
                      r"(?P<tail>[^;\n]{0,80})", re.I)
_REF = re.compile(r"\breferences\s+(?P<t>[a-z_][\w]*)\s*\(\s*(?P<c>[a-z_]\w*)\s*\)(?P<tail>[^;\n]{0,80})", re.I)
_ON_DELETE = re.compile(r"\bon\s+delete\s+(cascade|set\s+null|set\s+default|restrict|no\s+action)", re.I)
# a sentence that says a key is NOT there, or used to be, declares nothing
_NEGATED = re.compile(r"\b(no|not|never|without|drop(?:s|ped)?|remov\w*|instead of)\b[^.;\n]{0,40}$", re.I)


def _on_delete(tail: str) -> str:
    m = _ON_DELETE.search(tail or "")
    return re.sub(r"\s+", " ", m.group(1).upper()) if m else ""


def _texts(contract: dict) -> List[Tuple[str, str]]:
    out = []
    for field in ("business_rules", "edge_cases"):
        for i, item in enumerate(contract.get(field) or [], 1):
            text = item if isinstance(item, str) else (item.get("rule") or item.get("text") or "" if isinstance(item, dict) else "")
            out.append((f"{field}[{i}]", str(text)))
    if contract.get("summary"):
        out.append(("summary", str(contract["summary"])))
    return out


def declared(contract: Optional[dict]) -> List[dict]:
    """[{table, column, on_delete, where, excerpt}] — the foreign keys the contract's words require."""
    if not isinstance(contract, dict):
        return []
    seen, out = set(), []
    for where, text in _texts(contract):
        for m in _FK_RULE.finditer(text):
            before = text[max(0, m.start() - 60):m.start()]
            if _NEGATED.search(before) or re.search(r"\b(never|not|no longer)\b", m.group("mid"), re.I):
                continue
            key = (m.group("t").lower(), m.group("c").lower(), _on_delete(m.group("tail")))
            if key in seen:
                continue
            seen.add(key)
            out.append({"table": key[0], "column": key[1], "on_delete": key[2], "where": where,
                        "excerpt": text[max(0, m.start() - 40):m.end()].strip()[:220]})
    return out


def created(statements: Iterable[str]) -> List[Tuple[str, str, str]]:
    """(table, column, on_delete) for every REFERENCES a schema statement makes."""
    out = []
    for s in statements or []:
        for m in _REF.finditer(str(s or "")):
            out.append((m.group("t").lower(), m.group("c").lower(), _on_delete(m.group("tail"))))
    return out


def missing(contract: Optional[dict], delivered_statements: Iterable[str] = ()) -> List[str]:
    """One problem per declared foreign key no statement creates (with its ON DELETE action)."""
    if not isinstance(contract, dict):
        return []
    own = [str(s) for s in (contract.get("schema_changes") or []) + (contract.get("schema_rollback") or [])]
    have = created(own) + created(delivered_statements)
    problems = []
    for fk in declared(contract):
        ok = [h for h in have if h[0] == fk["table"] and h[1] == fk["column"]]
        if fk["on_delete"]:
            ok = [h for h in ok if h[2] == fk["on_delete"]]
        if ok:
            continue
        what = f"REFERENCES {fk['table']}({fk['column']})" + (f" ON DELETE {fk['on_delete']}" if fk["on_delete"] else "")
        problems.append(f"{fk['where']} declares a foreign key {what}, but no statement creates it — not this "
                        f"contract's schema_changes and not the delivered schema: “{fk['excerpt']}”. Add the "
                        f"ALTER TABLE … ADD CONSTRAINT … {what} to schema_changes (with its undo in schema_rollback), "
                        f"or reword the rule if the key is not this card's to create")
    return problems


def problems(contract: Optional[dict]) -> List[str]:
    """missing() against the delivered schema of the contract's own project — the form the gates call."""
    if not isinstance(contract, dict) or not declared(contract):
        return []
    key = str(contract.get("ticket") or "").strip().upper()
    return missing(contract, delivered_statements(key) if key else [])


def delivered_statements(issue_key: str, workspace: str = "") -> List[str]:
    """The project's delivered schema as SQL text: its Liquibase changelog on origin/main when it declares
    one, plus the schema_changes of every delivered contract. [] when nothing can be read."""
    out: List[str] = []
    try:
        from core import migrations
        cfg = migrations.declared(issue_key)
        if cfg:
            if not workspace:
                from core.contract_store import writer_workspace
                workspace = writer_workspace(issue_key)
            out += list(migrations.delivered_sql(workspace, cfg))
    except Exception:  # noqa: BLE001
        pass
    try:
        from core.contract_store import delivered_contracts
        for k, c, _at in delivered_contracts(issue_key) or []:
            if isinstance(c, dict) and str(k).upper() != issue_key.upper():
                out += [str(s) for s in c.get("schema_changes") or []]
    except Exception:  # noqa: BLE001
        pass
    return out
