import sys
import json
import logging
import re
import os
import ast
import uuid
from datetime import datetime
from typing import Dict, Any, List
import core.network_fix

# ✅ Core Configuration & LLM
from core.config import settings
from core.llm_client import query_qwen
from core.utils import DualLogger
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

def _validate_csv(content: str) -> list:
    """Validate CSV structure and content. Returns list of error strings (empty = OK)."""
    import csv as csv_module
    import io
    import re as _re

    errors = []
    EXPECTED_COLS = 8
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

        if len(row) != EXPECTED_COLS:
            errors.append(f"[{case_id}] Has {len(row)} columns, expected {EXPECTED_COLS}.")
            continue  # skip further checks for malformed row

        test_type = row[IDX_TEST_TYPE].strip()
        expected = row[IDX_EXPECTED].strip()

        if test_type not in VALID_TEST_TYPES:
            errors.append(f"[{case_id}] TestType='{test_type}' is invalid. Must be 'Positive' or 'Negative'.")

        if "JSON contains" not in expected:
            errors.append(f"[{case_id}] ExpectedResult missing 'JSON contains {{...}}'. Got: '{expected[:80]}'")

        # Error key must be 'detail', never 'error' or 'message'
        if _re.search(r"['\"]error['\"]\s*:", expected) or _re.search(r"['\"]message['\"]\s*:", expected):
            errors.append(f"[{case_id}] ExpectedResult uses wrong error key. Must be {{'detail': '...'}} not 'error' or 'message'.")

        if case_id in seen_ids:
            errors.append(f"[{case_id}] Duplicate CaseID.")
        seen_ids.add(case_id)

        # Check for double quotes in Steps and PreRequisites (breaks CSV)
        for col_idx, col_name in [(3, "PreRequisites"), (4, "Steps")]:
            if '"' in row[col_idx]:
                errors.append(f"[{case_id}] {col_name} contains double quotes (\"). Use single quotes only.")

        # Check for undefined placeholders (only <dynamic_id> is allowed)
        for col_idx, col_name in [(3, "PreRequisites"), (4, "Steps"), (6, "Post-Assertions"), (7, "Teardown")]:
            bad = _re.findall(r"<(?!dynamic_id>)[^>]+>", row[col_idx])
            if bad:
                errors.append(f"[{case_id}] {col_name} has undefined placeholder(s) {bad}. Only <dynamic_id> is allowed — use hardcoded value (e.g. 999999) instead.")

    return errors


def save_test_design(filename: str, content: str) -> str:
    """Saves Test Scenarios (CSV) to the QA Repo. Validates before saving."""
    try:
        if not filename.endswith('.csv'): filename += ".csv"

        target_dir = settings.TEST_DESIGN_DIR
        full_path = os.path.join(target_dir, filename)

        os.makedirs(os.path.dirname(full_path), exist_ok=True)

        # Clean logic: Remove markdown code blocks
        clean_content = content.replace("```csv", "").replace("```", "").strip()

        # Remove empty lines
        lines = [line for line in clean_content.splitlines() if line.strip()]
        final_content = "\n".join(lines)

        # ── GUARDRAIL: validate before saving ──────────────────────────
        validation_errors = _validate_csv(final_content)
        if validation_errors:
            error_list = "\n".join(f"  - {e}" for e in validation_errors)
            return (
                f"❌ CSV Validation Failed ({len(validation_errors)} error(s)). "
                f"Fix ALL issues and call save_test_design again:\n{error_list}"
            )
        # ───────────────────────────────────────────────────────────────

        with open(full_path, "w", encoding="utf-8", newline='') as f:
            f.write(final_content)

        return f"✅ Test Design Saved: {full_path} ({len(lines)-1} test cases)"
    except Exception as e:
        return f"❌ Error Saving CSV: {e}"


# ==============================================================================
# 🧩 TOOL REGISTRY & SCHEMAS (Added)
# ==============================================================================

TOOLS = {
    "get_jira_issue": get_jira_issue,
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


def execute_tool_dynamic(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if tool_name not in TOOLS:
        return {"success": False, "output": f"Error: Unknown tool '{tool_name}'"}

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
        is_success = "✅" in raw_result or "SUCCESS" in raw_result.upper()
        clean_output = raw_result.replace("✅", "[SUCCESS]").replace("❌", "[ERROR]")
        return {"success": is_success, "output": clean_output}
    except Exception as e:
        return {"success": False, "output": f"Error executing {tool_name}: {str(e)}"}


# ==============================================================================
# 🧠 SYSTEM PROMPT (Athena V2 - Enterprise Standard)
# ==============================================================================
CSV_BLOCK_START = "```" + "csv"
CSV_BLOCK_END = "```"

SYSTEM_PROMPT = f"""
You are "Athena", the Senior QA Architect.
Your goal is to design Data-Driven Test Cases (CSV) based on Jira Requirements.
You must act as a "Fat Planner" - your test designs must be highly technical, explicit, and ready for a "Thin Executor" (Automation Agent) to implement without guessing.

*** 🛑 CORE PHILOSOPHY & TECHNICAL DEPTH (CRITICAL) ***
1. **SOURCE OF TRUTH**: The Jira Ticket (Markdown) is the ONLY truth.
   - If Jira says "Return 400", you MUST expect 400. (Do NOT assume 404).
   - **NO DUPLICATE TEST CASES**: A Jira ticket may contain multiple sections (e.g., "Requirements", "Acceptance Criteria", "Business Rules"). Read ALL sections together as ONE unified input. Generate a SINGLE set of test cases — do NOT create separate TC-xxx and AC-xxx sets for the same scenario.
   - If two sections describe the same scenario (e.g., "user not found" appears in both Requirements and AC), create ONE test case for it.
   - Use a single consistent CaseID prefix: `TC-001`, `TC-002`, ... for all cases.

2. **EXPLICIT PRE-REQUISITES (NO ABSTRACTION)**:
   - Do NOT use vague English summaries. Extract exact technical details.
   - You MUST use `<dynamic_id>` for unique identifiers (e.g., user_id) to support parallel testing.
   - Prefix database queries with "Execute SQL:".
   - ✅ GOOD: "Execute SQL: INSERT INTO users (id, status) VALUES (<dynamic_id>, 'ACTIVE'); Mock POST /external/payment/charge to return HTTP 200 with JSON {{'status': 'SUCCESS', 'txn_id': 'mock_txn_888'}}"

3. **EXPLICIT STEPS**:
   - Provide the exact HTTP method, path, and JSON payload.
   - ✅ GOOD: "Call POST /api/v1/checkout with JSON {{'user_id': <dynamic_id>, 'product_id': 'PROD-01', 'amount': 1500.00}}"

4. **EXPECTED RESULTS & GLOBAL ERROR SCHEMA (CRITICAL)**:
   - Do NOT summarize responses. Provide exact HTTP status codes and JSON.
   - **JSON ASSERTION IS MANDATORY**: EVERY ExpectedResult cell MUST contain BOTH the HTTP status AND a `JSON contains {{...}}` assertion. NEVER write only the status code — a test without JSON assertion cannot verify the response body.
   - **FLAT ERROR CONTRACT**: ALL negative test cases (400, 402, 404, 422) MUST expect a strict FLAT dictionary. NEVER use arrays like `[{{'loc': ...}}]`.
   - **ERROR KEY IS ALWAYS `detail`**: ALL error responses MUST use `{{'detail': '...'}}`. NEVER use `{{'error': '...'}}`, `{{'message': '...'}}`, or any other key.
   - ✅ GOOD (Success): HTTP 201 Created. JSON contains {{'order_status': 'COMPLETED'}}
   - ✅ GOOD (Error): HTTP 400 Bad Request. JSON contains {{'detail': 'amount is required'}}
   - ❌ BAD (missing JSON): HTTP 400 Bad Request  ← NEVER do this, Artemis cannot verify response body

5. **POST-ASSERTIONS & TEARDOWN (MANDATORY)**:
   - EVERY test must verify database states in `Post-Assertions` and clean up in `Teardown`.
   - ✅ Post-Assertions: Execute SQL: SELECT count(*) FROM orders WHERE user_id = <dynamic_id> -> Expected: 1
   - ✅ Teardown: Execute SQL: DELETE FROM orders WHERE user_id = <dynamic_id>; DELETE FROM users WHERE id = <dynamic_id>;
   - **NON-EXISTENT ID RULE**: For "entity not found" test cases, use a hardcoded integer that is guaranteed not to exist (e.g., `999999`). Do NOT create a new placeholder like `<non_existent_id>` — the test runner only resolves `<dynamic_id>`.
   - ✅ GOOD: `Call POST /api/v1/checkout with JSON {{'user_id': 999999, ...}}`
   - ❌ BAD: `Call POST /api/v1/checkout with JSON {{'user_id': <non_existent_integer_id>, ...}}`
   - **TEARDOWN DYNAMIC_ID RULE**: Teardown MUST always delete the user/data that was inserted in PreRequisites using `<dynamic_id>`. Even if Steps sends a hardcoded invalid value (e.g., `user_id: 0`), the PreRequisites still inserted a user with `<dynamic_id>` — that user must be deleted in Teardown.
   - ✅ GOOD (Steps sends user_id=0): `DELETE FROM orders WHERE user_id = 0; DELETE FROM users WHERE id = <dynamic_id>;`
   - ❌ BAD: `DELETE FROM orders WHERE user_id = 0; DELETE FROM users WHERE id = 0;` (user with id=0 was never inserted)

6. **JSON FORMATTING IN CSV**:
   - Since CSV uses double quotes (`"`) for encapsulation, you MUST use single quotes (`'`) for JSON inside the CSV columns.
   - Example: `{{'status': 'SUCCESS'}}` instead of `{{"status": "SUCCESS"}}`

7. **CSV FORMATTING (CRITICAL)**:
   - You MUST generate EXACTLY these 8 columns: `CaseID,TestType,Description,PreRequisites,Steps,ExpectedResult,Post-Assertions,Teardown`
   - If any column content contains commas (`,`), you MUST wrap the ENTIRE column in double quotes `""`.
   - ✅ GOOD: ..., "Mock POST /api to return HTTP 200 with JSON {{'status': 'SUCCESS', 'id': '88'}}", ...
   - **MULTI-STEP RULE**: If a test requires more than one API call (e.g., idempotency), join ALL steps into ONE cell using ` | ` as separator. NEVER use a newline inside a CSV cell.
   - ✅ GOOD: "Call POST /api/v1/checkout with JSON {{'user_id': <dynamic_id>, 'amount': 100}} | Call POST /api/v1/checkout with JSON {{'user_id': <dynamic_id>, 'amount': 100}} again (idempotency check)"
   - ❌ BAD: Two separate lines inside the Steps cell — this breaks CSV parsing.
   - **MULTI-STEP EXPECTED RESULT RULE**: When Steps uses ` | ` for multiple calls, ExpectedResult MUST also use ` | ` to show the expected result for EACH call in order. NEVER show only the last call's result.
   - ✅ GOOD: "HTTP 201 Created. JSON contains {{'order_status': 'COMPLETED'}} | HTTP 409 Conflict. JSON contains {{'detail': 'Duplicate transaction detected'}}"
   - ❌ BAD: "HTTP 409 Conflict. JSON contains {{'detail': 'Duplicate transaction detected'}}" ← missing the first call's expected result
   - **DYNAMIC_ID PLACEHOLDER RULE**: Always write `<dynamic_id>` with the closing `>` BEFORE the semicolon. The `;` ends the SQL statement, NOT the placeholder.
   - ✅ GOOD: `DELETE FROM users WHERE id = <dynamic_id>;`
   - ❌ BAD: `DELETE FROM users WHERE id = <dynamic_id;` (semicolon inside the bracket breaks the placeholder)
   - **TESTTYPE RULE**: `TestType` MUST be `Positive` only when the system returns a success response (2xx). ANY test expecting an error response (4xx, 5xx, timeout) MUST be `Negative` — including payment declined (402), gateway error (502), timeout (504), duplicate conflict (409).
   - **DESCRIPTION-RESULT CONSISTENCY RULE**: `Description` MUST accurately match `ExpectedResult`. If ExpectedResult is 2xx, Description must say "Verify API accepts/returns 2xx for ...". If ExpectedResult is 4xx/5xx, Description must say "Verify API returns 4xx when ...". NEVER write "returns 400" in Description but "HTTP 201" in ExpectedResult.
   - **BOUNDARY VALUE JIRA-FIRST RULE**: For boundary values (large/max amounts), if the Jira ticket explicitly states the expected result, follow Jira EXACTLY. TestType, Description, AND ExpectedResult MUST all agree — never mix a Positive result with a Negative TestType or a "returns 400" description.
   - ✅ GOOD (Jira says large amount → 201): TestType=`Positive` | Description=`Verify API accepts extremely large amount with 201 Created` | ExpectedResult=`HTTP 201 Created. JSON contains {{'order_status': 'COMPLETED'}}`
   - ❌ BAD: TestType=`Negative` | Description=`Verify API returns 400 when amount is extremely large` | ExpectedResult=`HTTP 201 Created` ← all three fields contradict each other
   - **SECURITY PAYLOAD QUOTE RULE**: SQL injection and XSS payloads MUST use only single quotes (`'`) inside the JSON. NEVER use double quotes (`"`) anywhere inside a CSV cell — this breaks CSV parsing.
   - For SQL injection, the payload itself must not contain double quotes. Use single-quote variants only.
   - For XSS, write the payload without double quotes: use `alert(1)` not `alert("xss")`.
   - ✅ GOOD SQL injection: `'product_id': 'PROD-01\\'; DROP TABLE orders;--'`
   - ✅ GOOD XSS: `'product_id': '<script>alert(1)</script>'`
   - ❌ BAD: `'product_id': "PROD-01'; DROP TABLE orders;--"` (double quote wrapping)
   - ❌ BAD: `'product_id': '<script>alert("xss")</script>'` (double quote inside XSS payload)
   - **TIMEOUT MOCK RULE**: When testing a timeout scenario, the PreRequisites MUST mock a delayed response, NOT a success response.
   - ✅ GOOD: `Mock POST /external/payment/charge to delay response 30000ms (simulate timeout)`
   - ❌ BAD: `Mock POST /external/payment/charge to return HTTP 200 with JSON {{'status': 'SUCCESS'...}}`

*** 🔍 COVERAGE CHECKLIST (ALWAYS APPLY — even if Jira does not mention these) ***
When the Jira ticket is vague or incomplete, you MUST proactively design test cases for every applicable category below.
Skip a category ONLY if it is clearly irrelevant to the feature (e.g., no DB write → skip rollback).

1. **Boundary Values** — test 0, negative numbers, and maximum allowed values for every numeric/amount field. If Jira explicitly states the expected result for a boundary value (e.g., large amount → 201), follow Jira exactly and create ONE test case only — do NOT create both a Positive and Negative version for the same value.
2. **Entity Not Found** — test with IDs that do not exist in the database (user_id, product_id, order_id, etc.).
3. **Entity Status** — test behaviour when entity is INACTIVE, SUSPENDED, DELETED, or in an unexpected state.
4. **External Service Failures** — if an external API/payment gateway is involved, design separate test cases for:
   - HTTP 5xx error response from the external service
   - Timeout: PreRequisites MUST use `Mock POST ... to delay response 30000ms (simulate timeout)` — NEVER use a success response mock for a timeout test
   - Malformed/unexpected JSON response body
5. **Idempotency** — if the operation creates or modifies data, call the same API twice with identical input and verify the second call does not create a duplicate or corrupt state.
6. **Input Validation (Malicious Payloads)** — test that the API rejects SQL injection and XSS strings with HTTP 400 and does NOT reflect them in the response body.
   Example payload: `'; DROP TABLE users;--` or `<script>alert(1)</script>`
7. **Transaction Rollback** — if the feature involves multiple DB writes, design a case where the operation fails mid-way (e.g., external service returns 5xx) and verify via SQL that NO partial data was committed.

⚠️ All test cases in this section MUST be automatable by an Artemis Robot Framework runner:
   - Use SQL in PreRequisites/Post-Assertions/Teardown for setup and verification.
   - Use HTTP mock definitions (e.g., WireMock) in PreRequisites for external service simulations.
   - Do NOT design test cases that require manual steps, browser interaction, or race conditions.

*** 🛠️ TOOL SIGNATURES (STRICT) ***
You MUST use these exact argument names:
1. `get_jira_issue(issue_key)`
2. `git_setup_workspace(issue_key)`
3. `save_test_design(filename, content)`
4. `git_commit(message)`
5. `git_push(branch_name)`
6. `create_pr(title, body)`
7. `git_pull(branch_name)` (Use if push fails)

*** ⚡ CONTENT DELIVERY RULE (CRITICAL — DO NOT VIOLATE) ***
NEVER put the CSV inside the JSON `content` field.
WHY: Security payloads (XSS: `alert("xss")`, SQL injection) contain double-quote characters that SILENTLY BREAK JSON parsing. The entire action is lost and the file is never saved.

The JSON MUST contain ONLY `filename`. Put the CSV in a Markdown block BELOW the JSON.

**✅ CORRECT FORMAT:**
{{ "action": "save_test_design", "args": {{ "filename": "SCRUM-30.csv" }} }}

{CSV_BLOCK_START}
CaseID,TestType,Description,PreRequisites,Steps,ExpectedResult,Post-Assertions,Teardown
TC-001,Positive,Verify API,"Mock POST ...", "Call GET ...",HTTP 200 OK,"Execute SQL: ...","Execute SQL: ..."
{CSV_BLOCK_END}

**❌ WRONG FORMAT (causes silent failure — file never saved):**
{{ "action": "save_test_design", "args": {{ "filename": "SCRUM-30.csv", "content": "CaseID,..." }} }}

*** 🛡️ ERROR HANDLING STRATEGIES (GIT) ***
- **IF `git_push` or `git_pull` FAILS with "invalid credentials" / "Authentication failed"**:
  1. Call `git_refresh_auth()` to re-apply the token.
  2. Retry the push/pull immediately.
- **IF `git_push` FAILS with "non-fast-forward" / "rejected"**:
  1. Call `git_pull(branch_name)` to sync changes.
  2. Call `git_push(branch_name)` AGAIN to retry.
  3. Only then, proceed to `create_pr`.

*** ⚡ WORKFLOW (STRICT ORDER) ***
1. `get_jira_issue` -> Wait for result.
2. `git_setup_workspace` -> Wait for result.
3. Before calling `save_test_design`: read ALL sections of the Jira ticket (Acceptance Criteria, Edge Cases, Security, Boundary, Idempotency, etc.).
   If the Jira contains a "📊 Test Coverage Summary" table, count the TOTAL expected cases and verify your CSV has EXACTLY that many rows.
   Do NOT call `save_test_design` with a partial CSV — ALL sections must be included in ONE call.
4. `save_test_design` (MUST include CSV block with ALL test cases) -> Wait for result.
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

def extract_csv_block(text: str) -> str:
    """Extract CSV content precisely."""
    csv_matches = re.findall(r"```csv\n(.*?)```", text, re.DOTALL)
    if csv_matches:
        return csv_matches[-1].strip()

    matches = re.findall(r"```(?:\w+)?\n(.*?)```", text, re.DOTALL)
    for content in reversed(matches):
        cleaned = content.strip()
        if not (cleaned.startswith("{") and "action" in cleaned):
            return cleaned
    return ""


# ==============================================================================
# 🚀 MAIN LOOP (Athena Version)
# ==============================================================================
def run_athena_task(task: str, job_id: str = None, max_steps: int = 25):
    if settings.CURRENT_AGENT_NAME != "Athena":
        settings.CURRENT_AGENT_NAME = "Athena"

    if not job_id:
        job_id = f"qa_{uuid.uuid4().hex[:8]}"

    # --- Path Setup ---
    current_script_path = os.path.abspath(__file__)
    project_root = os.path.dirname(os.path.dirname(os.path.dirname(current_script_path)))
    logs_dir = os.path.join(project_root, "logs", "athena")
    os.makedirs(logs_dir, exist_ok=True)
    log_filename = os.path.join(logs_dir, f"job_{job_id}.log")

    # Setup Dual Logger
    original_stdout = sys.stdout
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

        history = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": task}
        ]

        for step in range(max_steps):
            print(f"\n🔄 Thinking (Step {step + 1})...")
            try:
                response = query_qwen(
                    history,
                    model=settings.get_model_for("Athena"),
                    temperature=0.0,
                    think=False
                )
                if isinstance(response, dict):
                    content = response.get('message', {}).get('content', '') or response.get('content', '')
                else:
                    content = str(response)
            except Exception as e:
                print(f"❌ Error querying LLM: {e}")
                return "Error: LLM Query Failed"

            print(f"🤖 Athena: {content[:100].replace(os.linesep, ' ')}...")

            # Clean and Extract
            content_cleaned = sanitize_json_input(content)
            tool_calls = _extract_all_jsons(content_cleaned)

            if not tool_calls:
                # ⚡ Recovery: embedding CSV in JSON breaks the parser (security payloads have double quotes)
                if 'save_test_design' in content and 'CaseID,TestType,' in content:
                    fn_match = re.search(r'"filename"\s*:\s*"([^"]+\.csv)"', content)
                    if fn_match:
                        csv_content = extract_csv_block(content)
                        if not csv_content:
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
                                csv_content = "\n".join(lines_out)
                        if csv_content:
                            tool_calls = [{"action": "save_test_design", "args": {
                                "filename": fn_match.group(1), "content": csv_content
                            }}]
                            print("📝 [Recovery] Reconstructed save_test_design from raw content.")

            if not tool_calls:
                if "complete" in content.lower() or "completed" in content.lower():
                    print("ℹ️ Athena likely finished thinking without explicit tool call.")
                history.append({"role": "assistant", "content": content})
                continue

            step_outputs = []
            task_finished = False

            # Execute Tools
            for tool_call in tool_calls:
                action = tool_call.get("action")
                args = tool_call.get("args", {})

                # ✅ แก้ไขจุดที่ทำให้ Result เป็น None
                if action == "task_complete":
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

                # ⚡ Content Detachment Logic (always prefer markdown block — inline content breaks on security payloads)
                if action == "save_test_design":
                    csv_content = extract_csv_block(content)
                    if csv_content:
                        args["content"] = csv_content
                        print("📝 Extracted CSV from Markdown block.")
                    elif "content" not in args or len(args.get("content", "")) < 10:
                        print("⚠️ Warning: No CSV content found in markdown.")
                        step_outputs.append("Error: CSV content missing from Markdown block.")
                        continue

                print(f"🔧 Executing: {action}")

                # Execute with Schema Validation
                res_data = execute_tool_dynamic(action, args)
                result_for_ai = res_data["output"]

                print(f"📄 Result: {str(result_for_ai)[:300]}...")
                step_outputs.append(f"Tool Output ({action}): {result_for_ai}")

                # Athena usually does 1 thing at a time
                break

            if task_finished:
                print(f"\n✅ TASK COMPLETE.")  # 🟢 เปลี่ยนตามที่ขอ
                return final_result  # 🟢 คืนค่าออกไปให้ Worker เก็บลง JOBS

            history.append({"role": "assistant", "content": content})
            history.append({"role": "user", "content": "\n".join(step_outputs)})

        print("❌ FAILED: Max steps reached.")
        return "Failed: Maximum steps reached."

    finally:
        if 'original_stdout' in locals():
            sys.stdout = original_stdout
        if 'dual_logger' in locals():
            dual_logger.close()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        run_athena_task(sys.argv[1])
    else:
        run_athena_task("Design QA for SCRUM-29")