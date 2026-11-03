# -*- coding: utf-8 -*-
"""Deterministic property checks for Athena-generated test design CSVs.

These are EVAL assertions (regression tests for prompt behaviour), not runtime
guardrails — business expectations are allowed to be explicit here. If a prompt
rule changes, update the matching check.
"""
import csv
import io
import re
from typing import Dict, List

# the header Athena writes — read from Athena, never copied: a copy here went stale the day
# `Covers` was added (3 Nov 2026) and failed a correct CSV
from agents.athena.agent import CSV_COLUMNS as EXPECTED_HEADER  # noqa: E402

HTTP_STATUS_RE = re.compile(r"HTTP (\d{3})")


def load_csv(csv_text: str) -> List[Dict[str, str]]:
    rows = list(csv.reader(io.StringIO(csv_text)))
    if not rows or rows[0] != EXPECTED_HEADER:
        raise ValueError(f"Bad header: {rows[0] if rows else '(empty file)'}")
    return [dict(zip(EXPECTED_HEADER, r)) for r in rows[1:]]


def check_rows(rows: List[Dict[str, str]], expectations: dict, csv_text: str) -> List[str]:
    """Run all property checks. Returns a list of failure strings (empty = pass)."""
    failures = []

    min_cases = expectations.get("min_cases", 1)
    if len(rows) < min_cases:
        failures.append(f"Only {len(rows)} test cases — expected at least {min_cases}.")

    seen = set()
    for row in rows:
        cid = row["CaseID"]
        expected = row["ExpectedResult"]
        statuses = HTTP_STATUS_RE.findall(expected)

        if cid in seen:
            failures.append(f"[{cid}] Duplicate CaseID.")
        seen.add(cid)

        # TestType must agree with the HTTP statuses in ExpectedResult
        if statuses:
            has_error = any(s[0] in "45" for s in statuses)
            expected_type = "Negative" if has_error else "Positive"
            if row["TestType"] != expected_type:
                failures.append(
                    f"[{cid}] TestType='{row['TestType']}' but ExpectedResult has HTTP {statuses} "
                    f"→ should be '{expected_type}'.")
        else:
            failures.append(f"[{cid}] ExpectedResult has no 'HTTP <status>': '{expected[:60]}'")

        if "JSON contains" not in expected:
            failures.append(f"[{cid}] ExpectedResult missing 'JSON contains' assertion.")

        # Error responses must use the flat {'detail': ...} contract
        for segment in expected.split(" | "):
            seg_statuses = HTTP_STATUS_RE.findall(segment)
            if seg_statuses and seg_statuses[0][0] in "45" and "JSON contains" in segment:
                if "'detail'" not in segment:
                    failures.append(f"[{cid}] Error response must use {{'detail': ...}}: '{segment[:80]}'")

        # Malformed placeholders (missing closing bracket before ';')
        for field in ("PreRequisites", "Steps", "Post-Assertions", "Teardown"):
            if re.search(r"<(?:dynamic_id|non_existent_integer_id);", row[field]):
                failures.append(f"[{cid}] Malformed placeholder in {field} (';' inside '<...>').")

        # If PreRequisites inserted <dynamic_id>, Teardown must clean it up
        if "<dynamic_id>" in row["PreRequisites"] and "INSERT" in row["PreRequisites"].upper():
            if "<dynamic_id>" not in row["Teardown"]:
                failures.append(f"[{cid}] PreRequisites inserts <dynamic_id> but Teardown never deletes it.")

        # Inserting the "non-existent" ID contradicts the test's purpose
        if re.search(r"INSERT[^;]*<non_existent_integer_id>", row["PreRequisites"], re.IGNORECASE):
            failures.append(f"[{cid}] PreRequisites INSERTs <non_existent_integer_id> — that ID must NOT exist.")

    # Coverage: each expected pattern must appear somewhere in the CSV
    for name, pattern in expectations.get("required_patterns", {}).items():
        if not re.search(pattern, csv_text):
            failures.append(f"Coverage missing: '{name}' (pattern /{pattern}/ not found).")

    return failures
