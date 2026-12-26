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


# --- two keys on one column (ONODE-102, 26 Dec 2026) ------------------------------------------
# Postgres holds a row to EVERY foreign key on it. ONODE-102 put pass_cancellations_pass_id_fkey
# (REFERENCES passes) and pass_cancellations_pass_id_quarantine_fkey (REFERENCES passes_quarantine)
# on the same column, meaning "in passes OR in quarantine" — the database read "in BOTH", and every
# normal cancellation on QA answered 500. Gates 1 and 3 approved it; no unit test runs Postgres.
_ADD_FK = re.compile(r"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?(?P<t>[a-z_]\w*)\s+ADD\s+CONSTRAINT\s+(?P<n>[a-z_]\w*)\s+"
                     r"FOREIGN\s+KEY\s*\(\s*(?P<c>[a-z_]\w*)\s*\)\s*REFERENCES\s+(?P<p>[a-z_]\w*)", re.I)
_DROP_C = re.compile(r"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?(?P<t>[a-z_]\w*)\s+DROP\s+CONSTRAINT\s+(?:IF\s+EXISTS\s+)?(?P<n>[a-z_]\w*)", re.I)
_CREATE_T = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?P<t>[a-z_]\w*)\s*\((?P<body>.*)\)", re.I | re.S)
_INLINE_REF = re.compile(r"^\s*(?P<c>[a-z_]\w*)\s+[^,]*?\bREFERENCES\s+(?P<p>[a-z_]\w*)", re.I)
_TABLE_FK = re.compile(r"^\s*(?:CONSTRAINT\s+(?P<n>[a-z_]\w*)\s+)?FOREIGN\s+KEY\s*\(\s*(?P<c>[a-z_]\w*)\s*\)\s*REFERENCES\s+(?P<p>[a-z_]\w*)", re.I)


def _split(text: str) -> List[str]:
    """SQL text → statements; comment lines (Liquibase's --changeset/--rollback included) dropped."""
    body = "\n".join(ln for ln in str(text or "").splitlines() if not ln.lstrip().startswith("--"))
    return [x.strip() for x in body.split(";") if x.strip()]


def _columns(body: str) -> List[str]:
    out, depth, cur = [], 0, ""
    for ch in body:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    return out + [cur]


def _apply(active: dict, stmt: str, mine: bool) -> None:
    """Fold one statement into {(table, column): {constraint: (parent, mine)}}."""
    m = _ADD_FK.search(stmt)
    if m:
        active.setdefault((m["t"].lower(), m["c"].lower()), {})[m["n"].lower()] = (m["p"].lower(), mine)
        return
    m = _DROP_C.search(stmt)
    if m:
        for (t, _c), keys in active.items():
            if t == m["t"].lower():
                keys.pop(m["n"].lower(), None)
        return
    m = _CREATE_T.search(stmt)
    if m:
        t = m["t"].lower()
        if any(tt == t for tt, _ in active) and "IF NOT EXISTS" in stmt.upper():
            return   # the table is already there: CREATE TABLE IF NOT EXISTS changes nothing
        for col in _columns(m["body"]):
            f = _TABLE_FK.match(col) or None
            if f:
                n = (f["n"] or f"{t}_{f['c']}_fkey").lower()
                active.setdefault((t, f["c"].lower()), {})[n] = (f["p"].lower(), mine)
                continue
            r = _INLINE_REF.match(col)
            if r and not col.strip().upper().startswith(("CONSTRAINT", "PRIMARY", "UNIQUE", "CHECK")):
                active.setdefault((t, r["c"].lower()), {})[f"{t}_{r['c']}_fkey".lower()] = (r["p"].lower(), mine)


def conflicting_keys(contract: Optional[dict], delivered_ordered: Iterable[str] = ()) -> List[str]:
    """A column this contract leaves with foreign keys to two or more DIFFERENT tables, where one of the
    keys is this contract's. `delivered_ordered` = the shipped schema as SQL text, in the order it ran."""
    if not isinstance(contract, dict):
        return []
    active: dict = {}
    for text in delivered_ordered or []:
        for st in _split(text):
            _apply(active, st, False)
    for st in contract.get("schema_changes") or []:
        for x in _split(str(st)):
            _apply(active, x, True)
    out = []
    for (t, c), keys in sorted(active.items()):
        parents = sorted({p for p, _m in keys.values()})
        if len(parents) >= 2 and any(m for _p, m in keys.values()):
            named = ", ".join(f"{n} → {p}" for n, (p, _m) in sorted(keys.items()))
            out.append(
                f"{t}.{c} would carry foreign keys to {len(parents)} different tables ({named}). Postgres holds "
                f"every row to EVERY key: a {t} row would have to be in {' AND in '.join(parents)} at once — "
                f"\"in one OR the other\" cannot be two foreign keys (ONODE-102: every normal cancellation then "
                f"answered 500). Use one parent both kinds of row reference (a shared parent table), or a trigger, "
                f"or drop one key — and say which in the rules")
    return out


def delivered_ordered(issue_key: str, workspace: str = "") -> List[str]:
    """The shipped schema in the order it ran: the master changelog's cards on origin/main (this card left
    out) when the project versions its database, else the other delivered contracts' schema_changes by date."""
    key = (issue_key or "").strip().upper()
    try:
        from core import migrations
        cfg = migrations.declared(key)
        if cfg:
            if not workspace:
                from core.contract_store import writer_workspace
                workspace = writer_workspace(key)
            import subprocess, os
            r = subprocess.run(["git", "show", f"origin/main:{cfg['changelog']}"], cwd=workspace, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=30,
                               env=dict(os.environ, MSYS_NO_PATHCONV="1"))
            order = migrations.master_keys(r.stdout if r.returncode == 0 else "")
            return [migrations.delivered_card_text(workspace, cfg, k) for k in order if k != key]
    except Exception:  # noqa: BLE001
        pass
    try:
        from core.contract_store import delivered_contracts
        rows = sorted((at or "", k, c) for k, c, at in delivered_contracts(key) or [] if str(k).upper() != key)
        return [";\n".join(str(s) for s in (c or {}).get("schema_changes") or []) for _at, _k, c in rows]
    except Exception:  # noqa: BLE001
        return []


def problems(contract: Optional[dict]) -> List[str]:
    """missing() against the delivered schema of the contract's own project, and conflicting_keys() —
    the form the gates call."""
    if not isinstance(contract, dict):
        return []
    key = str(contract.get("ticket") or "").strip().upper()
    out = missing(contract, delivered_statements(key) if key else []) if declared(contract) else []
    if any(re.search(r"\bREFERENCES\b", str(s), re.I) for s in contract.get("schema_changes") or []):
        out += conflicting_keys(contract, delivered_ordered(key) if key else [])
    return out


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
