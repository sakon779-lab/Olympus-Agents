# -*- coding: utf-8 -*-
"""A foreign key a card adds meets every place the project's code deletes the parent row.

ONODE-72 (19 Nov 2026): the contract created `pass_cancellations (pass_id … REFERENCES passes(id))`
with no ON DELETE, and in the same contract wrote "the quarantine script (ONODE-17) must keep working —
pass_cancellations must not block moving a row out of passes". The script ends with
`DELETE FROM passes WHERE length(btrim(txn_id)) = 0`; once a legacy pass has been cancelled, that DELETE
fails on the foreign key (proven on the QA database in a rolled-back transaction). Every gate was green
— 409/409, red team 0 findings — because no test ever cancelled a legacy pass and then quarantined it.

The check is mechanical: for each foreign key THIS contract's `schema_changes` adds without an
ON DELETE clause, look on origin/main for source (not tests, not the changelog) that runs
`DELETE FROM <parent>`. Each such place is a problem unless the contract says what happens there:
an ON DELETE clause, or an obligation (business_rules / edge_cases / error_contract) that names
the deleting file and the child table.

No LLM. Reads git only (origin/main of the card's clone); "could not look" is never a pass or a refusal.
"""
import json
import os
import re
import subprocess

_CREATE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?\"?(\w+)\"?\s*\((.*)\)", re.I | re.S)
_ALTER = re.compile(r"ALTER\s+TABLE\s+(?:ONLY\s+)?(?:IF\s+EXISTS\s+)?\"?(\w+)\"?\s+(.*)", re.I | re.S)
_REF = re.compile(r"REFERENCES\s+\"?(\w+)\"?\s*(?:\([^)]*\))?((?:\s+(?:ON\s+(?:DELETE|UPDATE)\s+(?:CASCADE|RESTRICT|"
                  r"NO\s+ACTION|SET\s+NULL|SET\s+DEFAULT)|MATCH\s+\w+|DEFERRABLE|NOT\s+DEFERRABLE|INITIALLY\s+\w+))*)",
                  re.I)
_SKIP_PATH = re.compile(r"(^|/)(tests?|__tests__|spec|db/changelog|migrations|docs?|\.olympus)(/|$)|\.(test|spec)\.\w+$",
                        re.I)
# code that RUNS: a contract, a runbook, a CSV or a markdown page that quotes a DELETE runs nothing
_CODE_EXT = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".py", ".go", ".java", ".kt", ".rb", ".cs", ".php", ".rs",
             ".scala", ".swift", ".dart")
_COMMENT = re.compile(r"^\s*(\*|/\*|//|#|--)")


def new_foreign_keys(schema_changes) -> list:
    """[(child, parent, has_on_delete)] for each REFERENCES a statement of the contract adds."""
    out = []
    for stmt in schema_changes or []:
        s = str(stmt or "")
        m = _CREATE.search(s) or _ALTER.search(s)
        if not m:
            continue
        child = m.group(1).lower()
        for r in _REF.finditer(m.group(2)):
            out.append((child, r.group(1).lower(), bool(re.search(r"ON\s+DELETE", r.group(2) or "", re.I))))
    return out


def parent_deletes(workspace: str, table: str):
    """[(path, line, text)] — source on origin/main that runs DELETE FROM <table>; None = could not look."""
    if not workspace or not os.path.isdir(os.path.join(workspace, ".git")):
        return None
    try:
        r = subprocess.run(["git", "-C", workspace, "grep", "-n", "-I", "-i", "-E",
                            rf"DELETE\s+FROM\s+\"?{re.escape(table)}\"?([^A-Za-z0-9_]|$)", "origin/main", "--"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except Exception:  # noqa: BLE001
        return None
    if r.returncode not in (0, 1):
        return None
    out = []
    for line in r.stdout.splitlines():
        parts = line.split(":", 3)          # origin/main:path:line:text
        if (len(parts) < 4 or _SKIP_PATH.search(parts[1]) or not parts[1].lower().endswith(_CODE_EXT)
                or _COMMENT.match(parts[3])):
            continue
        out.append((parts[1], int(parts[2]) if parts[2].isdigit() else 0, parts[3].strip()[:160]))
    return out


def _obligation_text(contract: dict) -> str:
    parts = []
    for k in ("business_rules", "edge_cases", "error_contract"):
        v = contract.get(k)
        parts.append(json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v)
    return " ".join(parts).lower()


def problems(contract: dict, deletes_of) -> list:
    """Refusal lines for `contract`. `deletes_of(table)` = parent_deletes bound to a clone."""
    if not isinstance(contract, dict):
        return []
    said = _obligation_text(contract)
    out = []
    for child, parent, on_delete in new_foreign_keys(contract.get("schema_changes")):
        if on_delete or child == parent:
            continue
        sites = deletes_of(parent)
        if not sites:                       # None (could not look) or [] (nothing deletes it)
            continue
        by_file = {}
        for path, line, text in sites:
            if not (os.path.basename(path).lower() in said and child in said):
                by_file.setdefault(path, []).append((line, text))
        for path, hits in by_file.items():
            where = ", ".join(str(ln) for ln, _ in hits)
            out.append(
                f"schema_changes adds {child} → REFERENCES {parent} with no ON DELETE, and {path} (line {where}) "
                f"on origin/main runs `{hits[0][1]}` — once a {child} row points at a {parent} row, that DELETE fails on "
                f"the foreign key. Say what happens to the {child} row there: an ON DELETE clause "
                f"(CASCADE / SET NULL on a nullable column / …), no foreign key at all, or the code moves or "
                f"deletes the {child} row first — then an obligation must say so, naming "
                f"{os.path.basename(path)} and {child}.")
    return out
