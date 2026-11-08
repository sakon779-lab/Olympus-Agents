"""Blast-radius reporting for artifacts that agents REGENERATE rather than amend.

Every save tool in this pipeline rewrites a whole artifact: `save_test_design` emits the entire
CSV, `save_design_contract` the entire contract. That is the right shape for a model — writing a
whole document is what it is good at — but it means a card meant to ADD one case can silently
rewrite eighteen that were already delivered and green, and nothing says so.

PLRS-22 showed both sides of it in one afternoon. Athena's round-2 CSV rewrote all seven of its
round-1 rows (fine — round 1 was never delivered), and eight of the nine it produced asserted a
value that contradicted the contract. Neither fact was visible in any output; the save just said
"Saved (9 test cases)". PLRS-62 then had to be done by hand precisely to avoid regenerating
eighteen delivered rows to add five.

This module does not block anything — it makes the change visible. These artifacts are all keyed
collections (a CSV row has a CaseID, a contract has top-level keys), so "what actually changed" is
a set comparison, not a judgement.
"""
import json


def diff_by_key(old: dict, new: dict) -> dict:
    """Compare two {key: value} snapshots. Returns {added, modified, removed} key lists."""
    old = old or {}
    new = new or {}
    old_keys, new_keys = set(old), set(new)
    modified = sorted(k for k in old_keys & new_keys if _canon(old[k]) != _canon(new[k]))
    return {"added": sorted(new_keys - old_keys),
            "removed": sorted(old_keys - new_keys),
            "modified": modified}


def _canon(value) -> str:
    """Order-insensitive text form, so a re-serialised dict is not reported as a change."""
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)


def rows_by_case_id(rows) -> dict:
    """A CSV snapshot keyed by CaseID (rows without one are keyed by position)."""
    out = {}
    for i, row in enumerate(rows or [], start=1):
        if not isinstance(row, dict):
            continue
        key = str(row.get("CaseID") or "").strip() or f"row {i}"
        out[key] = {k: str(v) for k, v in row.items() if k != "CaseID"}
    return out


def read_csv_rows(path: str) -> list:
    """Rows of a CSV on disk, or [] when it isn't there / can't be read."""
    import csv
    import os
    if not path or not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))
    except (OSError, UnicodeDecodeError):
        return []


def delivered_rows(workspace: str, rel_path: str) -> tuple:
    """(rows, baseline_found) for the version of `rel_path` on origin/main.

    "Delivered" cannot mean "the file on disk". A round-2 retry legitimately rewrites its own
    round-1 draft, and that draft is sitting right there in the workspace — gating against it
    would refuse every retry the pipeline is designed to allow. What is on origin/main is what
    passed review and merged, so it is the only honest baseline for "work that already exists".

    Returns baseline_found=False when git cannot answer (no remote, new file, detached repo).
    Callers must fail OPEN on that: broken infrastructure is not evidence of a violation.
    """
    import csv
    import io as _io

    try:
        from core.tools.git_ops import run_git_cmd
        out = run_git_cmd(f"git show origin/main:{rel_path}", cwd=workspace)
    except Exception:
        return [], False
    # run_git_cmd reports failures as text rather than raising, so a missing path comes back as
    # an error message that would parse as one nonsense CSV row. Anything that is not a real CSV
    # header means "no baseline", not "an empty baseline".
    # These CSVs are written with a BOM (Excel reads them). `git show` hands it back as a leading
    # ﻿, which DictReader folds into the FIRST column name — 'CaseID' becomes '﻿CaseID',
    # every row loses its key, and the comparison falls back to positional keys. Every row then
    # looks removed-and-re-added. Reading the file from disk hides this because that path uses
    # utf-8-sig; the two sides have to be normalised the same way or the gate rejects honest work.
    out = out.lstrip("﻿")
    if not out or "fatal:" in out[:200] or "CaseID" not in out[:400]:
        return [], False
    try:
        return list(csv.DictReader(_io.StringIO(out))), True
    except (csv.Error, UnicodeDecodeError):
        return [], False


def delta_errors(validate, baseline, current, always=()) -> list:
    """What a validator says about `current` that it did not already say about `baseline` — the
    one way an amendment is judged: a legacy file's old findings are the file's, the new ones are
    the amendment's. ONODE-29 (7 Nov 2026): judged whole, a cross-card file refused the round on
    23 untouched rows; judged by its changed rows alone, the file-level coverage check saw a
    two-row file. `baseline` may be None (nothing delivered): everything is new.

    `always` = CaseIDs the card DECLARES it changes (`modifies.cases`): an error naming one of them
    is never excused as the file's. ONODE-35 r4 (8 Nov 2026): the revision declared TC-001/TC-002
    because their obligations moved to unit; left untouched, their new Covers error was "already in
    the delivered file" under the new contract, and the save let them through."""
    now = list(validate(current) or [])
    if baseline is None:
        return now
    before = set(validate(baseline) or [])
    keep = {str(a).strip().upper() for a in (always or []) if str(a).strip()}

    def declared(e):
        up = str(e).upper()
        return any(f"[{k}]" in up or f"{k} " in up or f"{k}:" in up for k in keep)
    return [e for e in now if e not in before or declared(e)]


def check_amend_scope(d: dict, allowed) -> list:
    """Entries this save changed or dropped that the card never declared. [] = in scope.

    Additions are always fine — a card that only adds cannot break delivered work. What costs
    green work is a regenerate that quietly rewrites or drops rows nobody asked it to touch:
    PLRS-62 had to be done by hand precisely to avoid regenerating eighteen delivered rows in
    order to add five.
    """
    allowed = {str(a).strip() for a in (allowed or []) if str(a).strip()}
    problems = []
    for key in d.get("modified", []):
        if key not in allowed:
            problems.append(f"{key} was CHANGED but is not in the card's `modifies.cases`")
    for key in d.get("removed", []):
        if key not in allowed:
            problems.append(f"{key} was REMOVED but is not in the card's `modifies.cases`")
    return problems


def format_diff(label: str, d: dict, baseline_existed: bool = True) -> str:
    """One line naming the blast radius, or "" when there is nothing to compare against.

    Modified and removed are spelled out with their keys: those are the two that cost green work,
    and a count alone ("7 modified") does not tell you whether to go and look.
    """
    if not baseline_existed:
        return f"   {label}: new — no previous version to compare against."
    added, modified, removed = d["added"], d["modified"], d["removed"]
    if not (added or modified or removed):
        return f"   {label}: unchanged."
    parts = [f"+{len(added)} added"]
    parts.append(f"{len(modified)} modified" + (f" ({', '.join(modified[:6])})" if modified else ""))
    parts.append(f"{len(removed)} removed" + (f" ({', '.join(removed[:6])})" if removed else ""))
    line = f"   {label}: " + " · ".join(parts)
    if modified or removed:
        line += ("\n   ⚠️ Work that already existed changed. If this card was only meant to ADD, "
                 "re-check those entries before delivering.")
    return line
