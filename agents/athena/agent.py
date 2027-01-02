import sys
import json
import logging
import re
from core.ticket_key import TICKET_KEY
import os
import ast
import csv
import io
import uuid
from datetime import datetime
from typing import Dict, Any, List
import core.network_fix

# ✅ Core Configuration & LLM
from core.config import settings
from core.progress import RepeatedCallGuard
from core.tool_result import is_success_output
from core.llm_client import query_qwen_with_retry, LLMQueryError
from core.utils import DualLogger, agent_log_path
from core.parser import extract_all_jsons as _extract_all_jsons, sanitize_json_input

# ✅ Core Tools
from core.tools.jira_ops import get_jira_issue
from core.tools.file_ops import read_file, list_files
from core.tools.git_ops import git_setup_workspace, git_commit, git_push, create_pr, git_pull, git_refresh_auth

# Logging Setup
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - [Athena] %(message)s')
logger = logging.getLogger("Athena")


# ==============================================================================
# 🛠️ AGENT SPECIFIC TOOLS
# ==============================================================================

CSV_COLUMNS = ["CaseID", "TestType", "Description", "PreRequisites",
               "Steps", "ExpectedResult", "Post-Assertions", "Teardown", "Covers"]
# `Covers` = the contract obligation ids a row proves (core/test_obligations). Optional in the
# row shape — a card with no contract has nothing to cite — and judged by _validate_covers.
OPTIONAL_COLUMNS = {"Covers"}
VALID_TEST_TYPES = {"Positive", "Negative"}


def _normalize_cell(value) -> str:
    """Flatten a row field to single-line cell text. Lists join with ' | ' (multi-step)."""
    if isinstance(value, (list, tuple)):
        return " | ".join(_normalize_cell(v) for v in value)
    text = str(value if value is not None else "").strip()
    return " | ".join(part.strip() for part in text.splitlines() if part.strip())


def _parse_rows(text: str):
    """Parse text as a JSON (or Python-literal) array of test-case dicts.
    Returns (rows, error): rows=None means 'not an array — try legacy CSV path'."""
    cleaned = re.sub(r"^```(?:json)?\s*", "", text.strip())
    cleaned = re.sub(r"```$", "", cleaned).strip()
    if not cleaned.startswith("["):
        return None, None
    for parse in (json.loads, ast.literal_eval):
        try:
            data = parse(cleaned)
            if isinstance(data, list):
                return data, None
        except Exception:
            continue
    return None, ("Test case JSON array could not be parsed. "
                  "Check for trailing commas, unescaped double quotes inside strings, "
                  "or a missing closing bracket, then resend the FULL array.")


_ABS_TS_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
# วันเปล่าๆ ในฟิลด์ text (PLRS-25 date='2023-10-01' ตายตัวใน Steps) — ควรใช้ <today>
_ABS_DATE_RE = re.compile(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b")
_REL_TT_RE = re.compile(r"\bat\s+(?:time\s+)?NOW\s*\(", re.IGNORECASE)
# An opening tag that carries at least one attribute — `<select name="x">`, `<option value="1">`.
# A bare `<div>` or a closing `</div>` is harmless as a token; it is the ATTRIBUTES that make an
# exact match a hostage to whatever classes the template author adds later.
_OPEN_TAG_RE = re.compile(r"<[a-zA-Z][a-zA-Z0-9]*\s+[^<>]*?=[^<>]*?>")
# The third ExpectedResult form: a database rule refusing a direct write (see
# _validate_constraint_rows) — "SQL rejected by constraint 'passes_txn_id_not_blank'".
_SQL_REJECTED_RE = re.compile(r"SQL rejected by constraint '([A-Za-z_]\w*)'", re.IGNORECASE)
# The fourth form (OLY-55): a direct write the database TAKES — "SQL accepted" — whose
# Post-Assertions read back what it did (a trigger's row, a cascade's removal).
_SQL_ACCEPTED_RE = re.compile(r"^\s*SQL accepted\s*$", re.IGNORECASE)
_POST_CHECK_RE = re.compile(r"Execute SQL:?\s*SELECT\b.*?->\s*Expected", re.IGNORECASE | re.DOTALL)
# The mobile form: what the person sees on the device — "Screen shows ['4500 THB', 'Car']".
_SCREEN_SHOWS_RE = re.compile(r"Screen shows\s*\[", re.IGNORECASE)
# The layout form: a page at ONE screen size, measured by a browser — see core/layout_checks.py
from core import layout_checks as _layout  # noqa: E402
_HTTP_CALL_RE = re.compile(r"\b(?:GET|POST|PUT|PATCH|DELETE)\s+/|\bcall\b", re.IGNORECASE)


def _is_direct_sql(steps) -> bool:
    """Steps that are ONLY a database statement — no HTTP call anywhere (PLRS-87's Steps start
    with a SELECT to find an id and THEN call the API; that is an API row)."""
    return (isinstance(steps, str) and steps.lstrip().lower().startswith("execute sql")
            and not _HTTP_CALL_RE.search(steps))
_SERIAL_ID_RE = re.compile(r"'(?:id|\w+_id)'\s*:\s*\d+")  # 'id'/'*_id' เท่านั้น — กัน false-positive คีย์อย่าง 'paid'
# SQL ที่หลุดไปอยู่ใน query string ของ Steps (?from=NOW()&to=NOW()+INTERVAL '1 hour') — PLRS-24
_SQL_IN_URL_RE = re.compile(r"[?&][\w\[\]]+=[^&\s]*(?:NOW\s*\(\s*\)|INTERVAL\s*'|CURRENT_(?:DATE|TIMESTAMP))",
                            re.IGNORECASE)


# A run of these is UTF-8 bytes that were decoded as latin-1/cp1252 somewhere upstream: 'แผนที่'
# arrives as 'à¹\x81à¸œà¸™à¸—à¸µà¹ˆ'. Every Thai character mangles into this range, so two in a row
# is conclusive — while a lone 'à' or 'Â' can appear in legitimate French or a © sign.
_MOJIBAKE_RE = re.compile(
    "[ÃÂà¸¹][-¿–¿]"
    "[ÃÂà¸¹][-¿–¿]"
    # 'Â' + a Latin-1 symbol is the two-character form: '©' mangles to 'Â©', '°' to 'Â°'.
    # It is short enough to miss the run above, and it is how PLRS-82's OpenStreetMap
    # attribution shipped -- asserting 'Â© OpenStreetMap' against a page that renders '©'.
    "|Â[ -¿]")


def _check_mojibake(rows: list) -> list:
    """Reject double-encoded text before it is written.

    PLRS-82's CSV shipped with every Thai string mangled — 'HTML contains ['à¹\x81à¸œà¸™à¸—à¸µà¹ˆ']'
    where the page says 'แผนที่'. It went unnoticed for days because the .robot was written
    correctly, the suite is green, and nothing reads the CSV again after Artemis. The CSV is the
    specification every later gate is checked against, so a corrupted one quietly weakens every
    check that cites it, without ever turning anything red.
    """
    problems = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        case_id = _normalize_cell(row.get("CaseID")) or "?"
        for col, value in row.items():
            text = _normalize_cell(value)
            if text and _MOJIBAKE_RE.search(text):
                sample = _MOJIBAKE_RE.search(text).group(0)
                problems.append(
                    f"[{case_id}] {col} contains double-encoded text (found {sample!r}). "
                    f"The source text was read as latin-1 instead of UTF-8 somewhere — write the "
                    f"Thai characters directly (แผนที่), never their mangled form.")
                break  # one report per row is enough to make the point
    return problems


def _validate_rows(rows: list) -> list:
    """Validate structured test-case rows. Returns list of error strings (empty = OK)."""
    errors = []
    if not rows:
        return ["Test case list is empty — provide a JSON array of test case objects."]

    errors += _check_mojibake(rows)

    seen_ids = set()
    for i, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            errors.append(f"[row {i}] Not a JSON object — each test case must be an object with the fields {CSV_COLUMNS}.")
            continue

        case_id = _normalize_cell(row.get("CaseID")) or f"row {i}"

        unknown = set(row) - set(CSV_COLUMNS)
        if unknown:
            errors.append(f"[{case_id}] Unknown fields: {sorted(unknown)}. Allowed fields: {CSV_COLUMNS}")

        missing = [c for c in CSV_COLUMNS
                   if c not in OPTIONAL_COLUMNS and not _normalize_cell(row.get(c))]
        if missing:
            errors.append(f"[{case_id}] Missing/empty fields: {missing}")
            continue

        test_type = _normalize_cell(row.get("TestType"))
        if test_type not in VALID_TEST_TYPES:
            errors.append(f"[{case_id}] TestType='{test_type}' is invalid. Must be 'Positive' or 'Negative'.")

        expected = _normalize_cell(row.get("ExpectedResult"))
        # A [WEB] card's endpoints answer a rendered page / htmx fragment, so it asserts
        # `HTML contains [...]` — there is no JSON body to index (PLRS-47).
        is_html = "HTML contains" in expected
        is_sql = _SQL_REJECTED_RE.search(expected)
        steps_text = _normalize_cell(row.get("Steps"))
        steps_text = steps_text if isinstance(steps_text, str) else ""
        # a row whose Steps are a direct SQL write makes no HTTP call, so there is no JSON to
        # contain. ONODE-12 TC-014 got past this check for three rounds by writing "JSON contains
        # {...} is NOT expected here" into its prose — the words were present, the meaning absent.
        # …and a direct write the database ACCEPTS is the fourth form (OLY-55, 29 Dec 2026):
        # ONODE-106's rule is a trigger that writes pass_registry when a row of passes changes. The
        # only form a direct write had was "refused by constraint", so its rows expected a DELETE
        # the database accepts to be refused — impossible rows, merged to QA main.
        is_accepted = bool(_SQL_ACCEPTED_RE.search(expected))
        if is_sql and is_accepted:
            errors.append(f"[{case_id}] ExpectedResult says both 'SQL rejected by constraint' and "
                          f"'SQL accepted' — a write is one or the other. Split it into two rows.")
        if _is_direct_sql(steps_text) and not is_sql and not is_accepted:
            errors.append(f"[{case_id}] Steps are a direct 'Execute SQL' write — there is no HTTP "
                          f"response, so the ExpectedResult is exactly \"SQL rejected by constraint "
                          f"'<name>'\" (a database rule refuses it, with the constraint the contract "
                          f"declares in schema_changes) or exactly \"SQL accepted\" (the database "
                          f"takes it — a trigger, a default, a cascade — and Post-Assertions prove "
                          f"what it did). Got: '{expected[:80]}'")
        if (is_sql or is_accepted) and "execute sql" not in steps_text.lower():
            errors.append(f"[{case_id}] ExpectedResult is a database outcome but the Steps are not "
                          f"an 'Execute SQL: …' statement — the row must run the write itself, "
                          f"directly against the database.")
        if is_accepted and not _POST_CHECK_RE.search(_normalize_cell(row.get("Post-Assertions")) or ""):
            errors.append(f"[{case_id}] 'SQL accepted' proves nothing by itself — Post-Assertions "
                          f"must read back what the write did: 'Execute SQL: SELECT … -> Expected: …' "
                          f"(the row a trigger wrote, the row a cascade removed).")
        # a mobile app card's row asserts what the person SEES on the device (Maestro drives it)
        is_screen = bool(_SCREEN_SHOWS_RE.search(expected))
        # what a page LOOKS like at one screen size (DECO-86, 2 Jan 2027): Layout [...]
        is_layout = _layout.is_layout(expected)
        if ("JSON contains" not in expected and not is_html and not is_sql and not is_screen
                and not is_accepted and not is_layout and not _is_direct_sql(steps_text)):
            errors.append(f"[{case_id}] ExpectedResult missing 'JSON contains {{...}}' "
                          f"(or 'HTML contains [...]' for a /web/* card, \"Screen shows ['...']\" "
                          f"for a mobile app card, \"Layout ['no horizontal scroll', …]\" for how a "
                          f"page looks at one screen size, or \"SQL rejected by constraint '<name>'\" "
                          f"for a database rule the contract declares in schema_changes). "
                          f"Got: '{expected[:80]}'")

        # A FULL OPENING TAG IS NOT AN ANCHOR. PLRS-104 asserted '<select name="vehicle_id">' and
        # the page renders '<select name="vehicle_id" class="select select-bordered" disabled>' —
        # the row can never pass, and nothing about class or attribute order was ever the card's
        # business. Whole elements with their inner text ('<option value="…">กข1234</option>') fail
        # the same way the moment Jinja puts a newline inside the tag. Anchor on the smallest token
        # that identifies the element and let the template author own the rest.
        if is_html:
            for tag in _OPEN_TAG_RE.findall(expected):
                errors.append(
                    f"[{case_id}] ExpectedResult anchors on a full HTML tag: {tag[:70]}. "
                    f"Attribute order, classes and extra attributes belong to whoever writes the "
                    f"template, so an exact-tag match is a test of formatting, not behaviour, and "
                    f"breaks on the first class added. Assert the smallest distinguishing token "
                    f"instead — 'name=\"vehicle_id\"' rather than '<select name=\"vehicle_id\">', "
                    f"and the option's TEXT rather than the whole <option> element.")

        # TESTTYPE ↔ EXPECTED consistency (เคยหลุด: คาด 200 แต่ติดป้าย Negative)
        has_2xx = bool(re.search(r"HTTP 2\d\d", expected))
        has_err = bool(re.search(r"HTTP [45]\d\d", expected))
        # …except on a web card, where a REJECTED action still answers 200: htmx renders the
        # error message into the fragment instead of failing the request. 'Negative + 200' is
        # the correct shape there, so judge it by the asserted text, not the status code.
        if test_type == "Negative" and has_2xx and not has_err and not is_html:
            errors.append(f"[{case_id}] TestType='Negative' but ExpectedResult is a success (2xx). "
                          f"Per TESTTYPE RULE it must be 'Positive' — and Description must not say 'returns error'.")
        elif test_type == "Positive" and has_err and not has_2xx:
            errors.append(f"[{case_id}] TestType='Positive' but ExpectedResult is an error (4xx/5xx). "
                          f"Per TESTTYPE RULE it must be 'Negative'.")

        # ABSOLUTE TIMESTAMPS (เคยหลุด PLRS-14: seed start_time='2023-10-05T14:48:00Z' → เทสรันปี
        # ไหนก็ตกนอก grace window เสมอ; Steps สั่ง "call at <เวลา>" ซึ่งเทสทำไม่ได้)
        for field, advice in (
            ("PreRequisites", "seed time columns RELATIVE to execution time, e.g. "
                              "NOW() + INTERVAL '30 minutes' — an absolute date is already outside "
                              "any time window by the time the test runs"),
            ("Steps", "a test CANNOT control the clock — remove 'at <timestamp>' and move the "
                      "timing into the seed via NOW() +/- INTERVAL instead"),
        ):
            if _ABS_TS_RE.search(_normalize_cell(row.get(field)) or ""):
                errors.append(f"[{case_id}] {field} contains an ABSOLUTE timestamp: {advice}.")
        # เคยหลุด PLRS-18: Steps สั่ง "call at time NOW() + INTERVAL '11 minutes'" — time-travel
        # แบบ relative ที่ regex วันที่ absolute มองไม่เห็น
        if _REL_TT_RE.search(_normalize_cell(row.get("Steps")) or ""):
            errors.append(
                f"[{case_id}] Steps instruct calling 'at (time) NOW() +/- INTERVAL' — a test "
                f"CANNOT move the clock forward. Put the offset in the SEED instead: shift the "
                f"row's time column (e.g. end_time = NOW() - INTERVAL '11 minutes') and call the "
                f"API immediately.")
        # PLRS-24: หนี abs-timestamp gate ด้วยการยัด SQL ลง query string
        # (?from=NOW()&to=NOW()+INTERVAL '1 hour') — เกตเก่ามองไม่เห็นเพราะไม่ใช่วันที่ absolute
        # แต่ API รับ ISO-8601 → 400 ทุกเคส. SQL อยู่ได้แค่ใน PreRequisites/Teardown ไม่ใช่ใน URL.
        steps_cell = _normalize_cell(row.get("Steps")) or ""
        if _SQL_IN_URL_RE.search(steps_cell):
            errors.append(
                f"[{case_id}] Steps put SQL into the URL "
                f"({_SQL_IN_URL_RE.search(steps_cell).group(0)}) — a query param is sent over HTTP, "
                f"not to Postgres, so the endpoint gets a garbage string and 400s. Write the window "
                f"with the RELATIVE PLACEHOLDERS instead: "
                f"?from=<now_minus_60m>&to=<now> (also <now_plus_Nm>), which Artemis materializes to "
                f"ISO-8601 UTC at run time. NOW()/INTERVAL belong in PreRequisites SQL only.")
        # PLRS-25: date param เป็นวันเปล่าตายตัว ('2023-10-01') — เทสรันวันไหนก็ query
        # วันที่ไม่มีของ. ใช้ placeholder <today> / <today_minus_Nd> / <today_plus_Nd>
        # ที่ Artemis materialize เป็น YYYY-MM-DD วันรันจริง (คู่กับ <now> ของ PLRS-24)
        for f in ("Steps", "ExpectedResult", "Post-Assertions"):
            cell = _normalize_cell(row.get(f)) or ""
            # skip PreRequisites/Teardown — SQL เขียนวันประกอบเข้ากับ NOW() legit
            if _ABS_DATE_RE.search(cell) and not _ABS_TS_RE.search(cell):
                d = _ABS_DATE_RE.search(cell).group(0)
                errors.append(
                    f"[{case_id}] {f} hardcodes the date {d!r} — a test cannot control the wall "
                    f"clock, so a report endpoint queried with this literal will look at a day "
                    f"with zero rows the moment run time isn't {d}. Use the RELATIVE PLACEHOLDERS "
                    f"instead: <today> / <today_minus_Nd> / <today_plus_Nd>, which Artemis "
                    f"materializes to YYYY-MM-DD at run time. Seeds still use NOW() ± INTERVAL "
                    f"so the row you seed falls on <today>.")
        if _ABS_TS_RE.search(_normalize_cell(row.get("ExpectedResult")) or ""):
            errors.append(f"[{case_id}] ExpectedResult contains an ABSOLUTE timestamp: "
                          f"server-generated timestamps are unknowable — assert the field is "
                          f"present/ISO8601, never an exact datetime value.")
        # เคยเกือบหลุด PLRS-20: assert penalty_id: 1 เป๊ะ — serial id ของ DB ไม่รีเซ็ตอีกแล้ว
        # (surgical teardown ใช้ DELETE ไม่ใช่ TRUNCATE RESTART IDENTITY) → รันรอบสองพังทันที
        m_id = _SERIAL_ID_RE.search(_normalize_cell(row.get("ExpectedResult")) or "")
        if m_id:
            errors.append(
                f"[{case_id}] ExpectedResult asserts an EXACT DB-assigned id ({m_id.group(0)}) — "
                f"serial ids are NOT reset between runs (teardown is per-row DELETE), so the "
                f"literal value only matches once. Assert the field with <dynamic_id> (when the "
                f"test seeded that id) or assert presence, never a hardcoded number.")

        if case_id in seen_ids:
            errors.append(f"[{case_id}] Duplicate CaseID.")
        seen_ids.add(case_id)

    return errors


_WORKSHEET_LINE_RE = re.compile(r'^\s*(TC-\d+)\s*\|\s*input="(.*?)"\s*\|')
_WORKSHEET_RULE_RE = re.compile(r'\bR(\d+):(PASS|FAIL)\(([^)]*)\)')
_WORKSHEET_CHARS_RE = re.compile(r'(\d+)\s*chars?\b')


def _validate_worksheet(response_text: str) -> list:
    """Machine-check the derivation worksheet lines (generic — no business rules).
    เช็คเฉพาะตรรกะภายในที่เครื่องตรวจแทน model ได้:
      1. ความยาว input ที่อ้าง (N chars) ต้องเท่า len() จริง — model นับตัวอักษรพลาดประจำ
      2. score ต้องเท่าจำนวน PASS ในบรรทัดเดียวกัน
      3. จำนวน messages ต้องเท่าจำนวน FAIL ในบรรทัดเดียวกัน
      4. กฎ threshold เดียวกัน: ช่วงความยาวที่ PASS กับ FAIL ต้องแยกจากกัน
         (เคยเกิด R1:PASS(4 chars) ทั้งที่บรรทัดอื่น R1:FAIL(7 chars) — เป็นไปไม่ได้)
    คืน list ของ error strings (ว่าง = ผ่าน). บรรทัดที่ parse ไม่ได้จะถูกข้าม ไม่นับเป็น error."""
    errors = []
    rule_lengths = {}  # rule_id -> {"PASS": [len...], "FAIL": [len...]} เฉพาะ annotation ที่ระบุ chars
    for line in response_text.splitlines():
        m = _WORKSHEET_LINE_RE.match(line)
        if not m:
            continue
        case_id, input_str = m.group(1), m.group(2)
        real_len = len(input_str)
        rules = _WORKSHEET_RULE_RE.findall(line)
        if not rules:
            continue
        passes = sum(1 for _, verdict, _ in rules if verdict == "PASS")
        fails = len(rules) - passes

        for rule_id, verdict, note in rules:
            cm = _WORKSHEET_CHARS_RE.search(note)
            if cm:
                claimed = int(cm.group(1))
                if claimed != real_len:
                    errors.append(
                        f"[{case_id}] claims {claimed} chars but input=\"{input_str}\" is "
                        f"actually {real_len} characters — recount and re-evaluate the rule."
                    )
                rule_lengths.setdefault(rule_id, {"PASS": [], "FAIL": []})[verdict].append(
                    (case_id, real_len)
                )

        sm = re.search(r'\bscore\s*=\s*(\d+)', line)
        if sm and int(sm.group(1)) != passes:
            errors.append(
                f"[{case_id}] score={sm.group(1)} but the line marks {passes} rule(s) PASS — "
                f"score MUST equal the number of PASSes. Set score={passes}, re-derive the label "
                f"for score={passes} from your STEP 1 threshold table (do NOT keep the old label), "
                f"and update this case's row (ExpectedResult AND Description) to the new score/label. "
                f"If you intended a different scenario, change the INPUT instead of the arithmetic."
            )

        mm = re.search(r'messages\s*=\s*(\[.*\])\s*$', line)
        if mm:
            try:
                msgs = ast.literal_eval(mm.group(1))
                if isinstance(msgs, list) and len(msgs) != fails:
                    errors.append(
                        f"[{case_id}] has {len(msgs)} message(s) but {fails} rule(s) FAIL — "
                        f"exactly one message per FAILED rule (a PASSED rule never adds a message)."
                    )
            except (ValueError, SyntaxError):
                pass

    for rule_id, buckets in rule_lengths.items():
        if buckets["PASS"] and buckets["FAIL"]:
            min_pass = min(buckets["PASS"], key=lambda x: x[1])
            max_pass = max(buckets["PASS"], key=lambda x: x[1])
            min_fail = min(buckets["FAIL"], key=lambda x: x[1])
            max_fail = max(buckets["FAIL"], key=lambda x: x[1])
            separable = min_pass[1] > max_fail[1] or max_pass[1] < min_fail[1]
            if not separable:
                errors.append(
                    f"[R{rule_id}] contradictory length verdicts: PASS at {min_pass[1]} chars "
                    f"({min_pass[0]}) but FAIL at {max_fail[1]} chars ({max_fail[0]}) — a length "
                    f"threshold cannot pass a shorter input and fail a longer one. Re-read the "
                    f"ticket's threshold and re-evaluate EVERY length verdict against it."
                )
    return errors


def _extract_rules_block(text: str) -> str:
    """คืน ```python block สุดท้ายจาก response (rules-as-code) — ว่าง = ไม่มี"""
    blocks = re.findall(r"```python\s*\n(.*?)```", text, re.DOTALL)
    return blocks[-1].strip() if blocks else ""


def _parse_payload(steps: str):
    """ดึง JSON payload จากข้อความ Steps (Python-literal style) — None = parse ไม่ได้"""
    m = re.search(r"with JSON\s*(\{.*\})\s*$", str(steps))
    if not m:
        return None
    literal = m.group(1).replace(": null", ": None").replace(":null", ": None")
    try:
        obj = ast.literal_eval(literal)
        return obj if isinstance(obj, dict) else None
    except (ValueError, SyntaxError):
        return None


def _parse_expected_json(expected_result: str):
    """ดึง dict จาก 'JSON contains {...}' ใน ExpectedResult — None = ไม่มี/parse ไม่ได้"""
    m = re.search(r"JSON contains\s*(\{.*\})", str(expected_result))
    if not m:
        return None
    try:
        obj = ast.literal_eval(m.group(1))
        return obj if isinstance(obj, dict) else None
    except (ValueError, SyntaxError):
        return None


def _run_rules_check(rules_code: str, rows: list) -> list:
    """Rules-as-code: exec โค้ดกฎที่ model เขียนจาก ticket แล้วใช้เป็น authority ตรวจทุก row.
    generic 100% — กฎถูกเขียนใหม่จาก ticket ทุกครั้ง ไม่มี business rule ในระบบ
    คืน list ของ error strings (ว่าง = ผ่าน)"""
    # the ONE shared scan (core.rules_sandbox.first_banned) — a raw substring scan here refused
    # a string the contract requires ("too many requests", ONODE-20) while Themis accepted it
    from core.rules_sandbox import first_banned
    banned = first_banned(rules_code)
    if banned:
        return [f"rules code contains forbidden construct '{banned.strip()}' — the rules function "
                f"must be pure computation (no imports except re/math, no I/O)."]

    namespace = {}
    try:
        exec(rules_code, namespace)  # noqa: S102 — sandboxed-by-convention, banned-token guarded
    except AssertionError as e:
        return [f"rules code FAILED its own worked-example assert: {e or '(no message)'} — your "
                f"expected() contradicts an example given in the ticket. Re-read the ticket's rules "
                f"and fix the function (NOT the assert)."]
    except Exception as e:
        return [f"rules code crashed while loading: {type(e).__name__}: {e}"]

    expected_fn = namespace.get("expected")
    if not callable(expected_fn):
        return ["rules code must define a function named `expected(payload)` — none found."]

    errors = []
    for row in rows:
        case_id = row.get("CaseID", "?")
        payload = _parse_payload(row.get("Steps", ""))
        row_expected = _parse_expected_json(row.get("ExpectedResult", ""))
        if payload is None or row_expected is None:
            continue  # multi-step/ไม่มี JSON — นอกขอบเขตการตรวจ
        try:
            computed = expected_fn(payload)
        except Exception as e:
            errors.append(
                f"[{case_id}] expected() raised {type(e).__name__} for payload {payload!r} — "
                f"handle error-contract inputs inside the function (return the error dict or None)."
            )
            continue
        if computed is None or not isinstance(computed, dict):
            continue  # model ประกาศว่า row นี้อยู่นอกกฎ (เช่น error contract)
        for key in row_expected:
            if key in computed and computed[key] != row_expected[key]:
                errors.append(
                    f"[{case_id}] {key}: your row says {row_expected[key]!r} but your own rules "
                    f"function computes {computed[key]!r} for payload {payload!r} — transcribe the "
                    f"computed value into the row (ExpectedResult AND Description)."
                )
    return errors


def _rows_to_csv(rows: list) -> str:
    """Serialize structured rows to CSV text — csv.writer handles all quoting/escaping."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        writer.writerow([_normalize_cell(row.get(col)) for col in CSV_COLUMNS])
    return buf.getvalue()


def _validate_csv(content: str) -> list:
    """(Legacy path) Validate raw CSV text. Returns list of error strings (empty = OK)."""
    import csv as csv_module

    errors = []
    EXPECTED_COLS = (8, 9)   # 9 = with Covers
    VALID_TEST_TYPES = {"Positive", "Negative"}
    # column indices
    IDX_TEST_TYPE, IDX_EXPECTED = 1, 5

    try:
        reader = csv_module.reader(io.StringIO(content))
        rows = list(reader)
    except Exception as e:
        return [f"CSV parse error — likely unescaped double quote inside a cell: {e}"]

    if not rows:
        return ["CSV is empty."]

    data_rows = rows[1:]  # skip header
    seen_ids = set()

    for i, row in enumerate(data_rows, start=2):
        case_id = row[0] if row else f"row{i}"

        if len(row) not in EXPECTED_COLS:
            errors.append(f"[{case_id}] Has {len(row)} columns, expected {' or '.join(map(str, EXPECTED_COLS))}.")
            continue  # skip further checks for malformed row

        test_type = row[IDX_TEST_TYPE].strip()
        expected = row[IDX_EXPECTED].strip()

        if test_type not in VALID_TEST_TYPES:
            errors.append(f"[{case_id}] TestType='{test_type}' is invalid. Must be 'Positive' or 'Negative'.")

        # 'HTML contains [...]' is the [WEB]-card form — see _validate_rows for why
        if ("JSON contains" not in expected and "HTML contains" not in expected
                and not _SQL_REJECTED_RE.search(expected) and not _SCREEN_SHOWS_RE.search(expected)
                and not _SQL_ACCEPTED_RE.search(expected) and not _layout.is_layout(expected)):
            errors.append(f"[{case_id}] ExpectedResult missing 'JSON contains {{...}}' "
                          f"(or 'HTML contains [...]' for a /web/* card, \"Screen shows ['...']\" "
                          f"for a mobile app card, \"Layout [...]\" for a page at one screen size, "
                          f"\"SQL rejected by constraint '<name>'\" or "
                          f"\"SQL accepted\" for a direct database write). "
                          f"Got: '{expected[:80]}'")

        if case_id in seen_ids:
            errors.append(f"[{case_id}] Duplicate CaseID.")
        seen_ids.add(case_id)

        # Check for double quotes in Steps and PreRequisites (breaks CSV)
        for col_idx, col_name in [(3, "PreRequisites"), (4, "Steps")]:
            if '"' in row[col_idx]:
                errors.append(f"[{case_id}] {col_name} contains double quotes (\"). Use single quotes only.")


    return errors


def _extract_status_detail(expected: str):
    """From an ExpectedResult cell → (status:int|None, detail:str|None).

    Kept for callers that want the single JSON-shaped detail; coverage uses the plural form below.
    """
    status = None
    m = re.search(r"HTTP\s+(\d{3})", expected)
    if m:
        status = int(m.group(1))
    detail = None
    m = re.search(r"""['"]detail['"]\s*:\s*['"](.*?)['"]""", expected)
    if m:
        detail = m.group(1).strip()
    return status, detail


def _extract_status_details(expected: str):
    """(status, {every string this cell asserts}) — JSON `detail` AND the [WEB] HTML form.

    A [WEB] card has no JSON body to assert, so its error row reads
    `HTTP 200 OK. HTML contains ['Lot not found']`. Matching only on `'detail': '...'` found
    nothing there, so the coverage gate declared the error untested no matter what was written —
    unsatisfiable by construction. PLRS-46's Athena rewrote that one cell in five different
    shapes, said "I'm going in circles", and ended the round having produced nothing. The page
    shows the API's message as TEXT; that is the assertion.
    """
    status, detail = _extract_status_detail(expected)
    details = {detail} if detail else set()
    # HTML contains ['Lot not found']  /  html_contains ["…", "…"]
    m = re.search(r"(?:HTML|html)[ _]contains\s*\[(.*?)\]", expected, re.DOTALL)
    if m:
        details |= {s.strip() for s in re.findall(r"""['"](.*?)['"]""", m.group(1)) if s.strip()}
    # the mobile form: Screen shows ['months must be an integer from 1 to 12']
    m = re.search(r"Screen shows\s*\[(.*?)\]", expected, re.DOTALL | re.IGNORECASE)
    if m:
        details |= {s.strip() for s in re.findall(r"""['"](.*?)['"]""", m.group(1)) if s.strip()}
    return status, details


def _contract_for_file(filename: str):
    """Best-effort fetch of THIS ticket's published design contract, keyed by the Jira id in the
    filename (e.g. PLRS-5.csv → PLRS-5). None on any miss/failure — a KB or network problem must
    never block saving a design."""
    try:
        m = re.search(rf"({TICKET_KEY})", os.path.basename(filename))
        if not m:
            return None
        from core.tools.apollo_client import get_design_contract
        contract = get_design_contract(m.group(1))
        return contract if isinstance(contract, dict) else None
    except Exception:
        return None


def _error_contract_for_file(filename: str) -> list:
    """THIS ticket's error_contract ([] on any miss — see _contract_for_file)."""
    ec = (_contract_for_file(filename) or {}).get("error_contract")
    return ec if isinstance(ec, list) else []


def _looks_truncated(text: str) -> bool:
    """An odd number of ``` fences = a block that never closed = a reply cut at the output cap."""
    return str(text or "").count("```") % 2 == 1


def _validate_covers(filename: str, rows: list, contract) -> list:
    """Deterministic gate: the CSV is the ACCEPTANCE layer, and each row says which contract
    obligations it proves in `Covers` (core/test_obligations). Refused: a row that cites nothing,
    an id the contract does not have, a row that only re-proves the developer's unit layer (W/X),
    an error proven by more than MAX_ROWS_PER_ERROR rows, and an acceptance id (E, B) no row cites.

    Why: ONODE-4's CSV ran 19 negative rows for 6 errors — the validation matrix the developer's
    43 unit tests had already proven, id by id — over HTTP on a deployed stack, while nothing said
    which rows proved which rule. The repo may relax it: .olympus/project.json
    "testing": {"covers": "advisory" | "off"}."""
    from core.test_obligations import MAX_ROWS_PER_ERROR, acceptance_review, obligations, policy
    ticket = os.path.basename(filename)[:-4] if filename.endswith(".csv") else filename
    mode = policy(ticket, "covers")
    if mode == "off" or not obligations(contract):
        return []
    from core.test_obligations import id_of
    exempt = [id_of(contract, "error_contract", i) for i, e in enumerate(contract.get("error_contract") or [])
              if isinstance(e, dict) and _ENV_GATED_RE.search(str(e.get("condition") or ""))]
    covers = {}
    for i, row in enumerate(rows, 1):
        if isinstance(row, dict):
            covers[_normalize_cell(row.get("CaseID")) or f"row {i}"] = _normalize_cell(row.get("Covers"))
    r = acceptance_review(contract, covers, exempt=exempt)
    errors = []
    if r["uncited"]:
        errors.append(f"{len(r['uncited'])} row(s) have no `Covers`: {', '.join(r['uncited'][:12])}. "
                      f"Every row names the contract id(s) it proves, e.g. \"Covers\": \"E2\" or "
                      f"\"B1, W3\".")
    for case, ids in r["unknown"]:
        errors.append(f"[{case}] Covers cites {ids}, which this card's contract does not have.")
    # ONODE-42 (9 Nov 2026): the hint said re-aim it at ("B1, W3") — a fixed example, and on that
    # contract B1 was itself unit; Athena re-sent the same two rows 8 times. Name the ids this
    # contract really has at acceptance, and the way out when the layer is the contract's mistake.
    acc = [o for o in obligations(contract) if o.acceptance]
    acc_ids = ", ".join(o.id for o in acc[:14]) or "none"
    happy = ("" if any(o.kind != "E" for o in acc) else
             " This contract has no acceptance-layer business rule, so up to 2 happy-path rows may "
             "cite a worked example ALONE (e.g. \"W1\") — nothing else beside it.")
    # HOW A ROW LEAVES THE FILE (16 Nov 2026). "Drop this row" has two meanings here and the text
    # gave neither. ONODE-46: the refusal named TC-024 — a DELIVERED row its revision had moved to
    # the unit layer, which Athena had not sent and could not see in her own rows. She "dropped"
    # it four times by leaving it out; a save that leaves a delivered row out keeps it verbatim,
    # so each save was refused identically until she found {"CaseID": …, "retire": true} herself.
    # The record of what rounds cost put this rule first on ONODE (61 tries). Say which kind of
    # row it is, and the one way that kind leaves.
    delivered = None                    # CaseIDs on origin/main — None when the clone cannot say
    if r["unit_only"] or r["crowded"]:
        try:
            from core.artifact_diff import delivered_rows
            _prev, _found = delivered_rows(settings.AGENT_WORKSPACE, f"test_designs/{ticket}.csv")
            if _found:
                delivered = {_normalize_cell(x.get("CaseID")) for x in _prev if isinstance(x, dict)}
        except Exception:  # noqa: BLE001 — wording only; the verdict never depends on it
            delivered = None

    def _to_drop(case: str) -> str:
        retire = f"{{\"CaseID\": \"{case}\", \"retire\": true}}"
        # ONE way for every kind of row (20 Nov 2026): "leave it out" was true only when no refused
        # draft existed — a smaller save merges onto the draft and KEEPS what it leaves out (ONODE-78)
        if delivered is not None and case in delivered:
            return (f"{case} is a DELIVERED row (on origin/main — it is judged even when you do not "
                    f"send it, and a save that leaves it out KEEPS it). To drop it send {retire}.")
        return (f"To drop {case} send {retire} in your next save — leaving it out KEEPS it (a save "
                f"with fewer rows builds on your refused save's rows).")

    by_id = {o.id: o for o in obligations(contract)}
    for case, ids in r["unit_only"]:
        inh = [i for i in ids if i in by_id and by_id[i].layer == "inherited"]
        moved = [i for i in ids if i in by_id and by_id[i].kind in ("E", "B") and i not in inh]
        # (no apostrophe in this sentence: the lesson log folds quoted text, and "contract's …
        # 'retire'" read as one quotation — the rule's signature changed and its history split)
        why = (f" ({', '.join(moved)}: at the unit layer in this contract, by `test_layers`.)"
               if moved else "")
        if inh:   # 24 Dec 2026: restated unchanged from a delivered card — its own rows prove it
            owned = (contract or {}).get("inherited") or {}
            why += (f" ({', '.join(f'{i} restated unchanged from {owned.get(i, chr(63))}' for i in inh)}: "
                    f"the delivered rows of that card already prove it on main.)")
        errors.append(f"[{case}] Covers only {ids} — the developer's unit layer, already proven "
                      f"id by id in the dev repo. An acceptance row must prove an error (E) or a "
                      f"business rule (B) over the deployed interface.{why} {_to_drop(case)} Or "
                      f"keep it and re-aim it at an acceptance id its data really proves — this "
                      f"contract's are: {acc_ids}."
                      f"{happy} If the deployed service must show this behaviour and the contract "
                      f"puts it only at the unit layer, that is a contract gap: end the round with "
                      f"\"BLOCKED: contract gap — <id> …\" and Prometheus moves its layer. The same "
                      f"row sent again is refused again.")
    for oid, cases in r["crowded"]:
        kept = [c for c in cases if delivered and c in delivered]
        how = (f" Of these, {', '.join(kept)} {'is' if len(kept) == 1 else 'are'} already delivered: "
               f"such a row leaves only with {{\"CaseID\": \"{kept[0]}\", \"retire\": true}} — "
               f"leaving it out of a save keeps it." if kept else "")
        errors.append(f"{oid} is proven by {len(cases)} rows ({', '.join(cases)}); acceptance "
                      f"proves each error at most {MAX_ROWS_PER_ERROR} times — once, plus one input "
                      f"that exists only at the HTTP boundary (a number sent as a string, a "
                      f"malformed body). The other variants are unit edge cases; drop those rows, each "
                      f"with {{\"CaseID\": …, \"retire\": true}} (leaving a row out of a save keeps it)."
                      f"{how}")
    if r["missing"]:
        errors.append("Acceptance ids no row covers: " + "; ".join(
            f"[{o.id}] {o.text[:120]}" for o in r["missing"][:12])
            + ". Add a row for each (an E: one row asserting its status + detail; a B: one row "
              "whose data shows the rule at work).")
    if errors and mode == "advisory":
        logger.warning("(advisory) Covers: " + " | ".join(errors)[:600])
        return []
    return errors


def _delivered_errors(contract) -> dict:
    """{status: {detail: KEY}} over the error_contracts of the project's delivered contracts
    (origin/main). {} when the project cannot be read — the card's own contract then decides."""
    m = re.search(rf"({TICKET_KEY})", str((contract or {}).get("ticket") or ""))
    if not m:
        return {}
    out = {}
    try:
        from core.contract_store import delivered_contracts
        for key, c, _w in delivered_contracts(m.group(1).split("-")[0]):
            for e in (c or {}).get("error_contract") or []:
                body = e.get("body") if isinstance(e, dict) and isinstance(e.get("body"), dict) else {}
                if isinstance(e, dict) and isinstance(e.get("status"), int) and isinstance(body.get("detail"), str):
                    out.setdefault(e["status"], {}).setdefault(body["detail"].strip(), key)
    except Exception:  # noqa: BLE001 — no clone, no git: judge by the card alone
        return {}
    return out


def _validate_error_contract(rows: list, error_contract: list, contract=None) -> list:
    """Deterministic gate: every row that asserts an error `detail` must match the design contract's
    error_contract (HTTP status + detail) VERBATIM. This is what stops the LLM defaulting to an invented
    generic message (e.g. a 422 'Invalid request payload format.') when the contract specifies flat 400s
    with named messages — the copy-verbatim RULE, now machine-enforced like the rules-as-code gate.

    An error a DELIVERED card of the project declares is not invented either. ONODE-66 (16 Nov
    2026) makes unknown routes answer 404 'Not Found' and its B5 says a route's OWN 404 stays as
    it is; the row proving that asserts ONODE-10's 404 'pass not found' — refused here as "NOT in
    the design contract's error_contract", four saves running, while the Covers gate demanded a
    row for B5. `contract` (with its ticket) lets the delivered contracts be asked; without it the
    card's own list decides, as before."""
    allowed = {}  # status -> {detail, ...}
    for e in error_contract:
        if not isinstance(e, dict):
            continue
        st = e.get("status")
        body = e.get("body") if isinstance(e.get("body"), dict) else {}
        det = body.get("detail")
        if isinstance(st, int) and isinstance(det, str):
            allowed.setdefault(st, set()).add(det.strip())
    if not allowed:
        return []  # contract has no machine-checkable error detail — skip

    hint = "; ".join(f"HTTP {s} → {sorted(ds)}" for s, ds in sorted(allowed.items()))
    errors = []
    delivered = None                      # read once, and only when a row is about to be refused
    for i, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            continue
        expected = _normalize_cell(row.get("ExpectedResult"))
        # a multi-step row answers once per step: every step that asserts an error is judged
        for part in (expected.split(" | ") if " | " in expected else [expected]):
            status, detail = _extract_status_detail(part)
            if detail is None or status is None or status < 400:
                continue  # only steps that assert an error detail are checked
            if status in allowed and detail in allowed[status]:
                continue
            if delivered is None:
                delivered = _delivered_errors(contract) if contract else {}
            if detail in delivered.get(status, {}):
                continue                  # another delivered card's own error, asserted verbatim
            case_id = _normalize_cell(row.get("CaseID")) or f"row {i}"
            also = ("; and, declared by delivered cards of the project: "
                    + "; ".join(f"HTTP {s} → {sorted(d)}" for s, d in sorted(delivered.items()))[:600]
                    ) if delivered else ""
            errors.append(
                f"[{case_id}] ExpectedResult asserts HTTP {status} detail '{detail}', which is NOT in "
                f"the design contract's error_contract. Do NOT invent error messages — copy a case "
                f"VERBATIM from the contract. Allowed error cases: {hint}{also}")
    return errors


def _validate_env_gated_endpoints(rows: list, error_contract: list) -> list:
    """A row may not expect the OPEN-gate answer from an endpoint QA keeps closed.

    PLRS-87: eight rows called POST /internal/charges expecting 200 SUCCEEDED. The QA stack
    deliberately runs without SANDBOX_MODE, so that endpoint answers its closed-gate 403 for
    every payload — the rows could not pass however correct the app was, exactly the PLRS-75
    class the skill rule already describes in prose. This is that rule as a machine check.

    The contract carries everything needed: entries reachable only when the env is ON say
    "reachable only with <ENV>=true" in their condition, and the closed-gate entry (matching
    _ENV_GATED_RE without that phrase) states the answer QA actually gives. Any row whose Steps
    call a gated path must assert that answer; the open-gate paths belong to unit tests.
    """
    only_on = re.compile(r"reachable only with|requires\s+\w+=true", re.IGNORECASE)
    path_re = re.compile(r"(?:GET|POST|PUT|DELETE|PATCH)\s+(/[^\s:]+)")
    closed = {}    # path -> (status, detail) QA really answers
    gated_paths = set()
    for e in error_contract:
        if not isinstance(e, dict):
            continue
        cond = str(e.get("condition") or "")
        if not _ENV_GATED_RE.search(cond):
            continue
        m = path_re.search(cond)
        if not m:
            continue
        gated_paths.add(m.group(1))
        body = e.get("body") if isinstance(e.get("body"), dict) else {}
        det = body.get("detail")
        if not only_on.search(cond) and isinstance(det, str) and det.strip():
            closed[m.group(1)] = (e.get("status"), det.strip())
    if not gated_paths:
        return []

    errors = []
    for i, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            continue
        steps = _normalize_cell(row.get("Steps"))
        expected = _normalize_cell(row.get("ExpectedResult"))
        for path in gated_paths:
            if path not in steps:
                continue
            answer = closed.get(path)
            if answer and answer[1] in expected:
                continue                        # asserts the closed gate — the QA truth
            want = (f"HTTP {answer[0]} with '{answer[1]}'" if answer
                    else "the closed-gate answer the contract declares")
            errors.append(
                f"row {i} ({row.get('CaseID', '?')}): Steps call {path}, which QA keeps CLOSED "
                f"(env-gated). On this stack every payload gets {want} — the expectation "
                f"'{expected[:80]}' can never be observed by a robot. Assert the closed gate "
                f"instead; the open-gate behaviour is proven by the app's unit tests, not here.")
    return errors


def _acceptance_errors(contract, error_contract: list) -> list:
    """The error_contract entries QA must cover: all of them, minus those the contract moves to
    the unit layer in `test_layers` (E<n> = error_contract[n-1], core/test_obligations).

    ONODE-10: the contract said `"E4": "unit"` (a 500 only a broken database can cause) and the
    Covers gate refused an acceptance row for it — while this coverage gate, which predates
    test_layers, demanded one. No CSV could pass both; Athena reported the contradiction and the
    round ended BLOCKED (3 Nov 2026). One rule for which errors QA owns, read from one place."""
    from core.test_obligations import id_of, obligations
    unit_only = {o.id for o in obligations(contract) if o.kind == "E" and not o.acceptance}
    return [e for i, e in enumerate(error_contract or []) if id_of(contract, "error_contract", i) not in unit_only]


def _validate_error_coverage(rows: list, error_contract: list) -> list:
    """Deterministic gate: EVERY error_contract entry needs at least one row that covers it.

    `_validate_error_contract` above only judges rows that already assert an error — a CSV with
    NO error rows passes it vacuously. That is the same hole the fake-oracle detector was built
    for: a check that validates what is present, but never that it is present at all. PLRS-22's
    design was saved with seven cases, every one Positive, and no negative for either
    `400 Plate is required` — the coverage question was left entirely to the LLM advisor, which
    by design cannot block.

    Matching on status + detail (not on wording) is what makes this deterministic: the contract
    states the exact string the endpoint returns, so "is it covered" is a set membership test.
    """
    required = {}
    for e in error_contract:
        if not isinstance(e, dict):
            continue
        # An env-gated error (its condition needs an environment the QA deployment does not run
        # with, e.g. SANDBOX_MODE=true) CANNOT be induced by a robot — env vars are fixed at
        # container start. Requiring coverage anyway is what trapped PLRS-83's TC-004 into
        # asserting a string the QA app can never render: this gate demanded the row, the
        # environment guaranteed it fails. Such entries are exempt here; _validate_env_gated
        # below rejects any row that still asserts them positively.
        if _ENV_GATED_RE.search(str(e.get("condition") or "")):
            continue
        st, body = e.get("status"), e.get("body") if isinstance(e.get("body"), dict) else {}
        det = body.get("detail")
        # A redirect names no detail — its identity is the Location target. Requiring
        # (303, "") here is a demand no row can satisfy: PLRS-87's Athena was rejected eight
        # times for missing a case that cannot be written. A redirect entry is required as
        # (status, location) instead, and covered by a row that asserts that header.
        if isinstance(st, int) and 300 <= st < 400:
            loc = e.get("location")
            if isinstance(loc, str) and loc.strip():
                required.setdefault((st, loc.strip()), e.get("condition") or "")
            continue
        if isinstance(st, int) and isinstance(det, str) and det.strip():
            required.setdefault((st, det.strip()), e.get("condition") or "")
    if not required:
        return []

    covered = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        expected_raw = _normalize_cell(row.get("ExpectedResult"))
        # A MULTI-STEP row answers once per step ("HTTP 201 … | HTTP 409 … {'detail': …}"): read
        # whole, it is the FIRST status with the only detail — (201, 'txn_id already used…') — and
        # the 409 it proves counts for nothing. ONODE-60 (16 Nov 2026): a 409 that only exists as
        # the second purchase was "NO test case at all" five saves running, with the row on the
        # page; "add one row per missing case" could only be answered with the same row.
        for part in expected_raw.split(" | "):
            p_status, p_details = _extract_status_details(part)
            if p_status is not None:
                covered |= {(p_status, d) for d in p_details}
        status, details = _extract_status_details(expected_raw)
        if status is not None:
            covered |= {(status, d) for d in details}
            # The redirect form: "HTTP 303 ... Location = '/web/login?next=...'". The target is
            # not a `detail`, so _extract_status_details never sees it — cover any required
            # (status, location) pair whose location appears verbatim in the row's expectation.
            for (r_st, r_val), _cond in required.items():
                if r_st == status and r_val in expected_raw:
                    covered.add((r_st, r_val))
        elif _SCREEN_SHOWS_RE.search(expected_raw):
            # a mobile row sees the API's message as TEXT on the device and never its status code:
            # it covers every declared error whose detail it shows verbatim
            covered |= {k for k in required if k[1] in details}

    missing = [(k, cond) for k, cond in required.items() if k not in covered]
    if not missing:
        return []
    lines = "; ".join(f"HTTP {st} '{det}'" + (f" (when {cond})" if cond else "")
                      for (st, det), cond in missing)
    return [f"{len(missing)} error_contract case(s) have NO test case at all: {lines}. "
            f"Every error the contract declares must have a Negative row whose ExpectedResult "
            f"asserts that exact status and detail — an untested error path is how a wrong "
            f"message ships. Add one row per missing case."]


def _validate_screen_testids(rows: list, contract) -> list:
    """tool.testids_from_ui (5 Nov 2026): a `Screen shows` row taps and types by testID; every id
    it drives must be one the contract's `ui` (Iris) declares. An invented id is an element the
    coder never built — the flow fails on the device for a reason nobody designed. Only judged
    when the contract carries a ui; a legacy card without one is not refused for it."""
    ui = (contract or {}).get("ui") if isinstance(contract, dict) else None
    if not isinstance(ui, dict) or not ui.get("screens"):
        return []
    from core.ui_contract import testids, testids_in_steps
    declared = testids(ui)
    errors = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if not _SCREEN_SHOWS_RE.search(_normalize_cell(row.get("ExpectedResult"))):
            continue
        unknown = sorted(testids_in_steps(_normalize_cell(row.get("Steps"))) - declared)
        if unknown:
            errors.append(f"{row.get('CaseID', '?')}: Steps drive testID(s) {unknown} not in the contract's ui "
                          f"(declared: {sorted(declared)}). Use the ids Iris declared, verbatim.")
    return errors


def _validate_layout_rows(rows: list, contract) -> list:
    """artifact.layout_rows (2 Jan 2027, DECO-86): a `Layout [...]` row names ONE viewport in its
    Steps and only checks a browser can measure one way (core/layout_checks.VOCABULARY), on
    elements the contract's ui declares (or 'page'). DecoLens's first card was a layout and no row
    form could say "wider than 390 px at 1366×768"; the test designer read fifteen other projects'
    specs hunting for one and ran out of steps with nothing written."""
    ui = (contract or {}).get("ui") if isinstance(contract, dict) else None
    declared = None
    if isinstance(ui, dict) and ui.get("screens"):
        from core.ui_contract import testids
        declared = testids(ui)
    errors = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        expected = _normalize_cell(row.get("ExpectedResult"))
        if not _layout.is_layout(expected):
            continue
        for p in _layout.row_problems(_normalize_cell(row.get("Steps")), expected, declared):
            errors.append(f"{row.get('CaseID', '?')}: Layout row — {p}.")
    return errors


def _validate_screen_values(rows: list, contract) -> list:
    """artifact.dynamic_values (2 Jan 2027): a text whose value changes by itself is declared by Iris with a
    placeholder (`เจอ {n} ชิ้นที่หาให้ได้`); a row copies it WITH the placeholder. DECO-86 TC-008 expected
    "เจอ 3 ชิ้นที่หาให้ได้" — the sample room found another number and the picture contradicted its row."""
    ui = (contract or {}).get("ui") if isinstance(contract, dict) else None
    if not isinstance(ui, dict) or not ui.get("screens"):
        return []
    from core.live_page import shown_placeholders, placeholder_regex, has_placeholder
    patterns = {t: re.compile(r"^\s*" + placeholder_regex(t) + r"\s*$") for t in shown_placeholders(ui)}
    if not patterns:
        return []
    from core.ui_contract import screen_expectations
    errors = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        expected = _normalize_cell(row.get("ExpectedResult"))
        if not _SCREEN_SHOWS_RE.search(expected):
            continue
        shows, _ = screen_expectations(expected)
        for text in shows:
            if has_placeholder(text):
                continue
            for decl, rx in patterns.items():
                if rx.match(re.sub(r"\s+", " ", text)):
                    errors.append(f"{row.get('CaseID', '?')}: '{text}' is one value of the ui's dynamic text "
                                  f"'{decl}' — it changes by itself. Copy the ui's text with its placeholder: "
                                  f"Screen shows ['{decl}'] (QA asserts it as a pattern).")
    return errors


def _validate_screen_hides(rows: list, contract) -> list:
    """artifact.screen_hides (6 Nov 2026): a screen is also what it does NOT show. When the ui state
    tied to an obligation a row covers declares `hides`, the row must say `Screen hides [...]` with
    those texts, and a row may hide only texts the ui declares somewhere. ONODE-24: the contract said
    "no buy button" on every error (B11/B12) and the ui could only say what a state shows, so no row
    carried it and the one hidden assertion Artemis wrote was the one she dropped when it went red —
    the buy button sat on every error screen, green."""
    ui = (contract or {}).get("ui") if isinstance(contract, dict) else None
    if not isinstance(ui, dict) or not ui.get("screens"):
        return []
    from core.ui_contract import hidden_texts, hides_for, screen_expectations
    declared = hidden_texts(ui)
    errors = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        expected = _normalize_cell(row.get("ExpectedResult"))
        if not _SCREEN_SHOWS_RE.search(expected):
            continue
        case = row.get("CaseID", "?")
        _, hides = screen_expectations(expected)
        covers = {t for t in re.split(r"[,\s]+", _normalize_cell(row.get("Covers"))) if t}
        required = hides_for(ui, covers)
        missing = sorted(required - set(hides))
        if missing:
            errors.append(f"{case}: covers {sorted(covers)} whose ui state hides {missing} — "
                          f"the row must assert it: add `Screen hides {missing}` to ExpectedResult "
                          f"(what must NOT be on the screen is part of the result).")
        unknown = sorted(set(hides) - declared)
        if unknown:
            errors.append(f"{case}: `Screen hides {unknown}` names text(s) no ui state declares hidden "
                          f"(declared: {sorted(declared)}). Use Iris's `hides`, verbatim.")
    return errors


def _validate_state_rows(rows: list, contract) -> list:
    """artifact.ui_state_rows (9 Nov 2026): a screen state the person REACHES BY ACTING — they type,
    they press the button, the page's script answers — exists only in a browser. ONODE-50's TC-013
    was `Call GET /web/buy … HTML contains ['plate is required']`: the error the page shows after a
    blank submit, asserted on the HTML the server sends before anyone touched it. It could never
    pass; Artemis disputed it, the revision moved B12/B13 to `unit` ("browser-driven behaviour"), and
    Athena — rightly — refused to drop rows that prove real page behaviour. The chain stopped for a
    person. A row that covers the `when` of a state the ui marks `"via": "action"` (Iris declares how
    each state is reached: `load` = opening the URL renders it, `action` = the person types/presses)
    is written in the browser form — `Open GET <page>; tap '<testID>'; enter '…' in '<testID>'` →
    `Screen shows [...]` — which Playwright runs on any page, so the rule can always be met. A ui
    that does not say (contracts before 9 Nov 2026) is not judged: a guess would refuse a state the
    server renders from the URL (ONODE-50's invalid link)."""
    ui = (contract or {}).get("ui") if isinstance(contract, dict) else None
    if not isinstance(ui, dict) or not ui.get("screens"):
        return []
    acted = {}
    acted_texts, other_texts = {}, set()
    for screen in ui.get("screens") or []:
        states = [s for s in (screen.get("states") or []) if isinstance(s, dict)]
        for st in states:
            name = str(st.get("name") or "")
            shows = [str(t) for t in (st.get("shows") or []) if str(t).strip()]
            if str(st.get("via") or "").strip().lower() != "action":
                other_texts.update(shows)
                continue
            for t in shows:
                acted_texts.setdefault(t, name)
            for w in re.split(r"[,\s]+", str(st.get("when") or "")):
                if w:
                    acted.setdefault(w.upper(), name)
    # a text ONLY an acted state shows — ONODE-53 (9 Nov 2026): TC-009 covered B7 (how the error
    # box looks), not the state's own id, and asserted 'plate is required' in the first GET body
    # (a text inside another state's text does not count: 'ราคา' is in the initial page's 'ราคารวม')
    only_acted = {t: n for t, n in acted_texts.items()
                  if len(t) >= 3 and not any(t in o for o in other_texts)}
    if not acted:
        return []
    errors = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        expected = _normalize_cell(row.get("ExpectedResult"))
        if _SCREEN_SHOWS_RE.search(expected) or not re.search(r"HTML contains", expected, re.IGNORECASE):
            continue
        covers = {t.upper() for t in re.split(r"[,\s]+", _normalize_cell(row.get("Covers"))) if t}
        hit = sorted((c, acted[c]) for c in covers if c in acted)
        m = re.search(r"HTML[ _]contains\s*\[(.*)\]", expected, re.IGNORECASE | re.DOTALL)
        listed = m.group(1) if m else ""
        hit += sorted((repr(t), n) for t, n in only_acted.items() if t in listed)
        if hit:
            case = row.get("CaseID", "?")
            errors.append(f"{case}: asserts {', '.join(f'{c} (the ui state {n!r})' for c, n in hit)} — a state the "
                          f"person reaches on the page, not in the HTML the server first sends. Write it in the "
                          f"browser form: Steps `Open GET <page>; tap '<testID>'; enter '<value>' in '<testID>'`, "
                          f"ExpectedResult `Screen shows [...]` (+ `Screen hides [...]` where the state hides "
                          f"something). The testIDs come from the contract's ui.")
    return errors


_ENV_GATED_RE = re.compile(r"SANDBOX_MODE|environment variable|env var", re.IGNORECASE)


def _validate_env_gated(rows: list, error_contract: list) -> list:
    """Deterministic gate: a row may not POSITIVELY assert a string the contract declares only
    under an environment the robot cannot induce (env vars are fixed at container start).

    PLRS-83's TC-004 asserted the SANDBOX_MODE=true empty-state message on the QA deployment
    (SANDBOX_MODE=false) — its own Description even said the state was "not inducible from a
    robot", and the ExpectedResult asserted it anyway. The runnable form of that row is the
    ABSENCE assertion on the gate-off side ("does NOT contain …"); the env-on behaviour belongs
    to the app's unit tests.
    """
    gated_details = []
    for e in error_contract:
        if not isinstance(e, dict) or not _ENV_GATED_RE.search(str(e.get("condition") or "")):
            continue
        body = e.get("body") if isinstance(e.get("body"), dict) else {}
        det = body.get("detail")
        if isinstance(det, str) and det.strip():
            gated_details.append((det.strip(), str(e.get("condition"))))
    if not gated_details:
        return []

    errors = []
    for i, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            continue
        expected = _normalize_cell(row.get("ExpectedResult"))
        # everything before a "does NOT contain" clause is a positive assertion
        positive_part = re.split(r"does\s+NOT\s+contain", expected, flags=re.IGNORECASE)[0]
        for det, cond in gated_details:
            if det in positive_part:
                case_id = _normalize_cell(row.get("CaseID")) or f"row {i}"
                errors.append(
                    f"[{case_id}] positively asserts '{det}', but the contract declares it only "
                    f"when {cond} — an environment state a robot on QA cannot induce (env vars "
                    f"are fixed at container start), so this row is guaranteed to fail. Assert "
                    f"the gate-OFF side instead: the page renders WITHOUT this string "
                    f"(put it in a 'does NOT contain' clause). The env-on behaviour is the "
                    f"app's unit tests' job, not this CSV's.")
    return errors


_INSERT_RE = re.compile(r"\bINSERT\s+INTO\s+(\w+)", re.IGNORECASE)


def _check_explicit_ids(row: dict, case_id: str) -> list:
    """A TEST seeds with EXPLICIT <dynamic_id> ids; the CONTRACT's setup does not — and copying the
    contract's setup into PreRequisites is the trap this catches (PLRS-11).

    The contract's `setup` runs on a TRUNCATE'd database (Hermes tears down first), so its serial
    ids really are 1,2,3 and `owner_id: 1` resolves. A test runs against the SHARED live QA db
    where the next serial is whatever the last card left behind: the same SQL then attaches the
    row to a STRANGER's owner/lot (or FK-fails), and a teardown scoped `WHERE lot_id = 1` deletes
    another test's rows. Explicit <dynamic_id> ids make every row self-owned and parallel-safe."""
    prereq = _normalize_cell(row.get("PreRequisites")) or ""
    tables = _INSERT_RE.findall(prereq)
    if not tables:
        return []
    if "<dynamic_id>" in prereq:
        return []
    return [f"[{case_id}] PreRequisites INSERTs into {sorted(set(tables))} with NO <dynamic_id> — "
            f"it relies on serial ids being 1,2,3. That is true for the CONTRACT's setup (it runs "
            f"after a TRUNCATE) but NOT for a test: the shared QA db hands out whatever serial "
            f"comes next, so `owner_id = 1` points at another card's row (or FK-fails), and a "
            f"teardown scoped `WHERE lot_id = 1` deletes rows belonging to tests running in "
            f"parallel. Seed EXPLICIT ids instead — `INSERT INTO owners (id, name, email, ...) "
            f"VALUES (<dynamic_id>, ...)`, children referencing <dynamic_id> (use <dynamic_id> + 1, "
            f"+ 2 for extra rows of the same table) — and scope Teardown/Post-Assertions by those "
            f"same ids."]


_SELECT_RE = re.compile(r"\bSELECT\b.*?(?=;|\s->|$)", re.IGNORECASE | re.DOTALL)


_MOCK_RE = re.compile(r"\bMock\s+(GET|POST|PUT|PATCH|DELETE)\s+(/[^\s'\"),]+)", re.IGNORECASE)


def _project_contract_text(filename: str, contract) -> str:
    """Every contract of the card's project (delivered on main) + this card's own, as one text."""
    m = re.search(rf"({TICKET_KEY})", os.path.basename(filename))
    parts = [json.dumps(contract, ensure_ascii=False)] if contract else []
    if m:
        try:
            from core.contract_store import delivered_contracts
            for _k, c, _w in delivered_contracts(m.group(1).split("-")[0]):
                parts.append(json.dumps(c, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            pass
    return "\n".join(parts)


def _validate_mock_paths(filename: str, rows: list, contract) -> list:
    """Deterministic gate: a `Mock METHOD /path` stubs a call the APP makes, so the path must be
    one the project's contracts say it calls.

    ONODE-15's CSV stubbed `/external/payment/charge` in six rows (a PLRS habit); ONODE's app calls
    `{PAYMENT_GATEWAY_URL}/charge` (ONODE-8's contract). Artemis automated the real path and noted
    the CSV is wrong — but the wrong CSV stayed on main, and a stub on a path nobody calls proves
    nothing. Fail-open: no contract text to compare with → no judgement."""
    # judge only where the project DECLARES its external calls ("{PAYMENT_GATEWAY_URL}/charge"):
    # a project whose contracts never name one (SCRUM-30 has no contract at all) gives nothing to
    # compare with, and a guess there would refuse rows that work
    if not contract:
        return []
    text = _project_contract_text(filename, contract)
    if not re.search(r"\{[A-Z][A-Z0-9_]*_URL\}/", text):
        return []
    errors, seen = [], set()
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            continue
        for method, path in _MOCK_RE.findall(_normalize_cell(row.get("PreRequisites")) or ""):
            if path in text or (method.upper(), path) in seen:
                continue
            seen.add((method.upper(), path))
            case_id = _normalize_cell(row.get("CaseID")) or f"row {i}"
            errors.append(
                f"[{case_id}] stubs {method.upper()} {path}, a path no contract of this project says "
                f"the app calls — the stub would match nothing and the row would test the stub's "
                f"absence. Use the external path the contracts declare (read the card's and the "
                f"delivered contracts' external-call rules).")
    return errors


def _validate_constraint_rows(rows: list, contract) -> list:
    """Deterministic gate: a "SQL rejected by constraint '<name>'" row names a constraint the
    contract really declares in schema_changes.

    A database rule (ONODE-12 B10: passes.txn_id may not be blank) is only proven by writing the
    forbidden row straight into the DEPLOYED database and watching it refused — a unit test cannot
    say whether the constraint ever reached that database, which is exactly how it did not.
    Before this form existed the only way through was to smuggle the words "JSON contains {...}"
    into prose (TC-014). The name ties the row to the contract: an invented constraint, or one
    the deploy never applies, is refused here rather than going red against QA."""
    from core.schema_gate import _ADD_CHECK_RE, unique_target

    def names(c) -> set:
        out = set()
        for s in (c or {}).get("schema_changes") or []:
            m = _ADD_CHECK_RE.match(s) if isinstance(s, str) else None
            if m:
                out.add(m.group(2).lower())
            # a UNIQUE INDEX refuses a write too, and Postgres names it as a constraint in the error
            # ('duplicate key value violates unique constraint "passes_txn_id_unique"') — ONODE-23's
            # revision round died on 8 identical refusals of a row naming exactly that (6 Nov 2026)
            t = unique_target(s) if isinstance(s, str) else None
            if t:
                out.add(t[0].lower())
        return out

    declared = names(contract)
    wanted = []
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            continue
        m = _SQL_REJECTED_RE.search(_normalize_cell(row.get("ExpectedResult")) or "")
        if m and m.group(1).lower() not in declared:
            wanted.append((_normalize_cell(row.get("CaseID")) or f"row {i}", m.group(1)))
    if not wanted:
        return []
    # The deployed database carries every DELIVERED card's schema_changes, not only this card's.
    # ONODE-60 (16 Nov 2026) keeps ONODE-23's UNIQUE index as its last line of defence (B6), changes
    # no schema itself, and its row naming 'passes_txn_id_unique' was refused five saves running as
    # a constraint "the contract" does not declare. Read only when a name is missing here.
    delivered = _delivered_constraints(contract)
    errors = []
    for case_id, name in wanted:
        if name.lower() in delivered:
            continue
        errors.append(
            f"[{case_id}] ExpectedResult expects the constraint '{name}' to refuse the write, but "
            f"neither this card's schema_changes ({sorted(declared) or 'none'}) nor any delivered "
            f"contract of the project ({sorted(delivered) or 'none'}) declares it — name one the "
            f"deploy actually applies.")
    return errors


def _delivered_constraints(contract) -> dict:
    """{constraint name: the card that declared it} over the project's delivered contracts
    (origin/main). {} when the project cannot be read — the card's own declaration then decides."""
    from core.schema_gate import _ADD_CHECK_RE, unique_target
    m = re.search(rf"({TICKET_KEY})", str((contract or {}).get("ticket") or ""))
    if not m:
        return {}
    out = {}
    try:
        from core.contract_store import delivered_contracts
        for key, c, _w in delivered_contracts(m.group(1).split("-")[0]):
            for s in (c or {}).get("schema_changes") or []:
                if not isinstance(s, str):
                    continue
                mm = _ADD_CHECK_RE.match(s)
                if mm:
                    out.setdefault(mm.group(2).lower(), key)
                t = unique_target(s)
                if t:
                    out.setdefault(t[0].lower(), key)
    except Exception:  # noqa: BLE001 — no clone, no git: judge by the card alone
        return {}
    return out


# an id a stubbed dependency HANDS the system in a Mock reply ('txn_id': 'txn_6')
_MOCK_ID_RE = re.compile(r"""['"](\w*_id)['"]\s*:\s*['"]([^'"]*)['"]""")
_SEED_INSERT_RE = re.compile(r"INSERT\s+INTO\s+(\w+)\s*\(([^)]*)\)\s*VALUES\s*\((.*?)\)\s*(?:;|$|RETURNING|\|)",
                             re.IGNORECASE | re.DOTALL)


def _seed_unique_cols():
    """The live QA database's unique columns for the current card, or None (then `id` / `txn_id`
    alone are judged — the identities ONODE seeds store)."""
    try:
        from core.agent_context import get_issue_key
        from core.schema_gate import unique_columns
        return unique_columns(get_issue_key() or "")
    except Exception:  # noqa: BLE001
        return None


def _constant_seed_ids(pre: str, unique=None) -> list:
    """`table.col='value'` for every id column (`id`, `*_id`) an SQL seed fills with a constant —
    not empty/whitespace (a validation case), not one the same PreRequisites deletes first (a value
    that must be EXACTLY that, e.g. a 2-character id for a masking boundary, made idempotent)."""
    out = []
    for m in _SEED_INSERT_RE.finditer(pre or ""):
        table = m.group(1)
        cols = [c.strip().lower() for c in m.group(2).split(",")]
        vals = [v.strip() for v in re.split(r",(?=(?:[^']*'[^']*')*[^']*$)", m.group(3))]
        if len(cols) != len(vals):
            continue
        for c, v in zip(cols, vals):
            if not v.startswith("'") or "<dynamic_id>" in v:
                continue
            # only a column the database keeps UNIQUE can collide (orders.product_id = 'PROD-01' is a
            # reference to a product, shared on purpose); without the live schema: id / txn_id
            if unique is not None:
                if (table.lower(), c) not in unique:
                    continue
            elif c not in ("id", "txn_id"):
                continue
            raw = v.strip("'")
            if not raw.strip():
                continue
            if re.search(rf"DELETE\s+FROM\s+{re.escape(table)}\b[^;]*\b{re.escape(c)}\s*=\s*'{re.escape(raw)}'",
                         pre[:m.start()], re.IGNORECASE):
                continue
            out.append(f"{table}.{c}={v}")
    return out


# DDL in a row: ALTER / DROP / TRUNCATE / RENAME inside an `Execute SQL:` (never a payload string
# such as ONODE-4's "'; DROP TABLE passes;--", which is sent to the API, not to the database)
_ROW_DDL_RE = re.compile(r"Execute SQL\s*:[^|]*?\b((?:ALTER|DROP)\s+(?:TABLE|INDEX|SEQUENCE|SCHEMA|VIEW)\b[^;|]*"
                         r"|TRUNCATE\b[^;|]*)", re.IGNORECASE)


def _validate_no_schema_change(rows: list) -> list:
    """Deterministic gate: a row never changes the schema the parallel suite shares.

    ONODE-60 TC-016 and ONODE-61 TC-024 (16 Nov 2026) proved "the database throws → 500" with
    `Execute SQL: ALTER TABLE passes RENAME TO passes_fault_<dynamic_id>` and renamed it back in
    Teardown. For those milliseconds every other test's `passes` does not exist: ONODE-58's TC-011
    failed on `relation "passes" does not exist` twice and ONODE-61's QA round ended BLOCKED. A
    dynamic NAME does not make a rename this row's own — the table is everybody's."""
    errors = []
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            continue
        for field in ("PreRequisites", "Steps", "Post-Assertions", "Teardown"):
            m = _ROW_DDL_RE.search(_normalize_cell(row.get(field)) or "")
            if m:
                case_id = _normalize_cell(row.get("CaseID")) or f"row {i}"
                errors.append(
                    f"[{case_id}] {field} changes the SCHEMA the whole parallel suite shares: "
                    f"`{' '.join(m.group(1).split())[:90]}`. While it holds, every other test's table is "
                    f"gone — they fail at random (ONODE-61: three such rows, and another card's test died "
                    f"on \"relation passes does not exist\"). A fault only a broken database shows cannot be "
                    f"proven on the deployed QA stack: leave this row out, and if the contract puts that "
                    f"error at the acceptance layer end the round with \"BLOCKED: contract gap — <id> is a "
                    f"fault inside the service; it belongs to the unit layer\" so the designer moves it.")
                break
    return errors


def _validate_parallel_safe(rows: list) -> list:
    """Deterministic gate: a Post-Assertions query must be scoped to what THIS row created.

    ONODE-8's rows checked `SELECT count(*) FROM passes WHERE plate = 'AB1234' -> 0` to prove a
    rejected purchase wrote nothing — while three positive rows bought plate 'AB1234'. Run one at
    a time it passed; fully parallel, the count was 3. A query keyed on a constant asks about the
    whole shared database, not about this test. Key it on <dynamic_id> (`plate = 'P<dynamic_id>'`,
    `txn_id = 'txn_<dynamic_id>'`), the way seeds and teardowns already are."""
    errors = []
    unique, asked = None, False
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            continue
        # the id a Mock reply hands the system is STORED by it (the gateway's txn_id): a constant one
        # collides with every other row and every earlier run using it — under ONODE-23's UNIQUE
        # index the second parallel test gets 409 (8 Nov 2026: 11 delivered ONODE rows mock a
        # constant txn_id; the security stack held 55 rows in 9 duplicate groups)
        pre = _normalize_cell(row.get("PreRequisites")) or ""
        if "mock" in pre.lower():
            fixed = sorted({f"{k}={v!r}" for k, v in _MOCK_ID_RE.findall(pre)
                            if v.strip() and "<dynamic_id>" not in v})
            if fixed:
                case_id = _normalize_cell(row.get("CaseID")) or f"row {i}"
                errors.append(
                    f"[{case_id}] the Mock reply hands the system a constant id ({', '.join(fixed)}). The "
                    f"system stores it, so parallel tests (and every earlier run) share it and collide. "
                    f"Make it this row's own: 'txn_<dynamic_id>' — and expect the same value in the "
                    f"response and in the Post-Assertions. An empty or whitespace id (the validation "
                    f"case) stays as it is.")
        # the same rule for an id an SQL SEED stores (ONODE-46, 9 Nov 2026): ONODE-10 TC-006 seeded
        # txn_id 'txn_1'; a run that timed out never reached its teardown, the row stayed, and under
        # ONODE-23's UNIQUE index every later run of TC-006 failed on it — 7 delivered rows did this
        if not asked and "insert" in pre.lower():
            unique, asked = _seed_unique_cols(), True
        seeded = _constant_seed_ids(pre, unique)
        if seeded:
            case_id = _normalize_cell(row.get("CaseID")) or f"row {i}"
            errors.append(
                f"[{case_id}] the SQL seed stores a constant id ({', '.join(seeded[:4])}). A run that dies "
                f"before its teardown leaves that row behind, and a unique column then fails every later "
                f"run. Make it this row's own: 'txn_<dynamic_id>' — or, when the value must be EXACTLY "
                f"that (a length boundary such as 'ab'), delete it first in the same PreRequisites: "
                f"`Execute SQL: DELETE FROM passes WHERE txn_id = 'ab'; INSERT …`. Expect the same "
                f"value in the response and the Post-Assertions.")
        post = _normalize_cell(row.get("Post-Assertions")) or ""
        if "execute sql" not in post.lower():
            continue
        unscoped = [q.strip() for q in _SELECT_RE.findall(post) if "<dynamic_id>" not in q]
        if unscoped:
            case_id = _normalize_cell(row.get("CaseID")) or f"row {i}"
            errors.append(
                f"[{case_id}] Post-Assertions query is not scoped to this test: `{unscoped[0][:120]}`. "
                f"The suite runs fully parallel on a shared database, so a WHERE on a constant "
                f"(plate = 'AB1234', txn_id = 'txn_1') counts other tests' rows too. Give the "
                f"values this row creates a <dynamic_id> (in Steps and in any Mock reply) and "
                f"filter on it: `WHERE plate = 'P<dynamic_id>'`. A value that must break a LENGTH "
                f"bound still can — <dynamic_id> is an integer of at least one digit, so pad it "
                f"past the bound: 'LONG<dynamic_id>XXXXXX' is over 10 characters for every id "
                f"(ONODE-12 TC-011). Or, when the request is refused by validation before any "
                f"write, there is nothing to count — write `None` in Post-Assertions (and "
                f"Teardown) instead of a query.")
    return errors


_EXACT_COUNT_RE = re.compile(r"'(?:marked|released|processed|updated|count|total)'\s*:\s*([1-9]\d*)")


def _check_sweep_flush(issue_key: str, rows: list) -> list:
    """A GLOBAL sweep may NEVER assert an exact count — assert YOUR rows' transition instead.

    The endpoint scans the whole table, so rows another card's tests left behind land in the same
    number. And a test cannot "flush first": PreRequisites (the seed) always run BEFORE Steps, so
    a clearing call would release the very row the case just seeded. The only assertion that holds
    on a shared database is the SCOPED one: `released` is present, and
    `SELECT ... WHERE id = <dynamic_id>` shows the transition. Only fires when the contract itself
    declares the sweep GLOBAL, so ordinary endpoints are unaffected."""
    try:
        from core.tools.apollo_client import get_design_contract
        contract = get_design_contract(issue_key) or {}
    except Exception:
        return []
    rules = " ".join(str(r) for r in contract.get("business_rules", []))
    if "GLOBAL" not in rules.upper():
        return []
    errors = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        case_id = _normalize_cell(row.get("CaseID")) or "?"
        expected = _normalize_cell(row.get("ExpectedResult")) or ""
        steps = _normalize_cell(row.get("Steps")) or ""
        m = _EXACT_COUNT_RE.search(expected)
        post = _normalize_cell(row.get("Post-Assertions")) or ""
        seeds = bool(_INSERT_RE.search(_normalize_cell(row.get("PreRequisites")) or ""))
        if m:
            field = m.group(0).split("'")[1]
            errors.append(
                f"[{case_id}] asserts the exact count {m.group(0)} from a GLOBAL sweep — rows left "
                f"by OTHER cards' tests are swept in the same call, so the number is flaky by "
                f"construction, and the case cannot clear them first (PreRequisites seed BEFORE "
                f"Steps run, so a clearing call would release this case's own row). Assert "
                f"PRESENCE only: HTTP 200 OK. JSON contains {{'{field}'}} — then prove the work in "
                f"Post-Assertions scoped to the ids this case seeded, e.g. Execute SQL: SELECT "
                f"status FROM <table> WHERE id = <dynamic_id> -> Expected: <new state>.")
        if seeds and "<dynamic_id>" not in post:
            errors.append(
                f"[{case_id}] a GLOBAL-sweep case that seeds rows must prove the outcome in "
                f"Post-Assertions SCOPED by <dynamic_id> — the response count alone cannot show "
                f"that YOUR row is the one that changed.")
    return errors


def _validate_row_schema(filename: str, rows: list) -> list:
    """Every row's PreRequisites/Teardown SQL must hit tables/columns that EXIST in the project DB.
    Same gate Prometheus applies to the contract's setup/teardown (core.schema_gate) — a test design
    seeded against an invented table (`INSERT INTO bookings ... expired`, PLRS-13) passes every
    LLM-side check and only dies later, inside the robot run."""
    try:
        m = re.search(rf"({TICKET_KEY})", os.path.basename(filename))
        if not m:
            return []
        from core.schema_gate import (load_live_schema, load_fk_map, check_sql,
                                      check_fk_completeness, augment_schema, schema_changes_for)
        schema = load_live_schema(m.group(1))
        if schema is None:
            return []
        # migration ritual: the contract may declare columns that only exist after Hermes applies
        # its schema_changes at deploy — test rows may seed those columns already (PLRS-26)
        schema = augment_schema(schema, schema_changes_for(m.group(1)))
        fk_map = load_fk_map(m.group(1))
        errors = []
        for i, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                continue
            case_id = _normalize_cell(row.get("CaseID")) or f"row {i}"
            for col in ("PreRequisites", "Teardown", "Post-Assertions"):
                errors += check_sql(_normalize_cell(row.get(col)), f"[{case_id}] {col}", schema)
            # a database-rule row's Steps ARE its SQL (ONODE-12 TC-014 inserted into a `currency`
            # column passes does not have — it would fail on the wrong error and prove nothing).
            # API-call Steps are left alone: their bodies are not SQL.
            steps = _normalize_cell(row.get("Steps"))
            if _is_direct_sql(steps):
                errors += check_sql(steps, f"[{case_id}] Steps", schema)
            # each row is its OWN batch: its seeds must create every FK parent they reference
            errors += check_fk_completeness(_normalize_cell(row.get("PreRequisites")),
                                            f"[{case_id}] PreRequisites", fk_map)
            errors += _check_explicit_ids(row, case_id)
        errors += _check_sweep_flush(m.group(1), rows)
        return errors
    except Exception:
        return []   # never block a save on gate infrastructure


def _load_contract(ticket: str):
    """The card's design contract as the KB serves it (None when unpublished or unreachable).
    Athena's workspace is the QA repo; the contract lives in the DEV repo (.olympus/contracts/)
    and reaches her through the KB — the same door ask_apollo uses (core/contract_store.py)."""
    from core.tools.apollo_client import get_design_contract
    return get_design_contract(ticket)


def _declared_amend_cases(ticket: str) -> list:
    """`modifies.cases` from the ticket's design contract — the cases this card may rewrite."""
    try:
        contract = _load_contract(ticket)
        if not isinstance(contract, dict):
            return []
        modifies = contract.get("modifies") or {}
        return list(modifies.get("cases") or [])
    except Exception as e:  # noqa: BLE001
        logger.warning(f"could not read `modifies` for {ticket}: {e}")
        return []


def _without_covers(rows) -> list:
    return [{k: v for k, v in r.items() if k != "Covers"} if isinstance(r, dict) else r
            for r in (rows or [])]


# The rows of a REFUSED save, per file, for this round: the test designer's working draft.
# ONODE-50 r3 (9 Nov 2026): a full save rewrote TC-013/TC-014 as browser rows and added TC-018; it
# was refused for one error in TC-018; she re-sent TC-018 alone — a partial save, merged onto
# origin/main — and the two rewrites vanished without a word. She reported them done; gate 2
# approved; the suite stayed red on the old rows. A fix to one row of a refused save builds on
# that save, the way a person fixing a reviewer's comment does.
_DRAFTS: dict = {}


def _draft_key(filename: str) -> tuple:
    from core.agent_context import get_issue_key
    return (str(get_issue_key() or ""), os.path.basename(str(filename)))


def _empty_file_errors(filename: str, contract) -> list:
    """Why a test design may NOT be left with no row ([] = it may): only a contract that exists
    and puts no obligation at the acceptance layer lets every row go."""
    if not contract:
        return [f"retiring every row of {filename} needs the card's Design Contract to show it has "
                f"no acceptance obligation — no contract was readable, so the file keeps its rows."]
    from core.test_obligations import obligations
    acc = [o.id for o in obligations(contract) if o.acceptance]
    if acc:
        return [f"retiring every row of {filename} leaves the contract's acceptance ids {acc} with no "
                f"QA row — retire only the rows whose obligations left the acceptance layer."]
    return []


def _merge_partial_amendment(filename: str, rows):
    """A save that carries only SOME of a delivered file's rows is a PARTIAL amendment: the rows
    it carries replace their CaseIDs, every other delivered row is kept VERBATIM from origin/main
    (its order too). (rows, note). ONODE-29 r10 (7 Nov 2026): amending one row of ONODE-12.csv,
    the model re-typed all 25, TC-023 drifted in the re-typing, three saves were refused for the
    drift and the round ended BLOCKED — a row nobody meant to touch. A save that carries every
    CaseID (or new ones) is a whole-file save as before; a file with no delivered version too."""
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        return rows, ""
    # {"CaseID": "TC-001", "retire": true} drops a delivered row — the one way a row leaves the
    # file. ONODE-35 r3 (8 Nov 2026): the contract moved the rows' obligations to the unit layer,
    # the rows could be neither kept (Covers: only unit ids) nor removed (a partial save restores
    # every row it does not carry). The amend-scope check still decides WHETHER it may go: a
    # removed row the card does not declare in `modifies.cases` is refused like a changed one.
    retire = {_normalize_cell(r.get("CaseID")) for r in rows
              if str(r.get("retire") or r.get("Retire") or "").strip().lower() in ("true", "1", "yes")}
    rows = [r for r in rows if _normalize_cell(r.get("CaseID")) not in retire]
    ticket = filename[:-4] if filename.endswith(".csv") else filename
    try:
        from core.artifact_diff import delivered_rows
        prev, found = delivered_rows(settings.AGENT_WORKSPACE, f"test_designs/{ticket}.csv")
    except Exception:  # noqa: BLE001 — no baseline readable = a whole-file save
        return rows, ""
    draft = _DRAFTS.get(_draft_key(filename))
    if draft:
        # a retired row leaves the DRAFT too. ONODE-78 (20 Nov 2026): four rows her first save added
        # were refused; leaving them out kept them (this merge), and `retire` was applied only to
        # delivered rows — no way at all to drop a row she had added, so the round ended BLOCKED.
        draft = [r for r in draft if _normalize_cell(r.get("CaseID")) not in retire]
        draft_ids = [_normalize_cell(r.get("CaseID")) for r in draft]
        given = {_normalize_cell(r.get("CaseID")): r for r in rows}
        if (given or retire) and (len(given) < len(draft_ids) or retire):
            merged = [given.get(cid, dict(r)) for cid, r in zip(draft_ids, draft)]
            merged += [given[cid] for cid in given if cid not in set(draft_ids)]
            merged = [{k: v for k, v in r.items() if k in CSV_COLUMNS} for r in merged]
            gone = f"; {sorted(retire)} retired" if retire else ""
            return merged, (f"ℹ️ partial save onto your REFUSED save's rows (your draft): "
                            f"{sorted(c for c in given if c in set(draft_ids))} replaced there{gone}; every "
                            f"other row as you last sent it — not reset to origin/main. A row leaves only "
                            f"with {{\"CaseID\": …, \"retire\": true}}")
    if not found or not prev:
        return rows, ""
    prev_ids = [_normalize_cell(r.get("CaseID")) for r in prev]
    given = {_normalize_cell(r.get("CaseID")): r for r in rows}
    if retire:
        kept = [(cid, r) for cid, r in zip(prev_ids, prev) if cid not in retire]
        merged = [given.get(cid, dict(r)) for cid, r in kept]
        merged += [given[cid] for cid in given if cid not in set(prev_ids)]
        merged = [{k: v for k, v in r.items() if k in CSV_COLUMNS} for r in merged]
        gone = sorted(c for c in retire if c in set(prev_ids))
        return merged, (f"ℹ️ amendment: {gone} retired, {sorted(c for c in given if c in set(prev_ids))} "
                        f"replaced, the other delivered row(s) kept verbatim from origin/main")
    if not given or len(given) >= len(prev_ids):
        return rows, ""
    # fewer rows than delivered = an amendment: known CaseIDs replace their row, unknown ones are
    # ADDED at the end (r11: adding one row to a 25-row file meant re-typing all 25, and the reply
    # was cut at the output cap four times)
    merged = [given.get(cid, dict(r)) for cid, r in zip(prev_ids, prev)]
    added = [cid for cid in given if cid not in set(prev_ids)]
    merged += [given[cid] for cid in added]
    replaced = sorted(cid for cid in given if cid in set(prev_ids))
    # the delivered rows keep only the columns the writer knows (a BOM-folded or stray column
    # would otherwise travel into the new file)
    merged = [{k: v for k, v in r.items() if k in CSV_COLUMNS} for r in merged]
    return merged, (f"ℹ️ partial amendment: {replaced} replaced, {added} added, the other "
                    f"{len(prev) - len(replaced)} delivered row(s) kept verbatim from origin/main")


def _endpoint_patterns(contract) -> list:
    """[(METHOD, compiled path regex)] for every HTTP endpoint this contract and the project's
    delivered contracts declare. A `{param}` / `:param` segment matches any one segment."""
    from core.test_obligations import HTTP_METHODS
    contracts = [contract or {}]
    m = re.search(rf"({TICKET_KEY})", str((contract or {}).get("ticket") or ""))
    if m:
        try:
            from core.contract_store import delivered_contracts
            contracts += [c for _k, c, _w in delivered_contracts(m.group(1).split("-")[0])]
        except Exception:  # noqa: BLE001
            pass
    from core.test_obligations import _HTTP_CALL
    pairs = set()
    for c in contracts:
        for e in (c or {}).get("endpoints") or []:
            if isinstance(e, dict):
                pairs.add((str(e.get("method") or "").strip().upper(), str(e.get("path") or "").strip()))
        # a route a contract names in its text ("POST /fees/quote (ONODE-1) is untouched") is real too:
        # the oldest routes have no contract on main of their own
        try:
            pairs.update((mm.upper(), pp) for mm, pp in _HTTP_CALL.findall(json.dumps(c, ensure_ascii=False)))
        except Exception:  # noqa: BLE001
            pass
    try:   # the deploy's own health route (GET /health on ONODE)
        from core.roles import declared_project
        from core.tools.project_manifest import for_card
        _k = str((contract or {}).get("ticket") or "")
        hp = str(((for_card(declared_project(_k) or {}, _k) or {}).get("deploy") or {}).get("health_path") or "")
        if hp.startswith("/"):
            pairs.add(("GET", hp))
    except Exception:  # noqa: BLE001
        pass
    out = []
    for meth, path in pairs:
        if meth not in HTTP_METHODS or not path.startswith("/"):
            continue
        segs = [r"[^/]+" if re.fullmatch(r"\{[^}]*\}|:\w+|<[^>]*>|\*", s) else re.escape(s)
                for s in path.split("?")[0].rstrip(".").strip("/").split("/")]
        out.append((meth, re.compile("^/" + "/".join(segs) + "/?$")))
    return out


def _validate_row_endpoints(rows: list, contract) -> list:
    """artifact.rows_reach_the_interface (24 Dec 2026, ONODE-95): a row that expects an HTTP answer
    must get it from an endpoint the project declares. ONODE-95's rows "ran the quarantine script",
    "read the changelog", "ran the Liquibase rollback" and "ran the unit suite", each expecting HTTP
    200 — the tester found no such route (404 on all four) and disputed ten rows. A row whose Steps
    call no endpoint, or call one no contract declares, is refused; a row expecting 404/405 may call
    an unknown path on purpose (unmatched routes, ONODE-66). Fail-open when nothing is declared."""
    from core.test_obligations import _HTTP_CALL
    declared = _endpoint_patterns(contract)
    if not declared:
        return []
    errors = []
    for i, row in enumerate(rows or [], start=1):
        if not isinstance(row, dict):
            continue
        expected = _normalize_cell(row.get("ExpectedResult"))
        statuses = [int(s) for s in re.findall(r"\bHTTP\s*([1-5]\d\d)\b", expected)]
        if not statuses:
            continue                      # a screen / page / SQL row: not an HTTP answer
        case = _normalize_cell(row.get("CaseID")) or f"row {i}"
        calls = _HTTP_CALL.findall(_normalize_cell(row.get("Steps")))
        if not calls:
            errors.append(
                f"[{case}] ExpectedResult is an HTTP answer but its Steps call no endpoint (no 'METHOD /path'). "
                f"QA reaches the service only through its deployed interface — it cannot run an operator "
                f"script, read a repo file or run a unit suite. Call a declared endpoint, or, if the obligation "
                f"this row covers cannot be observed through one, end the round with 'BLOCKED: contract gap' "
                f"naming the id, so the designer moves it to the unit layer.")
            continue
        unknown_ok = all(s in (404, 405) for s in statuses)
        for meth, path in calls:
            p = re.sub(r"<[^>]*>|\{\{[^}]*\}\}", "x", path.split("?")[0].rstrip(".")) or "/"
            if not any(meth == dm and rx.match(p) for dm, rx in declared) and not unknown_ok:
                errors.append(
                    f"[{case}] Steps call {meth} {path}, which no contract of this project declares (this card's "
                    f"or a delivered one). A row cannot invent a route — call one the app serves, or, if what the "
                    f"row must prove is not reachable over HTTP, end with 'BLOCKED: contract gap' naming the id.")
    return errors


_COUNT_SQL = re.compile(r"SELECT\s+count\(\s*\*\s*\)\s+FROM\s+(\w+)\s+WHERE\s+(.+?)\s*->\s*Expected", re.I | re.S)


def _validate_shared_key_counts(rows: list) -> list:
    """artifact.counts_see_every_call (25 Dec 2026, ONODE-60 TC-022 under ONODE-94): a row whose Steps
    make two or more calls may leave several rows in one table under the SAME key (both gateway calls
    carried txn-<id>). TC-022 asserted `count(*) FROM payment_attempts WHERE txn_id = … AND outcome =
    'MISMATCH' -> 1` and nothing else of that table: a narrowed count proves one row is there, never
    what the OTHER call's row says now — and updateOutcome was rewriting every row of the txn_id. The
    fixed row added the count by the key alone (2) and the SUCCESS row (1), and the bug went red the
    same run. Refused: in a multi-call row, a count narrowed beyond its key (`WHERE k = '…' AND c = …`)
    with no count of the same table by that key alone. Over 982 delivered rows this names one other."""
    errors = []
    for i, row in enumerate(rows or [], start=1):
        if not isinstance(row, dict):
            continue
        steps = _normalize_cell(row.get("Steps"))
        if len(re.findall(r"\bCall\s+(?:GET|POST|PUT|PATCH|DELETE)\b", steps)) < 2:
            continue
        counts = []
        for seg in re.split(r";\s*(?=Execute SQL)", _normalize_cell(row.get("Post-Assertions"))):
            m = _COUNT_SQL.search(seg)
            if m:
                conds = [" ".join(c.split()).lower() for c in re.split(r"\s+AND\s+", m.group(2), flags=re.I)]
                counts.append((m.group(1).lower(), conds))
        case = _normalize_cell(row.get("CaseID")) or f"row {i}"
        seen = set()
        for table, conds in counts:
            if len(conds) < 2 or not re.match(r"[\w.]+\s*=\s*'", conds[0]):
                continue
            key = conds[0]
            if (table, key) in seen or any(t == table and c == [key] for t, c in counts):
                continue
            seen.add((table, key))
            errors.append(
                f"[{case}] Steps make more than one call, and Post-Assertions count {table} only WHERE {key} "
                f"AND {' AND '.join(conds[1:])}. Every call may write its own {table} row under that key; a count "
                f"narrowed beyond the key proves one row exists, never what the other call's row says now (ONODE-60 "
                f"TC-022 hid a bug that rewrote every row of the txn_id). Add `Execute SQL: SELECT count(*) FROM "
                f"{table} WHERE {key} -> Expected: <every row this case leaves>`, and count each row the other "
                f"call should have left (e.g. its outcome).")
    return errors


def _row_errors(filename: str, rows: list, contract) -> list:
    """Every save-time validator over `rows` — one list, so an amendment can be judged as a delta."""
    errors = _validate_rows(rows)
    error_contract = (contract or {}).get("error_contract")
    error_contract = error_contract if isinstance(error_contract, list) else []
    # this CSV is the acceptance layer — rows cite what they prove
    errors += _validate_covers(filename, rows, contract)
    # a DB check asks about THIS test's rows, never the whole table
    errors += _validate_parallel_safe(rows)
    errors += _validate_no_schema_change(rows)
    # a constraint row names a constraint the deploy really applies
    errors += _validate_constraint_rows(rows, contract)
    # a stub is on a path the app is declared to call
    errors += _validate_mock_paths(filename, rows, contract)
    # an HTTP answer comes from an endpoint the project declares (artifact.rows_reach_the_interface)
    errors += _validate_row_endpoints(rows, contract)
    # a multi-call row counts the table by its key alone, not only one call's row (artifact.counts_see_every_call)
    errors += _validate_shared_key_counts(rows)
    # a screen row drives only testIDs Iris's ui declares; what a covered state HIDES is asserted hidden
    errors += _validate_screen_testids(rows, contract)
    errors += _validate_screen_hides(rows, contract)
    errors += _validate_screen_values(rows, contract)
    errors += _validate_state_rows(rows, contract)
    # a Layout row: one viewport, the measurable vocabulary, declared ids (artifact.layout_rows)
    errors += _validate_layout_rows(rows, contract)
    if error_contract:
        # error rows match the contract verbatim; every declared error (not unit-only) is covered
        errors += _validate_error_contract(rows, error_contract, contract)
        errors += _validate_error_coverage(rows, _acceptance_errors(contract, error_contract))
        errors += _validate_env_gated_endpoints(rows, error_contract)
        # an env-gated error must NOT be asserted positively (the suite cannot set env)
        errors += _validate_env_gated(rows, error_contract)
    # seed/cleanup SQL matches the project's real schema
    errors += _validate_row_schema(filename, rows)
    return errors


def _check_amend_scope(filename: str, rows, final_content: str, detail: dict = None) -> str:
    """"" when the save is in scope, or the rejection message naming what it would break.

    Fails OPEN whenever the delivered baseline cannot be fetched. A card that cannot reach
    origin/main is not evidence of a violation, and refusing work because git is unreachable
    would be the same mistake as blocking a robot run because a dry-run tool is missing.

    `detail` (a dict), when given, receives what the verdict rests on: the delivered rows, the
    CaseIDs changed or removed out of scope, and the problem lines — so the save can put those
    rows back in the draft and report scope and validation in ONE refusal.
    """
    ticket = filename[:-4] if filename.endswith(".csv") else filename
    try:
        from core.artifact_diff import (check_amend_scope, delivered_rows, diff_by_key,
                                        rows_by_case_id)
        rel = f"test_designs/{ticket}.csv"
        prev, found = delivered_rows(settings.AGENT_WORKSPACE, rel)
        if not found:
            return ""
        new_rows = rows if rows is not None else list(
            csv.DictReader(io.StringIO(final_content)))
        # `Covers` is a label on the case, not the case: tagging a delivered row with the id it
        # always proved does not rewrite it (and pre-Covers CSVs have no such column at all)
        d = diff_by_key(rows_by_case_id(_without_covers(prev)),
                        rows_by_case_id(_without_covers(new_rows)))
        # the rows this save may change: the file's own card's `modifies.cases` plus what the
        # CURRENT card's `modifies.cards[<file's card>]` declares — ONODE-23 amends ONODE-12's
        # rows in ONODE-23's own round (core/amend_scope, 6 Nov 2026)
        from core.agent_context import get_issue_key
        from core.amend_scope import allowed_cases
        # (rows a QA run disputed are admitted inside allowed_cases — core/amend_scope.disputed_for)
        allowed = allowed_cases(ticket, get_issue_key() or ticket, _load_contract)
        problems = check_amend_scope(d, allowed)
        if detail is not None:
            ok = {str(a).strip() for a in (allowed or []) if str(a).strip()}
            detail.update(ticket=ticket, prev=prev, problems=problems,
                          out_of_scope=[k for k in list(d.get("modified", [])) + list(d.get("removed", []))
                                        if k not in ok])
    except Exception as e:  # noqa: BLE001 — a broken check must not block a valid save
        logger.warning(f"amend-scope check unavailable: {e}")
        return ""

    if not problems:
        return ""
    listed = "\n".join(f"  - {p}" for p in problems)
    return (
        f"❌ This save rewrites test cases that were already DELIVERED for {ticket} "
        f"(they are on origin/main), and the card does not declare them.\n{listed}\n\n"
        + (_SCOPE_ADVICE.format(ticket=ticket) if rows is not None else
           # raw CSV text has no draft to put rows back into: the old advice still holds there
           "Re-read the delivered CSV and reproduce those rows EXACTLY, changing only what this "
           "card is about; a row that genuinely must change is declared by the design contract "
           "(`modifies.cases`), not by the test designer."))


# What a refused amendment is told to do (16 Nov 2026). It used to say "re-read the delivered CSV
# and reproduce those rows EXACTLY": retyping twenty rows byte for byte is how they drift, and the
# record of what rounds cost shows it — 52 tries on ONODE, the same refusal two and three times
# in a row (ONODE-12: TC-015/TC-016 twice more after the first). A save has kept unsent delivered
# rows verbatim since 7 Nov; the advice never said so. Now the save puts those rows back itself
# (the draft) and says what is left to do.
_SCOPE_ADVICE = (
    "Those rows are back AS DELIVERED in your draft, and every other row is kept as you sent it "
    "— do not retype them and leave them out of your next save. What is left, one of:\n"
    "  1) you have rows to add, or rows you ARE allowed to change: call save_test_design with "
    "just those rows (it builds on the draft; a row you leave out stays as it is — one row is "
    "enough to save the draft);\n"
    "  2) you have nothing to add or change: the delivered file already stands. Finish with "
    "task_complete, its summary starting \"NOTHING TO DELIVER: already delivered\";\n"
    "  3) a delivered row above genuinely must change (the card retires the rule it tests, or "
    "corrects it): that is a decision for the design contract, not for the test designer. End "
    "the round naming the cases and why; Prometheus declares them with "
    "\"modifies\": {{\"cases\": [\"TC-003\", \"TC-007\"]}} — or, when it is ANOTHER card's "
    "behaviour change that makes them stale, that card's contract declares "
    "\"modifies\": {{\"cards\": {{\"{ticket}\": [...]}}}} — and then the save goes through.")


def _restored_draft(rows: list, detail: dict) -> list:
    """`rows` with every delivered row the save changed or removed OUT OF SCOPE put back as
    delivered, in the delivered order; the rows she may change and the rows she added stay hers."""
    bad = set(detail.get("out_of_scope") or [])
    prev = [r for r in (detail.get("prev") or []) if isinstance(r, dict)]
    prev_ids = [_normalize_cell(r.get("CaseID")) for r in prev]
    mine = {_normalize_cell(r.get("CaseID")): r for r in rows if isinstance(r, dict)}
    out = []
    for cid, row in zip(prev_ids, prev):
        if cid in bad:
            out.append({k: v for k, v in row.items() if k in CSV_COLUMNS})
        elif cid in mine:
            out.append(mine[cid])           # a delivered row left out on purpose (declared) stays out
    out += [r for cid, r in mine.items() if cid not in set(prev_ids)]
    return out


def _fetch_main_quietly() -> None:
    """Bring origin/main up to date in Athena's clone (refs only; never the working tree). The
    round that most needs to know a file is delivered is the one right after its PR merged."""
    if str(os.getenv("RECORD_HISTORY", "1")).strip().lower() in ("0", "false", "no", ""):
        return                      # an eval's round (its conversation is not kept): no network
    try:
        import subprocess
        if os.path.isdir(os.path.join(settings.AGENT_WORKSPACE, ".git")):
            from core.tools.git_ops import fetch_origin
            fetch_origin(settings.AGENT_WORKSPACE, "main", timeout=30)
    except Exception:  # noqa: BLE001 — a stale answer is still an answer
        pass


def _delivered_stands(key: str) -> tuple:
    """(True, "") when the card's CSV on origin/main already cites every acceptance id of its
    contract; (False, why) otherwise. The machine check behind "nothing to deliver": a round may
    end without a PR on its own word only when the delivered file is shown to cover the contract."""
    try:
        from core.artifact_diff import delivered_rows
        prev, found = delivered_rows(settings.AGENT_WORKSPACE, f"test_designs/{key}.csv")
        if not found or not prev:
            return False, "there is no delivered test design for this card on origin/main"
        gaps = [e for e in _validate_covers(f"{key}.csv", prev, _contract_for_file(f"{key}.csv"))
                if e.startswith("Acceptance ids no row covers")]
        return (not gaps), "; ".join(gaps)[:700]
    except Exception as e:  # noqa: BLE001 — cannot be shown = not shown
        return False, f"the delivered file could not be checked ({e})"


def _delivered_brief(key: str) -> str:
    """The first-message paragraph when this card's test design is ALREADY on origin/main ("" when
    it is not, or no clone can say).

    Why (16 Nov 2026): in 23 of the 32 recorded Athena rounds that met the amend-scope refusal,
    she had re-typed the delivered file — 14, 16, 21 rows "CHANGED" — after one
    to six validation refusals on rows she was never allowed to touch. Nothing had told her the
    file existed until a save was refused for it."""
    try:
        from core.artifact_diff import delivered_rows
        from core.amend_scope import allowed_cases
        _fetch_main_quietly()
        prev, found = delivered_rows(settings.AGENT_WORKSPACE, f"test_designs/{key}.csv")
        ids = [_normalize_cell(r.get("CaseID")) for r in prev if isinstance(r, dict)] if found else []
        ids = [i for i in ids if i]
        if not ids:
            return ""
        allowed = sorted({str(a).strip() for a in (allowed_cases(key, key, _load_contract) or []) if str(a).strip()}
                         & set(ids))
    except Exception:  # noqa: BLE001 — no brief is a weaker round, never a crash
        return ""
    span = f"{ids[0]} … {ids[-1]}" if len(ids) > 3 else ", ".join(ids)
    may = (f"In THIS file the contract (and any QA dispute) lets this round change: {', '.join(allowed)}."
           if allowed else
           f"In THIS file nothing lets this round change a delivered row (`modifies.cases` names none): "
           f"in test_designs/{key}.csv you may only ADD rows.")
    # Everything above is about THIS card's file. ONODE-60 (16 Nov 2026): the contract declared
    # `modifies.cards: {ONODE-12: [TC-004]}`, the task named that row as this round's work, and this
    # paragraph — then worded for every delivered row — said "you may only ADD rows … a save that
    # changes it is refused". She did not try: "the save gate refuses a change to a delivered row".
    # The row stayed, gate 2 let it pass, and the suite went red on it after the merge.
    others = _cross_card_rows(key)
    other_lines = ("\n- OTHER cards' rows are a separate matter and they ARE this round's work: the contract's "
                   "`modifies.cards` declares " + "; ".join(f"test_designs/{k}.csv: {', '.join(v)}" for k, v in others)
                   + ". Amend exactly those rows, each in its own file (a save of that file carrying only those "
                     "rows) — that save is allowed, and leaving such a row as delivered leaves a red test on main."
                   ) if others else ""
    return (f"\n\n## 📦 {key}'s test design is ALREADY DELIVERED — this round amends it, it does not rewrite it\n"
            f"test_designs/{key}.csv is on origin/main with {len(ids)} rows ({span}). They passed review.\n"
            f"- Read it first (read_file test_designs/{key}.csv). Do NOT retype it: a save that carries "
            f"only SOME rows keeps every other delivered row verbatim, so send only the rows you add or change.\n"
            f"- {may}\n"
            f"- A delivered row leaves the file only with {{\"CaseID\": \"<id>\", \"retire\": true}}, and only "
            f"when it is one of the rows above.\n"
            f"- A delivered row of THIS file that is NOT listed but must change is a contract gap: end the round "
            f"naming it (Prometheus declares it in `modifies.cases`). A save that changes it is refused.\n"
            f"- If the delivered rows already cover every acceptance id, there is nothing to save in this file: "
            f"say so in task_complete."
            f"{other_lines}")


def _cross_card_rows(key: str) -> list:
    """[(OTHER-KEY, [CaseIDs])] the card's contract declares in `modifies.cards` ([] when none)."""
    try:
        from core.amend_scope import cross_cards
        return sorted((k, [str(x) for x in v]) for k, v in cross_cards(_load_contract(key) or {}).items() if v)
    except Exception:  # noqa: BLE001
        return []


def _save_refused_this_round(history: list) -> bool:
    """Did a save_test_design answer in this round's history refuse the rows? (the evidence a
    BLOCKED verdict rests on)"""
    for m in history or []:
        c = str(m.get("content") or "") if isinstance(m, dict) else ""
        if m.get("role") == "user" and "save_test_design" in c[:400] and (
                "CSV Validation Failed" in c or "rewrites" in c or "NOT RUN" in c[:200] or "[ERROR]" in c[:200]):
            return True
    return False


def save_test_design(filename: str, content) -> str:
    """Saves Test Scenarios to the QA Repo as CSV.
    Accepts a JSON array of test-case objects (preferred — system does the CSV escaping)
    or raw CSV text (legacy fallback). Validates before saving."""
    try:
        if not filename.endswith('.csv'): filename += ".csv"

        target_dir = settings.TEST_DESIGN_DIR
        # `filename` is a BASENAME — it is joined onto TEST_DESIGN_DIR, which already ends in
        # test_designs/. A model that has just READ 'test_designs/PLRS-104.csv' naturally passes
        # the path it read, and the join then writes test_designs/test_designs/PLRS-104.csv: a
        # file nobody looks at, reported as saved, with the diff line claiming "new — no previous
        # version" because the real one is untouched. Take the basename and the mistake is
        # impossible rather than merely discouraged.
        filename = os.path.basename(filename.replace("\\", "/"))
        full_path = os.path.join(target_dir, filename)

        os.makedirs(os.path.dirname(full_path), exist_ok=True)

        if isinstance(content, list):
            rows, parse_error = content, None
        else:
            rows, parse_error = _parse_rows(str(content))

        if parse_error:
            return f"❌ CSV Validation Failed (1 error(s)). Fix ALL issues and call save_test_design again:\n  - {parse_error}"
        _retiring = {_normalize_cell(r.get("CaseID")) for r in (rows if isinstance(rows, list) else [])
                     if isinstance(r, dict)
                     and str(r.get("retire") or r.get("Retire") or "").strip().lower() in ("true", "1", "yes")}
        rows, _partial_note = _merge_partial_amendment(filename, rows)
        if _partial_note:
            print(_partial_note)

        # ── GUARDRAIL: validate before saving ──────────────────────────
        if rows is not None:
            contract = _contract_for_file(filename)
            # AN AMENDMENT IS JUDGED BY WHAT IT CHANGES (artifact_diff.delta_errors) — the same rule
            # gate 2 follows. ONODE-32 (7 Nov 2026): amending one row of ONODE-8.csv, the save ran
            # today's validators over the whole file and refused it for 14 legacy rows written
            # before the parallel-safety rule existed; the amend-scope gate forbade touching them.
            # Errors the delivered file already had are the file's, not this save's.
            ticket_rel = f"test_designs/{os.path.basename(filename)}"
            try:
                from core.artifact_diff import delivered_rows, delta_errors
                prev_rows, prev_found = delivered_rows(settings.AGENT_WORKSPACE, ticket_rel)
            except Exception:  # noqa: BLE001
                prev_rows, prev_found = [], False
            try:
                from core.agent_context import get_issue_key as _gik
                from core.amend_scope import allowed_cases as _allowed
                _ticket = filename[:-4] if filename.endswith(".csv") else filename
                _declared = _allowed(_ticket, _gik() or _ticket, _load_contract)
            except Exception:  # noqa: BLE001 — nothing declared readable = judge by delta alone
                _declared = []
            if not rows and _retiring:
                # EVERY row retired: the file keeps its header and no row. ONODE-80 (19 Dec 2026): a
                # dependency-bump card whose contract puts every obligation at unit still had one
                # delivered row citing B8; {"CaseID": "TC-001", "retire": true} merged to an empty
                # list and "Test case list is empty" refused it three times — the one row could
                # leave by no means at all. Allowed only when the contract has no acceptance
                # obligation: an empty file for a card QA must prove is still a gap.
                validation_errors = _empty_file_errors(filename, contract)
                case_count = 0
                final_content = None if validation_errors else _rows_to_csv([])
            else:
                validation_errors = delta_errors(lambda rs: _row_errors(filename, rs, contract),
                                                 prev_rows if prev_found and prev_rows else None, rows,
                                                 always=_declared)
                # a value the ui marks dynamic THIS round is judged on every row of the card's own file, delivered
                # ones too (DECO-86 r14: TC-004/TC-008 kept 'เจอ 3 ชิ้น' verbatim from main; the picture review
                # then looked for a 3 the masked list hides)
                try:
                    from core.agent_context import get_issue_key as _gik2
                    if (_gik2() or "") and os.path.basename(filename) == f"{_gik2()}.csv":
                        validation_errors += [e for e in _validate_screen_values(rows, contract)
                                              if e not in validation_errors]
                except Exception:  # noqa: BLE001
                    pass
                case_count = len(rows)
                final_content = None if validation_errors else _rows_to_csv(rows)
        else:
            # Legacy path: raw CSV text
            clean_content = str(content).replace("```csv", "").replace("```", "").strip()
            lines = [line for line in clean_content.splitlines() if line.strip()]
            final_content = "\n".join(lines)
            validation_errors = _validate_csv(final_content)
            case_count = max(len(lines) - 1, 0)

        if validation_errors:
            # ONE REPORT (16 Nov 2026). The amend-scope check used to run only AFTER validation
            # passed, so a round that had re-typed the delivered file fixed its validation errors
            # one refusal at a time — ONODE-12: four, ONODE-23: six — and only then learned it
            # was never allowed to touch those rows. Scope is judged now, the out-of-scope rows
            # go back as delivered in the draft, and validation is re-judged on what is left.
            _scope_part = ""
            if rows is not None:
                _detail = {}
                _scope_msg = _check_amend_scope(filename, rows, "", detail=_detail)
                if _scope_msg and _detail.get("out_of_scope"):
                    rows = _restored_draft(rows, _detail)
                    validation_errors = delta_errors(
                        lambda rs: _row_errors(filename, rs, contract),
                        prev_rows if prev_found and prev_rows else None, rows, always=_declared)
                    _DRAFTS[_draft_key(filename)] = [dict(r) for r in rows]
                    if not validation_errors:
                        from core.guard_fires import fired   # OLY-52
                        fired("tool.amend_scope", "block")
                        return _scope_msg
                    _scope_part = (
                        "── delivered rows this save changed without the card declaring them "
                        "(they are on origin/main) ──\n"
                        + "\n".join(f"  - {p}" for p in _detail.get("problems") or []) + "\n"
                        + _SCOPE_ADVICE.format(ticket=_detail.get("ticket") or "") + "\n")
                else:
                    _DRAFTS[_draft_key(filename)] = [dict(r) for r in rows]
            error_list = "\n".join(f"  - {e}" for e in validation_errors)
            from core.guard_fires import fired   # OLY-52 (its sub-validators are not told apart yet)
            fired("artifact.test_rows", "block", detail=f"{len(validation_errors)} error(s)")
            if _scope_part:
                fired("tool.amend_scope", "block")
            return (
                f"❌ CSV Validation Failed ({len(validation_errors)} error(s)"
                + (" in your own rows, and this save also rewrote DELIVERED rows" if _scope_part else "")
                + f"). Fix ALL issues and call save_test_design again:\n{error_list}\n"
                + _scope_part +
                f"(Nothing was saved. Your rows are kept as a draft: a save that carries only the "
                f"rows you fix builds on this draft, so your other changes stay.)"
            )
        _DRAFTS.pop(_draft_key(filename), None)
        # ───────────────────────────────────────────────────────────────

        # BLAST RADIUS — what this regenerate actually did to the previous version. Computed
        # BEFORE the overwrite, and never blocking: the point is that a card meant to add three
        # rows cannot silently rewrite the eighteen already delivered without anyone noticing.
        from core.artifact_diff import diff_by_key, format_diff, read_csv_rows, rows_by_case_id
        _prev_rows = read_csv_rows(full_path)
        _diff_line = ""
        try:
            _new_rows = rows if rows is not None else list(
                __import__("csv").DictReader(io.StringIO(final_content)))
            _diff_line = format_diff(
                "Change vs the previous version",
                diff_by_key(rows_by_case_id(_prev_rows), rows_by_case_id(_new_rows)),
                baseline_existed=bool(_prev_rows))
        except Exception as de:  # noqa: BLE001 — reporting must never fail a valid save
            logger.warning(f"diff report unavailable: {de}")

        # AMEND SCOPE (layer 3) — layer 1 above only REPORTS, against whatever is on disk. This
        # blocks, and against what was DELIVERED: the version on origin/main. A card may add
        # freely; to change or drop a case that already merged, its contract has to say so.
        _scope_detail = {}
        scope_error = _check_amend_scope(filename, rows, final_content, detail=_scope_detail)
        if scope_error:
            from core.guard_fires import fired   # OLY-52
            fired("tool.amend_scope", "block")
            if rows is not None and _scope_detail.get("out_of_scope"):
                # what the refusal says is true: those rows are back as delivered in the draft,
                # and the rows she was allowed to change or add are kept
                _DRAFTS[_draft_key(filename)] = [dict(r) for r in _restored_draft(rows, _scope_detail)]
            return scope_error

        with open(full_path, "w", encoding="utf-8", newline='') as f:
            f.write(final_content)

        # ── AUTO-DELIVERY (deterministic): gates passed → commit+push+PR happens HERE, zero
        # LLM steps. PLRS-15: the CSV was done but Athena burned the rest of her 25 steps on
        # the git dance (PR before commit, wrong branch) — mechanical choreography belongs to
        # code, not the model. ─────────────────────────────────────────────────────────────
        ticket = filename[:-4]
        delivery = []
        try:
            from core.tools.git_ops import run_git_cmd
            branch = run_git_cmd("git rev-parse --abbrev-ref HEAD",
                                 cwd=settings.AGENT_WORKSPACE).strip()
            if branch in ("main", "master", "production", "HEAD"):
                import uuid as _uuid
                branch = f"feature/{ticket}-Athena-auto_{_uuid.uuid4().hex[:8]}"
                run_git_cmd(f"git checkout -b {branch}", cwd=settings.AGENT_WORKSPACE)
                delivery.append(f"🌿 was on a protected branch → created {branch}")
            delivery.append(str(git_commit(f"Add test design for {ticket}")))
            delivery.append(str(git_push()))
            delivery.append(str(create_pr(
                f"Add test cases for {ticket}",
                f"Test design for {ticket} ({case_count} cases) — auto-delivered by "
                f"save_test_design after all validation gates passed.")))
        except Exception as ge:
            delivery.append(f"⚠️ Auto-delivery failed: {ge} — deliver manually: "
                            f"git_commit → git_push → create_pr.")

        # KB SYNC IS PART OF DELIVERY, NOT A SEPARATE ERRAND. sync_test_pipeline had no trigger at
        # all — someone had to remember — and on 2026-08-04 six cards' CSVs had never reached the
        # graph. The dashboard then reported "352/352 pass" for three consecutive Jenkins builds
        # that actually ran 364, 412 and 432, because the ingest silently skips a result whose
        # TestCase node does not exist. Best-effort and loud: a failed sync must not lose a CSV
        # that is already saved and pushed, but it must never look like it worked.
        try:
            from tools.sync_test_pipeline import sync_test_pipeline
            res = sync_test_pipeline(ticket, full_path)
            ok = res.get("success") if isinstance(res, dict) else bool(res)
            delivery.append(f"🕸️ KB sync: {'OK' if ok else '⚠️ DEGRADED — ' + str(res)[:200]}")
        except Exception as se:
            delivery.append(f"🕸️ KB sync: ⚠️ DEGRADED — {str(se).splitlines()[0][:200]}. The CSV is "
                            f"saved and pushed; run tools/sync_test_pipeline for {ticket} before "
                            f"trusting the dashboard's test counts.")

        return (f"✅ Test Design Saved: {full_path} ({case_count} test cases)\n"
                + (_diff_line + "\n" if _diff_line else "")
                + "\n".join(delivery)
                + "\n👉 Delivery (commit+push+PR) was AUTOMATIC. If a PR URL appears above, the "
                  "job is DONE — call task_complete now.")
    except Exception as e:
        return f"❌ Error Saving CSV: {e}"


# ==============================================================================
# 🧩 TOOL REGISTRY & SCHEMAS (Added)
# ==============================================================================

from core.tools.apollo_client import ask_apollo

TOOLS = {
    "get_jira_issue": get_jira_issue,
    "ask_apollo": ask_apollo,
    "list_files": list_files,
    "read_file": read_file,
    "git_setup_workspace": git_setup_workspace,
    "git_commit": git_commit,
    "git_push": git_push,
    "create_pr": create_pr,
    "git_pull": git_pull,
    "git_refresh_auth": git_refresh_auth,
    "save_test_design": save_test_design
}

# ✅ FIX 2: เพิ่ม Schema Verification เหมือน Hephaestus
TOOL_SCHEMAS = {
    "get_jira_issue": {
        "required": ["issue_key"],
        "description": "Fetches details of a JIRA issue."
    },
    "git_setup_workspace": {
        "required": ["issue_key"],
        "optional": ["base_branch", "agent_name", "job_id"],  # Injectable args
        "description": "Clones repo and checks out branch."
    },
    "save_test_design": {
        "required": ["filename", "content"],
        "description": "Saves CSV content to the test design folder."
    },
    "git_commit": {
        "required": ["message"],
        "description": "Commits changes."
    },
    "git_push": {
        "required": [],
        "optional": ["branch_name"],
        "description": "Pushes changes to remote."
    },
    "git_pull": {
        "required": [],
        "optional": ["branch_name"],
        "description": "Pulls latest changes."
    },
    "git_refresh_auth": {
        "required": [],
        "description": "Re-applies GitHub token to local git config. Use when push/pull fails with auth error."
    },
    "create_pr": {
        "required": ["title"],
        "optional": ["body", "base_branch", "head_branch"],
        "description": "Creates a GitHub Pull Request."
    },
    "list_files": {
        "required": [],
        "optional": ["directory"],
        "description": "Lists files."
    },
    "read_file": {
        "required": ["file_path"],  # ใช้ชื่อ argument ให้ตรงกับ function จริง
        "description": "Reads file content."
    },
    "task_complete": {
        "required": [],
        "optional": ["summary"],
        "description": "Marks task as finished."
    }
}


from core.guard_runtime import run_tool  # noqa: E402  (guardrails run from the role file)

ARG_ALIASES = {"read_file": {"path": "file_path"}, "list_files": {"path": "directory"}}


def execute_tool_dynamic(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if tool_name not in TOOLS:
        # บอกรายการ tool ที่มีจริง — กัน agent วนเดาชื่อ tool มั่ว (git_add, shell_command ฯลฯ)
        return {"success": False,
                "output": (f"Error: Unknown tool '{tool_name}'. The ONLY valid tools are: "
                           f"{', '.join(sorted(TOOLS.keys()))}. "
                           f"Note: git_commit already stages ALL files (no git_add needed); "
                           f"git_push takes no arguments.")}

    # A name the model keeps reaching for is taken as the tool's own (15 Nov 2026). The record of
    # what rounds cost (python -m core.worked --costly ONODE) put this first: read_file(path=…) and
    # list_files(path=…) were refused 68 times in 45 days, each a whole turn, for a different word.
    for alias, real in ARG_ALIASES.get(tool_name, {}).items():
        if alias in args and real not in args:
            args = {**{k: v for k, v in args.items() if k != alias}, real: args[alias]}

    # ✅ Schema Validation Logic
    if tool_name in TOOL_SCHEMAS:
        schema = TOOL_SCHEMAS[tool_name]
        valid_keys = set(schema.get("required", []))
        if "optional" in schema:
            valid_keys.update(schema["optional"])

        # Check unknown args
        unknown_args = set(args.keys()) - valid_keys
        if unknown_args:
            return {
                "success": False,
                "output": f"[ERROR] Invalid arguments: {list(unknown_args)}. Allowed: {list(valid_keys)}"
            }

        # Check missing args
        missing = [k for k in schema.get("required", []) if k not in args]
        if missing:
            return {"success": False, "output": f"[ERROR] Missing required arguments: {missing}"}

    try:
        func = TOOLS[tool_name]
        raw_result = str(func(**args))
        is_success = is_success_output(raw_result)
        clean_output = raw_result.replace("✅", "[SUCCESS]").replace("❌", "[ERROR]")
        return {"success": is_success, "output": clean_output}
    except Exception as e:
        return {"success": False, "output": f"Error executing {tool_name}: {str(e)}"}


# ==============================================================================
# 🧠 SYSTEM PROMPT (Athena V3 - Skill Files + Structured Rows)
# ==============================================================================
JSON_BLOCK_START = "```" + "json"
JSON_BLOCK_END = "```"


def _load_skill_files() -> str:
    """Compose the business-rule sections of the system prompt from markdown skill files.
    QA rules live in agents/athena/skills/*.md (loaded in filename order) so they can be
    edited without touching code. Protocol sections (tools, delivery format, workflow)
    stay in code because they are coupled to the parser and tool registry."""
    skills_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skills")
    sections = []
    if os.path.isdir(skills_dir):
        for fname in sorted(os.listdir(skills_dir)):
            if fname.endswith(".md"):
                with open(os.path.join(skills_dir, fname), encoding="utf-8") as f:
                    # normalize CRLF — git autocrlf บน Windows อาจแปลงไฟล์ตอน checkout
                    text = f.read().replace("\r\n", "\n").strip()
                    if text:
                        sections.append(text)
    if not sections:
        raise RuntimeError(f"No skill files found in {skills_dir} — Athena cannot build its system prompt.")
    return "\n\n".join(sections)


SKILL_RULES = _load_skill_files()

# identity (agents/athena/role.md body) + the generated role card — see core/roles.py
from core.roles import prompt_head as _prompt_head  # noqa: E402
_ROLE_HEAD = _prompt_head("Athena")

SYSTEM_PROMPT = f"""
{_ROLE_HEAD}

{SKILL_RULES}

*** 🛠️ TOOL SIGNATURES (STRICT) ***
You MUST use these exact argument names:
1. `get_jira_issue(issue_key)`
2. `ask_apollo(query)` — fetch the machine-checked Design Contract, e.g.
   `ask_apollo("PLRS-55-DESIGN")`. The CONTRACT is the source of truth for error strings,
   response shapes and computed values; the Jira ticket is background. They are not the same:
   the ticket states the goal, the contract states the exact values your ExpectedResult must
   assert, and only the contract has been machine-verified against rules_code.
3. `git_setup_workspace(issue_key)`
4. `save_test_design(filename, content)` — ⚡ on success it AUTO-delivers: commit + push +
   create_pr happen inside the tool. When the result shows a PR URL, your NEXT action is
   `task_complete` — do NOT call any git tool yourself.
   📝 AMENDING A DELIVERED CSV (a revision, or another card's file): send ONLY the rows you change
   or add — the tool keeps every other delivered row verbatim from origin/main. Re-typing a whole
   delivered file is how replies get CUT at the output limit and how untouched rows drift.
   A delivered row the card declares in `modifies.cases` that must LEAVE the file (its
   obligations moved to the unit layer) is sent as `{{"CaseID": "TC-001", "retire": true}}`.
5. `git_commit(message)` — fallback only (auto-delivery failed)
6. `git_push()` — fallback only; call with NO arguments (auto-detects the current branch). NEVER pass a branch name.
7. `create_pr(title, body)` — fallback only; auto-detects the current branch as the PR head.
8. `git_pull()` — call with NO arguments (auto-detects current branch). Use if push fails.

*** ⚡ CONTENT DELIVERY RULE (CRITICAL — DO NOT VIOLATE) ***
NEVER put the test cases inside the action's `content` field, and NEVER output raw CSV text.
WHY: large content inside the action JSON SILENTLY BREAKS the action parser — the action is lost and the file is never saved. The system converts your JSON array into the final CSV file and handles ALL escaping.

The action JSON MUST contain ONLY `filename`. Put ALL test cases in ONE {JSON_BLOCK_START} block BELOW the action, as a JSON array of objects (standard double-quoted JSON keys/strings; single quotes only for JSON snippets INSIDE field text):

**✅ CORRECT FORMAT:**
{{ "action": "save_test_design", "args": {{ "filename": "SCRUM-30.csv" }} }}

{JSON_BLOCK_START}
[
  {{
    "CaseID": "TC-001",
    "TestType": "Positive",
    "Description": "Verify API creates order successfully",
    "PreRequisites": "Execute SQL: INSERT INTO users (id, status) VALUES (<dynamic_id>, 'ACTIVE'); Mock POST /external/payment/charge to return HTTP 200 with JSON {{'status': 'SUCCESS', 'txn_id': 'mock_txn_888'}}",
    "Steps": "Call POST /api/v1/checkout with JSON {{'user_id': <dynamic_id>, 'product_id': 'PROD-01', 'amount': 1500.00}}",
    "ExpectedResult": "HTTP 201 Created. JSON contains {{'order_status': 'COMPLETED'}}",
    "Post-Assertions": "Execute SQL: SELECT count(*) FROM orders WHERE user_id = <dynamic_id> -> Expected: 1",
    "Teardown": "Execute SQL: DELETE FROM orders WHERE user_id = <dynamic_id>; DELETE FROM users WHERE id = <dynamic_id>;",
    "Covers": "B1, W2"
  }}
]
{JSON_BLOCK_END}

**❌ WRONG FORMAT (causes silent failure — file never saved):**
{{ "action": "save_test_design", "args": {{ "filename": "SCRUM-30.csv", "content": [...] }} }}

*** 🛡️ ERROR HANDLING STRATEGIES (GIT) ***
- **IF `git_push` or `git_pull` FAILS with "invalid credentials" / "Authentication failed"**:
  1. Call `git_refresh_auth()` to re-apply the token.
  2. Retry the push/pull immediately.
- **IF `git_push` FAILS with "non-fast-forward" / "rejected"**:
  1. Call `git_pull()` to sync changes.
  2. Call `git_push()` AGAIN to retry.
  3. Only then, proceed to `create_pr`.
- **NEVER** pass a branch name to `git_push`/`git_pull`/`create_pr`. The branch is already created and checked out by `git_setup_workspace`; these tools auto-detect it.

*** ⚡ WORKFLOW (STRICT ORDER) ***
1. `get_jira_issue` -> Wait for result.
2. `git_setup_workspace` -> Wait for result.
3. Before calling `save_test_design`: read ALL sections of the Jira ticket (Acceptance Criteria, Edge Cases, Security, Boundary, Idempotency, etc.).
   If the Jira contains a "📊 Test Coverage Summary" table, count the TOTAL expected cases and verify your JSON array has EXACTLY that many objects.
   Do NOT call `save_test_design` with a partial set — ALL sections must be included in ONE call.
4. `save_test_design` (MUST include the JSON block with ALL test case objects) -> Wait for result.
   If result contains "❌ CSV Validation Failed", fix ALL listed errors and retry `save_test_design` immediately.
5. `git_commit` -> Wait for result.
6. `git_push` -> Wait for result.
7. `create_pr` -> Wait for result.
8. `task_complete`.

RESPONSE FORMAT (JSON ONLY + MARKDOWN BLOCK):
{{ "action": "tool_name", "args": {{ ... }} }}
"""


# ==============================================================================
# 🧩 HELPER: ROBUST PARSERS
# ==============================================================================

def extract_test_rows_block(text: str) -> str:
    """Extract the JSON array of test-case objects from the LLM output (fenced or bare)."""
    for block in reversed(re.findall(r"```(?:json)?\s*\n(.*?)```", text, re.DOTALL)):
        block = block.strip()
        if block.startswith("[") and "CaseID" in block:
            return block

    # Fallback: bare (unfenced) array anywhere in the text
    decoder = json.JSONDecoder()
    for m in re.finditer(r"\[", text):
        try:
            obj, end = decoder.raw_decode(text, m.start())
        except Exception:
            continue
        if isinstance(obj, list) and obj and isinstance(obj[0], dict) and "CaseID" in obj[0]:
            return text[m.start():end]
    return ""


def extract_csv_block(text: str) -> str:
    """Extract CSV content precisely."""
    csv_matches = re.findall(r"```csv\n(.*?)```", text, re.DOTALL)
    if csv_matches:
        return csv_matches[-1].strip()

    # Skip the ```python block: rules-as-code asks for one in the SAME reply, and this fallback
    # takes the LAST non-action block — which is that one. Its lines then reach the legacy CSV
    # parser and come back as "[    start_time = payload.get(...)] Has 1 columns, expected 8",
    # 67 of them, with no hint that the wrong block was picked. PLRS-55: Athena re-sent the same
    # reply until max_steps trying to satisfy an error about code it was told to include.
    matches = re.findall(r"```(\w+)?\n(.*?)```", text, re.DOTALL)
    for lang, content in reversed(matches):
        cleaned = content.strip()
        if (lang or "").lower() == "python":
            continue
        if cleaned.startswith("def ") or "payload.get(" in cleaned:
            continue                      # an unfenced/mislabelled rules block
        if not (cleaned.startswith("{") and "action" in cleaned):
            return cleaned
    return ""


# ==============================================================================
# 🚀 MAIN LOOP (Athena Version)
# ==============================================================================
# =============================================================================
# 🧭 THE LOOP AS A GRAPH — shared runtime in core/loop_graph.py (every agent, 1 Nov 2026)
# =============================================================================
# The `for step in range(max_steps):` body below was lifted VERBATIM into _turn(); its exits
# became exceptions (Done / Halt / Next) and the state is packed back from locals in one place.
# A round halted by an external cause (LLM outage, token cap, crash, kill) resumes at the same
# turn: run_athena_task(task, job_id=<old>, resume=True). See core/loop_graph.py.
from core.loop_graph import Done, Halt, Next, pack_locals  # noqa: E402
from core.loop_graph import run_loop as _run_loop, checkpoint_state as _checkpoint_state  # noqa: E402

_PR_URL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")


def _delivered_pr(text: str) -> bool:
    """True when a tool's output shows the PR exists — created now or already open."""
    t = str(text or "")
    return "✅ PR Created" in t or "PR already exists" in t or _PR_URL.search(t) is not None


_STATE_KEYS = ('history', 'final_result', 'pr_created', '_already_delivered', 'no_action_turns', 'max_no_action', 'consecutive_save_rejects', 'max_save_rejects')
_EXTRA_KEYS = ()


def checkpoint_state(job_id: str) -> dict:
    """The saved state of a job (empty dict if none) — for tooling and evals."""
    return _checkpoint_state("athena", _turn, _STATE_KEYS, job_id, _EXTRA_KEYS)


def _initial_state(task: str, job_id: str, max_steps: int) -> dict:
    final_result = None  # สำหรับเก็บผลลัพธ์สุดท้ายส่งคืน Worker (เดิมตั้งก่อน try — ย้ายมาอยู่กับ state)
    # TEST OBLIGATIONS: the acceptance ids this CSV must cite in `Covers`, and the unit ids it must
    # not re-prove (core/test_obligations) — save_test_design holds the rows to the same list
    _obl = ""
    _km = re.search(rf"({TICKET_KEY})", task or "")
    if _km:
        try:
            from core.test_obligations import brief as _obl_brief
            _c = _load_contract(_km.group(1))
            _obl = _obl_brief(_c, "acceptance")
            # ...and the other cards' delivered rows this card rewrites (core/amend_scope)
            from core.amend_scope import brief as _amend_brief
            _obl += _amend_brief(_c, _km.group(1), "design")
        except Exception:  # noqa: BLE001 — no brief is a weaker round, never a crash
            _obl = ""
        # ...and whether this card's own CSV is already on origin/main: then the round AMENDS it
        _obl += _delivered_brief(_km.group(1))
    history = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": task + (f"\n\n{_obl}" if _obl else "")}
    ]

    pr_created = False  # 🛡️ DoD gate: ห้าม task_complete จนกว่า create_pr จะสำเร็จจริง

    # กันเรียกซ้ำแบบไม่มีอะไรเปลี่ยน (SCRUM-64) — guardrail loop.repeat_call, รันจาก role file
    # ผ่าน core/guard_runtime (state ของมันอยู่ใน guard_state ของ graph)
    _already_delivered = False   # save ถูกปฏิเสธเพราะเคสถูกส่งมอบไปแล้ว (SCRUM-64)
    no_action_turns = 0
    max_no_action = int(os.getenv("MAX_NO_ACTION_TURNS", "3"))
    consecutive_save_rejects = 0
    max_save_rejects = int(os.getenv("ATHENA_MAX_INTERVENTIONS", "8"))
    st = {k: v for k, v in locals().items() if k in _STATE_KEYS}
    st.update(step=0, max_steps=max_steps, job_id=job_id, done=False, result=None, halted=None)
    return st


def _turn(st: dict) -> dict:
    """One turn of the loop — the body of the old `for step in range(max_steps):`."""
    st = dict(st)
    st["halted"] = None
    history = st["history"]
    final_result = st["final_result"]
    pr_created = st["pr_created"]
    _already_delivered = st["_already_delivered"]
    no_action_turns = st["no_action_turns"]
    max_no_action = st["max_no_action"]
    consecutive_save_rejects = st["consecutive_save_rejects"]
    max_save_rejects = st["max_save_rejects"]
    step = st["step"]
    max_steps = st["max_steps"]
    job_id = st["job_id"]
    _advance = True   # a halted turn did not happen: it is replayed on resume, not counted
    try:
        print(f"\n🔄 Thinking (Step {step + 1})...")
        # ทุก save ที่โดน reject = ร่าง JSON เต็มชุด (~6KB) ค้างใน history — PLRS-24 วน 4 ร่าง
        # ก็บวมแล้ว; บีบช่วงกลางเหลือ digest เหมือน Hephaestus/Artemis
        from core.history_trim import compact_history
        history = compact_history(history, agent="Athena")
        try:
            content = query_qwen_with_retry(
                history,
                agent="Athena",
                temperature=0.0,
                think=False
            )
        except LLMQueryError as e:
            raise Halt(f"LLM query failed after retries: {e}")

        print(f"🤖 Athena: {content[:100].replace(os.linesep, ' ')}...")

        # Clean and Extract
        content_cleaned = sanitize_json_input(content)
        tool_calls = _extract_all_jsons(content_cleaned)

        if not tool_calls:
            # ⚡ Recovery: embedding test cases in the action JSON breaks the parser
            if 'save_test_design' in content and ('CaseID' in content):
                fn_match = re.search(r'"filename"\s*:\s*"([^"]+\.csv)"', content)
                if fn_match:
                    payload = extract_test_rows_block(content) or extract_csv_block(content)
                    if not payload and 'CaseID,TestType,' in content:
                        idx = content.find('CaseID,TestType,')
                        if idx >= 0:
                            lines_out = []
                            for line in content[idx:].splitlines():
                                s = line.strip()
                                if not s or s.startswith(('}', '"}')):
                                    if lines_out:
                                        break
                                else:
                                    lines_out.append(line.rstrip())
                            payload = "\n".join(lines_out)
                    if payload:
                        tool_calls = [{"action": "save_test_design", "args": {
                            "filename": fn_match.group(1), "content": payload
                        }}]
                        print("📝 [Recovery] Reconstructed save_test_design from raw content.")

        if not tool_calls:
            if "complete" in content.lower() or "completed" in content.lower():
                print("ℹ️ Athena likely finished thinking without explicit tool call.")
            # NO-PROGRESS CAP. A turn that produces no tool call moves nothing; a RUN of them
            # is a stuck agent, and max_steps is far too generous a place to notice. PLRS-55:
            # Athena repeated "I need to fetch the design contract via ask_apollo … I don't see
            # ask_apollo in my tool list" for twenty straight turns and died at max_steps —
            # 26 calls, 924k input tokens, two tool executions. Three is enough to tell a
            # pause from a loop.
            no_action_turns += 1
            if no_action_turns >= max_no_action:
                print(f"❌ FAILED: {no_action_turns} turns with no tool call — the agent is not "
                      f"progressing (it usually means the prompt asks for something it has no "
                      f"tool for). Ending the round instead of burning the step budget.")
                raise Done(f"❌ Stalled: {no_action_turns} consecutive turns produced no tool call.")
            # PUSH BACK, don't just wait. Athena's PLRS-76 round reasoned correctly — it saw
            # that three file-state edge cases collapse into one runnable test — and then
            # deliberated the trade-off for three turns and died with nothing written. The
            # earlier version appended the reply and looped in silence, so the model had no
            # reason to stop weighing and start acting. Prometheus has said this for a while;
            # Athena now says it too.
            history.append({"role": "assistant", "content": content})
            # The other shape: the reply was CUT OFF inside the rows block, so the action JSON
            # at the end never arrived. PLRS-97 died this way — 25 turns, 4 tool calls, the
            # last reply truncated mid-row at TC-018. Telling that model to "respond with one
            # action JSON" makes it resend the same too-long reply forever.
            if "```" in content and '"CaseID"' in content and not content.rstrip().endswith("}"):
                hint = ("Your reply was CUT OFF inside the rows block — it ended mid-row, so "
                        "the action JSON never arrived. The block does not fit in one reply.\n"
                        "Shorten the ROWS, not the coverage:\n"
                        "  • PreRequisites is the biggest cost. A user who must log in is "
                        "created by signing up through the endpoint (one sentence), never a "
                        "chain of INSERTs.\n"
                        "  • Reuse one seed sentence across rows by referring to it "
                        "('same seed as TC-001, plus …') instead of repeating the SQL.\n"
                        "  • Put the action JSON on the FIRST line of your reply, before the "
                        "block, so it survives even if the block is truncated.")
            else:
                hint = ("You produced no action. If you are weighing a trade-off, DECIDE it now "
                        "and write it down in the row's Description instead of continuing to "
                        "weigh it — an imperfect design that ships beats a perfect one that is "
                        "never emitted. Respond with exactly ONE action JSON and nothing else.")
            history.append({"role": "user", "content": hint})
            raise Next()
        no_action_turns = 0

        step_outputs = []
        task_finished = False

        # Execute Tools
        for tool_call in tool_calls:
            action = tool_call.get("action")
            args = tool_call.get("args", {})

            # ✅ แก้ไขจุดที่ทำให้ Result เป็น None
            if action == "task_complete":
                # ทางออกที่ซื่อสัตย์: บางรอบ "ไม่มีอะไรให้ส่งมอบ" จริงๆ — เคสจริง SCRUM-37
                # (25 ส.ค.): เคสเทสถูกส่งมอบไปแล้วบน main และการ์ดไม่ได้ประกาศ modifies.cases
                # ตัว save จึงปฏิเสธอย่างถูกต้อง ไม่มี PR ให้เปิด แต่ DoD gate บังคับต้องมี PR
                # ก่อนจบงาน → agent ที่วินิจฉัยถูกแล้วกลับติดกับ ต้องวนจนหมด step
                # (กล่องแบบเดียวกับที่ไล่ปิดมาทั้งวัน) ⇒ ยอมให้จบได้ ถ้ารายงานตรงกับสิ่งที่
                # เครื่องมือเพิ่งบอก และติดป้ายให้ chain รู้ว่า "ไม่มีของใหม่" ไม่ใช่ "สำเร็จ"
                _sum = str(args.get("summary") or args.get("result") or "")
                # GATE 2'S ADVISOR questioned rows of a CSV gate 2 already approved: answering
                # "the row is right" is a finish with no save and no PR — when the summary answers
                # EVERY questioned row (core/advisor_notes, 18 Nov 2026). Gate 2 judges the file
                # again either way, so a wrong note costs a round and never a wrong CSV.
                from core.advisor_notes import CHECKED as _ADV_CHECKED, checked_exit as _adv_exit
                _task0 = str(history[1].get("content") or "") if len(history) > 1 else ""
                _adv_ok, _adv_why = _adv_exit(_task0, _sum)
                if not pr_created and _adv_ok:
                    task_finished = True
                    final_result = "ℹ️ " + _ADV_CHECKED + " — " + _sum.strip()
                    step_outputs.append(f"Task Completed: {final_result}")
                    print("ℹ️ Athena answered the advisor's notes: every questioned row kept, with its reason")
                    break
                if not pr_created and _adv_why:
                    step_outputs.append("❌ REJECTED: " + _adv_why)
                    continue
                _says_nothing = re.search(
                    r"already (been )?delivered|duplicate|no changes? (are )?needed"
                    r"|modifies\.cases|nothing to deliver|already stands", _sum, re.IGNORECASE)
                # …and a round told up front that the file is delivered (the 📦 brief) may reach
                # the same verdict with NO save refused first — on evidence, not on its word: the
                # delivered CSV must cite every acceptance id of the contract (16 Nov 2026).
                if not pr_created and _says_nothing and not _already_delivered:
                    from core.agent_context import get_issue_key as _key_now
                    _task_key = re.search(rf"({TICKET_KEY})", str(history[1].get("content") or "")
                                          if len(history) > 1 else "")
                    _stands, _why = _delivered_stands(
                        _key_now() or (_task_key.group(1) if _task_key else ""))
                    if _stands:
                        _already_delivered = True
                    elif _why.startswith("Acceptance ids"):
                        step_outputs.append(
                            "❌ REJECTED: the delivered test design does not cover this contract yet, so "
                            "\"nothing to deliver\" is not true. " + _why + "\nSend those rows with "
                            "save_test_design (only the new rows — the delivered ones stay as they are).")
                        continue
                if not pr_created and _already_delivered and _says_nothing:
                    task_finished = True
                    final_result = ("ℹ️ NOTHING TO DELIVER — " + _sum.strip())
                    step_outputs.append(f"Task Completed: {final_result}")
                    print("ℹ️ Athena finished with 'nothing to deliver' (save refused as "
                          "already-delivered) — no PR expected")
                    break
                # 🛡️ DoD gate: เคยเกิด agent หลุด chat mode แล้วจบงานปลอมทั้งที่ยังไม่ push/PR
                # BLOCKED ON THE CONTRACT is an honest finish too, when a save was refused in this
                # round (the refusal is the evidence). Half a dozen gates end their message with
                # "end the round with BLOCKED: contract gap — …", and this branch then answered
                # "You have NOT created a Pull Request yet": ONODE-66 (16 Nov 2026) — she said
                # BLOCKED nine times, correctly, was refused nine times and ran out of steps; the
                # chain reads the BLOCKED text (_blocked_on_contract) only from a round that ENDS.
                if not pr_created and re.search(r"\bBLOCKED\b", _sum) and re.search(
                        r"contract gap|prometheus|modifies\.cases", _sum, re.IGNORECASE):
                    if _save_refused_this_round(history):
                        task_finished = True
                        final_result = "⛔ " + _sum[_sum.index("BLOCKED"):].strip()
                        step_outputs.append(f"Task Completed: {final_result}")
                        print("⛔ Athena finished BLOCKED on the contract — no PR expected; the designer hears it")
                        break
                    step_outputs.append(
                        "❌ REJECTED: BLOCKED rests on a refusal, and no save_test_design was refused in "
                        "this round. Send the rows you would deliver with save_test_design first — if the "
                        "contract really stops them, the refusal says so, and then BLOCKED is accepted.")
                    continue
                if not pr_created:
                    print("🚫 blocked task_complete: no successful create_pr yet")
                    step_outputs.append(
                        "❌ REJECTED: You have NOT created a Pull Request yet — the task is NOT done.\n"
                        "Your commit exists only locally. Do EXACTLY this, one action per turn:\n"
                        "1. { \"action\": \"git_push\", \"args\": {} }   (no branch name — it auto-detects)\n"
                        "2. { \"action\": \"create_pr\", \"args\": { \"title\": \"...\", \"body\": \"...\" } }\n"
                        "3. Only after PR Created succeeds, call task_complete.\n"
                        "Do NOT invent other tools. Do NOT give manual instructions — YOU must run the actions."
                    )
                    continue
                task_finished = True
                # ถ้า AI ส่ง args ว่างมา ให้พยายามดึง content ก่อนหน้ามาเป็น summary
                result_summary = args.get("summary") or args.get("result")
                if not result_summary:
                    result_summary = "Task completed successfully (No explicit summary provided)."

                final_result = result_summary
                step_outputs.append(f"Task Completed: {result_summary}")
                break

            # --- 💉 MIDDLEWARE INJECTION (System Overrides) ---
            if action == "git_setup_workspace":
                args["job_id"] = job_id
                current_agent = getattr(settings, "CURRENT_AGENT_NAME", "Athena")
                args["agent_name"] = current_agent
                print(f"💉 System Injected: agent_name='{current_agent}', job_id='{job_id}'")

            # ⚡ Content Detachment Logic (always prefer markdown block — inline content breaks the action parser)
            if action == "save_test_design":
                detached = extract_test_rows_block(content) or extract_csv_block(content)
                if detached:
                    args["content"] = detached
                    print("📝 Extracted test cases from Markdown block.")
                elif "content" not in args or len(str(args.get("content", ""))) < 10:
                    # A reply CUT at the output cap leaves an unclosed fence; the save then sees no
                    # rows and the model re-sends the identical oversized reply. ONODE-29 (7 Nov 2026):
                    # 7 turns of a 28-row CSV cut at 8192 output tokens, nothing counted, nothing said.
                    if _looks_truncated(content):
                        print("⚠️ the reply was cut at the output limit — the JSON block never closed")
                        from core.parser import typed_long_value
                        _run = typed_long_value(content)
                        step_outputs.append(
                            "Error: your reply was CUT at the output limit — the ```json block never closed, so "
                            "no rows reached the tool. Do not resend the same reply. "
                            + (f"It ended inside a run of {_run[1]} × {_run[0]!r}: a long value was being TYPED "
                               f"out. Never type it — write it by its length in the row, e.g. "
                               f"`reason = '{_run[0]}' × 201 characters`; the test script builds the string. "
                               if _run else "")
                            + "Send FEWER rows: amend "
                            "only the file you change (another card's CSV needs only that file), and never "
                            "re-emit a CSV that is already delivered on origin/main.")
                    else:
                        print("⚠️ Warning: No test case content found in markdown.")
                        step_outputs.append("Error: Test case content missing from Markdown block below the action JSON.")
                    consecutive_save_rejects += 1
                    if consecutive_save_rejects >= max_save_rejects:
                        raise Done(f"❌ Stalled: {consecutive_save_rejects} consecutive save_test_design "
                                   f"attempts with no rows reaching the tool"
                                   + (" (the replies are cut at the output limit)" if _looks_truncated(content) else "") + ".")
                    continue

                # 🧾 GATE 1 — Rules-as-code (authority หลัก): exec กฎที่ model เขียนจาก ticket
                # แล้วตรวจ expected values ของทุก row ด้วยการรันจริง (เลขจากเครื่อง ไม่ใช่หัว model)
                # ผ่านเมื่อไหร่ rows ถูกยืนยันแล้ว — worksheet เป็นแค่ rationale ไม่ต้อง audit ซ้ำ
                rules_code = _extract_rules_block(content)
                if rules_code:
                    rc_rows, _ = _parse_rows(args.get("content", ""))
                    rc_errors = _run_rules_check(rules_code, rc_rows or [])
                    if rc_errors:
                        print(f"🚫 Rules-as-code check failed ({len(rc_errors)} error(s)).")
                        error_list = "\n".join(f"  - {e}" for e in rc_errors)
                        step_outputs.append(
                            f"❌ Rules-As-Code Check Failed ({len(rc_errors)} error(s)). "
                            f"The rows were NOT saved.\n{error_list}\n"
                            f"Correct the rows (or the rules function if IT misreads the ticket), "
                            f"then call save_test_design again with the SAME format: rules block + "
                            f"full JSON block."
                        )
                        continue
                    print("🧾 Rules-as-code check passed — expected values verified by execution.")
                else:
                    # 🧮 GATE 1 (fallback เมื่อไม่มี rules block) — machine-check worksheet
                    # จับ arithmetic/consistency slips ที่ model เขียนเองแล้วไม่เห็น
                    ws_errors = _validate_worksheet(content)
                    if ws_errors:
                        print(f"🚫 Worksheet validation failed ({len(ws_errors)} error(s)).")
                        error_list = "\n".join(f"  - {e}" for e in ws_errors)
                        step_outputs.append(
                            f"❌ Worksheet Validation Failed ({len(ws_errors)} error(s)). "
                            f"Your derivation worksheet contradicts itself — the rows were NOT saved.\n"
                            f"{error_list}\n"
                            f"Fix the worksheet lines AND the affected rows, then call save_test_design "
                            f"again with the corrected worksheet + full JSON block. Better: include a "
                            f"rules-as-code block so the machine computes the values for you."
                        )
                        continue


            print(f"🔧 Executing: {action}")

            # Execute with Schema Validation — the repeat-call guard (loop.repeat_call) runs around
            # the call from the role file now (core/guard_runtime, core/guard_hooks.py)
            res_data = run_tool("Athena", action, args, execute_tool_dynamic, step=step, max_steps=max_steps)
            result_for_ai = res_data["output"]
            if res_data.get("blocked"):
                step_outputs.append(f"Tool Output ({action}): {result_for_ai}")
                continue

            # 🛡️ DoD gate tracking — save_test_design commits, pushes and opens the PR itself
            # (its delivery block) since the KB-sync merge; the gate below only ever looked for an
            # explicit create_pr. ONODE-29: PR #253 open at step 24, task_complete at 25 refused
            # ("no successful create_pr yet"), round FAILED at max_steps with the deliverable done.
            if action == "create_pr" and res_data.get("success"):
                pr_created = True
            if action == "save_test_design" and res_data.get("success") and _delivered_pr(str(result_for_ai)):
                pr_created = True

            if action == "save_test_design" and "already DELIVERED" in str(result_for_ai):
                _already_delivered = True
            print(f"📄 Result: {str(result_for_ai)[:300]}...")
            step_outputs.append(f"Tool Output ({action}): {result_for_ai}")

            # REJECTION CAP. The no-action cap above cannot see this loop: Athena DOES call
            # save_test_design every turn, it just gets refused every turn. PLRS-55 refused
            # the same 67 errors until max_steps — and the cause was on our side (the CSV
            # extractor was grabbing the rules-as-code python block), so no amount of retrying
            # could ever have fixed it. Hephaestus and Artemis already cap consecutive
            # write-guard rejections; this is the same guard for the same shape of stall.
            if action == "save_test_design":
                if is_success_output(result_for_ai):
                    consecutive_save_rejects = 0
                else:
                    consecutive_save_rejects += 1
                    if consecutive_save_rejects >= max_save_rejects:
                        print(f"❌ FAILED: {consecutive_save_rejects} save_test_design "
                              f"rejections in a row — the round is determined. When the error "
                              f"count does not move, suspect the harness, not the rows.")
                        raise Done(f"❌ Stalled: {consecutive_save_rejects} consecutive "
                                f"save_test_design rejections.")

            # Athena usually does 1 thing at a time
            break

        if task_finished:
            print(f"\n✅ TASK COMPLETE.")  # 🟢 เปลี่ยนตามที่ขอ
            raise Done(final_result)  # 🟢 คืนค่าออกไปให้ Worker เก็บลง JOBS

        # 🧹 History hygiene: เทิร์นที่ไม่ใช่ save_test_design เก็บเฉพาะ action ที่รันจริง
        # model เคยเจน worksheet มโนต่อท้าย action ก่อนอ่าน ticket (5 กฎ/"Very Strong"/score 8)
        # ถ้าเก็บ full response ข้อความมโนจะค้างใน context และถูก "transcribe" ในเทิร์น save
        # (เทิร์น save เก็บเต็ม — worksheet + rows คือ derivation จริงที่ต้องใช้อ้างอิง)
        if action != "save_test_design":
            assistant_record = json.dumps({"action": action, "args": args}, ensure_ascii=False)
        else:
            assistant_record = content
        history.append({"role": "assistant", "content": assistant_record})
        history.append({"role": "user", "content": "\n".join(step_outputs)})
    except Done as d:
        st["done"] = True
        st["result"] = d.value
    except Halt as h:
        st["halted"] = str(h)
        _advance = False
    except Next:
        pass
    finally:
        pack_locals(st, locals(), _STATE_KEYS, step, _advance)
    return st


def run_athena_task(task: str, job_id: str = None, max_steps: int = 25,
                    resume: bool = False, follow_up: str = ""):
    if settings.CURRENT_AGENT_NAME != "Athena":
        settings.CURRENT_AGENT_NAME = "Athena"

    if not job_id:
        job_id = f"qa_{uuid.uuid4().hex[:8]}"

    # a new round starts from what is delivered, never from another round's refused draft
    _DRAFTS.clear()
    try:
        # a row a QA run disputed was never green — this round's work, not delivered work (ONODE-53)
        from core.amend_scope import disputed_cases, record_disputed
        record_disputed(disputed_cases(task))
    except Exception:  # noqa: BLE001 — no disputes read = the amend scope as before
        pass

    # --- Path Setup ---
    log_filename = agent_log_path("athena", job_id=job_id, task=task)

    # Setup Dual Logger
    dual_logger = DualLogger(log_filename)
    sys.stdout = dual_logger

    final_result = None  # สำหรับเก็บผลลัพธ์สุดท้ายส่งคืน Worker

    try:
        print(f"\n==================================================")
        print(f"🦉 Launching Athena (Test Architect)...")
        print(f"▶️ [Worker] Starting Job {job_id}")
        print(f"📅 Time: {datetime.now()}")
        print(f"📋 Task: {task}")
        print(f"📁 Log File: {os.path.abspath(log_filename)}")
        print(f"==================================================\n")

        # --- the loop, as a graph (core/loop_graph.py) ---------------------------------
        final = _run_loop(agent="athena", job_id=job_id, max_steps=max_steps, task=task,
                          state_keys=_STATE_KEYS, extra_keys=_EXTRA_KEYS,
                          initial_state=_initial_state, turn=_turn, resume=resume, follow_up=follow_up,
                          resume_hint=f"run_athena_task(task, job_id={job_id!r}, resume=True)")
        if "refused" in final:
            return final["refused"]
        if final.get("done"):
            return final.get("result")
        if final.get("halted"):
            return None
        print("❌ FAILED: Max steps reached.")
        return "Failed: Maximum steps reached."

    finally:
        if 'dual_logger' in locals():
            dual_logger.close()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        run_athena_task(sys.argv[1])
    else:
        run_athena_task("Design QA for SCRUM-29")