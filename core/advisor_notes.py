# -*- coding: utf-8 -*-
"""Gate 2's advisor is heard by the test designer — and every note it makes is kept and scored.

Gate 2 has a machine half (the row validators, the Covers rules, the amend scope: it REFUSES) and
an LLM half that reads each row against the obligation it cites and notes a row that contradicts
it. The notes were only logged. ONODE-66 (16 Nov 2026): the advisor said "TC-006 expects the
catch-all's body on a route that keeps its own 404"; nobody was told; a whole QA round then found
the same thing, disputed the row, and the test designer fixed it.

The user's decision (18 Nov 2026): a note goes to the test designer — and when a note is WRONG,
that is a defect of the advisor to be fixed where it is, so every note is recorded with what became
of the row it named.

  * `row_notes`   — only notes that name a row of the reviewed CSV travel (the rest is noise by
                    construction: nobody can act on a note with no row).
  * `task_text`   — what the designer is told: gate 2 APPROVED, these rows are questioned; fix the
                    row, or keep it and say which words of the contract make it right.
  * `checked_exit`— her honest finish when every note is answered and nothing changes: the summary
                    names every questioned row. No PR is expected.
  * `record` / `settle` / `report` — logs/lessons/advisor_notes.jsonl: each note with a fingerprint
                    of its row, then whether the row CHANGED (the note was taken) or was KEPT (read
                    these: a kept row is either a wrong note or a stubborn designer).

No LLM here, no network.
"""
import csv
import hashlib
import json
import os
import re
import time
import uuid

MARK = "GATE 2 ADVISOR NOTES"
CHECKED = "ADVISOR NOTES CHECKED"
_CASE = re.compile(r"\bTC-\d{3,}\b")
# words that say the note was RIGHT (or the fix could not be saved) — not "the row stands"
_ADMITS = re.compile(r"\bBLOCKED\b|note (?:was|is) right|notes? (?:were|are) right|(?:was|were) corrected"
                     r"|\bremains? unsaved\b", re.IGNORECASE)


def row_notes(gaps, rows) -> list:
    """The advisor's notes that name a row of THIS CSV (a CaseID the reviewed rows have)."""
    have = {str(r.get("CaseID") or "").strip().upper() for r in rows or []}
    out = []
    for g in gaps or []:
        text = " ".join(str(g).split())
        if text and any(c.upper() in have for c in _CASE.findall(text)):
            out.append(text[:700])
    return out


def noted_cases(text, known=None) -> list:
    """CaseIDs named in notes / a task text, in order, without repeats."""
    seen = []
    for c in _CASE.findall(str(text or "")):
        c = c.upper()
        if c not in seen and (known is None or c in known):
            seen.append(c)
    return seen


def task_text(notes) -> str:
    """The paragraph the designer's task carries for an advisor round."""
    lines = "\n".join(f"  - {n}" for n in notes or [])
    return (f"\n\n{MARK} — your test design PASSED gate 2 (every machine check). The reviewer's second "
            f"reader questions these rows: each seems to expect something the obligation it cites does not say.\n"
            f"{lines}\n"
            f"For EACH row named above: read the obligation in the contract again and re-derive the "
            f"expectation (run its rules_code where a value is computed). Then either\n"
            f"  (a) the note is right — fix that row: save_test_design with ONLY the corrected row(s), commit, "
            f"push (the open PR updates); or\n"
            f"  (b) the row is right — change nothing. Finish with task_complete and a summary that starts "
            f"\"{CHECKED}:\" and, for every CaseID above, quotes the contract's words that make the row "
            f"correct. No save and no PR are expected for (b).\n"
            f"Touch no other row. A note can be wrong; the contract decides, not the note.")


def notes_block(task) -> str:
    """The advisor block of a task text ('' when the round is not an advisor round)."""
    text = str(task or "")
    return text[text.index(MARK):] if MARK in text else ""


def checked_exit(task, summary) -> tuple:
    """(ok, why) — may a round finish 'ADVISOR NOTES CHECKED' with no save? Only an advisor round,
    and only when the summary names every row the notes questioned."""
    block = notes_block(task)
    if not block or CHECKED.lower() not in str(summary or "").lower():
        return False, ""
    # (b) is for rows that are RIGHT as they stand. ONODE-106 (29 Dec 2026): Athena answered
    # "ADVISOR NOTES CHECKED: the note was right … BLOCKED on saving TC-017 … no commit" and this
    # read it as "every questioned row kept" — two impossible rows went to QA main (OLY-55).
    if _ADMITS.search(str(summary)):
        return False, (f"\"{CHECKED}\" is the answer for rows that are right as they stand. Your summary "
                       f"says a note is right, a row was corrected, or the save was blocked — the CSV on "
                       f"the branch still carries the questioned row(s). Fix them with save_test_design "
                       f"(only the corrected rows), commit and push; if the save refuses the right row, "
                       f"end 'BLOCKED: …' naming the rule that refused it, without \"{CHECKED}\".")
    asked = noted_cases(block.split("For EACH row named above")[0])
    missing = [c for c in asked if c.upper() not in str(summary).upper()]
    if missing:
        return False, (f"\"{CHECKED}\" must answer every questioned row: your summary does not name "
                       f"{', '.join(missing)}. For each, quote the contract's words that make the row correct — "
                       f"or fix the row with save_test_design.")
    return True, ""


# ── the record ────────────────────────────────────────────────────────────────────────────────

def _path() -> str:
    d = os.getenv("LESSONS_DIR") or os.path.join("logs", "lessons")
    return os.path.join(d, "advisor_notes.jsonl")


def row_prints(csv_path: str) -> dict:
    """{CaseID: fingerprint of the whole row} for a test-design CSV ({} when it cannot be read)."""
    try:
        with open(csv_path, encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
    except (OSError, csv.Error, UnicodeDecodeError):
        return {}
    out = {}
    for r in rows:
        cid = str(r.get("CaseID") or "").strip().upper()
        if cid:
            body = "\x1f".join(f"{k}={str(v or '').strip()}" for k, v in sorted(r.items()) if k)
            out[cid] = hashlib.sha1(body.encode("utf-8")).hexdigest()[:16]
    return out


def _append(row: dict) -> None:
    try:
        path = _path()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _rows() -> list:
    try:
        with open(_path(), encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]
    except (OSError, ValueError):
        return []


def record(card: str, notes, csv_path: str) -> int:
    """Keep each note with the fingerprint of the row it names, as the row stood when noted."""
    prints = row_prints(csv_path)
    n = 0
    for note in notes or []:
        for case in noted_cases(note, set(prints) or None):
            _append({"id": uuid.uuid4().hex[:12], "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": "note",
                     "card": str(card).upper(),
                     "case": case, "note": note, "row": prints.get(case, "")})
            n += 1
    return n


def settle(card: str, csv_path: str) -> list:
    """Say what became of every note of `card` not yet settled: its row CHANGED, was KEPT, or is GONE.
    Called when the design next passes gate 2. → [(case, outcome)]"""
    card = str(card).upper()
    rows = [r for r in _rows() if r.get("card") == card]
    settled = {r.get("noted") for r in rows if r.get("kind") == "outcome"}
    prints = row_prints(csv_path)
    out = []
    for r in rows:
        if r.get("kind") != "note" or r.get("id") in settled:
            continue
        case = r.get("case")
        outcome = "gone" if case not in prints else ("kept" if prints[case] == r.get("row") else "changed")
        _append({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": "outcome", "card": card, "case": case,
                 "noted": r.get("id"), "outcome": outcome})
        out.append((case, outcome))
    return out


def report(project: str = "") -> str:
    """How the advisor is doing: notes taken (row changed / retired) against notes the designer
    answered by keeping the row — each kept note printed, because that is the list to read."""
    rows = [r for r in _rows() if not project or str(r.get("card", "")).startswith(project.upper() + "-")]
    notes = [r for r in rows if r.get("kind") == "note"]
    outcome = {r.get("noted"): r.get("outcome") for r in rows if r.get("kind") == "outcome"}
    taken = kept = waiting = 0
    kept_lines = []
    for n in notes:
        o = outcome.get(n.get("id"))
        if o in ("changed", "gone"):
            taken += 1
        elif o == "kept":
            kept += 1
            kept_lines.append(f"  {n.get('ts')}  {n.get('card')} {n.get('case')} — {str(n.get('note'))[:300]}")
        else:
            waiting += 1
    head = (f"gate 2 advisor: {len(notes)} note(s) on rows · {taken} taken (the row changed or was retired) · "
            f"{kept} kept as it was · {waiting} not settled yet")
    if not kept_lines:
        return head
    return head + ("\nKEPT — read these: each is a wrong note (fix the advisor: agents/themis/skills/30-test-review.md "
                   "or its context) or a row that is wrong and was defended:\n") + "\n".join(kept_lines)


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    print(report(sys.argv[1] if len(sys.argv) > 1 else ""))
