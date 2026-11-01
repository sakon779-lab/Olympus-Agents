import json
import logging
import re
from core.ticket_key import TICKET_KEY
import os
import sys
import uuid
from datetime import datetime
from typing import Dict, Any, List
import core.network_fix

# ✅ Core Configuration & LLM
from core.config import settings
from core.tool_result import is_success_output
from core.llm_client import query_qwen_with_retry, LLMQueryError
from core.utils import DualLogger, agent_log_path
from core.parser import (extract_all_jsons as _extract_all_jsons, sanitize_json_input,
                         is_degenerate_repetition as _is_degenerate_repetition)

# ✅ Core Tools
from core.tools.file_ops import read_file, list_files, write_file, append_file
from core.tools.git_ops import git_setup_workspace, git_commit, git_push, create_pr, git_pull, git_refresh_auth
from core.tools.cmd_ops import run_command
from core.tools.jira_ops import get_jira_issue

# 🧠 RAG Tool (นำเข้าสมองที่เราเพิ่งสร้าง)
from knowledge_base.vector_store import search_robot_keywords

# Logging Setup
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - [Artemis] %(message)s')
logger = logging.getLogger("Artemis")


# ==============================================================================
# 🛠️ AGENT SPECIFIC TOOLS
# ==============================================================================
def _csv_expectations(csv_path: str) -> dict:
    """What each CSV row demands: {CaseID: {statuses, details, body_keys}}.

    Only what can be read mechanically. A row whose ExpectedResult never says
    "HTTP nnn" contributes no status set and is simply not checked — the gate stays
    quiet where it cannot be certain.
    """
    import csv as _csv
    out = {}
    with open(csv_path, encoding="utf-8-sig") as f:
        for row in _csv.DictReader(f):
            case_id = (row.get("CaseID") or "").strip().upper()
            if not case_id:
                continue
            expected = row.get("ExpectedResult") or ""
            body_keys = set()
            for blob in re.findall(r"JSON contains\s*\{(.*?)\}", expected, re.S):
                body_keys |= {k for k in re.findall(r"'(\w+)'\s*:", blob)}
            out[case_id] = {
                "statuses": set(re.findall(r"HTTP\s+(\d{3})", expected)),
                # a detail carrying a <placeholder> is not a literal the suite can contain
                "details": [d for d in re.findall(r"'detail'\s*:\s*'([^']+)'", expected)
                            if "<" not in d],
                "body_keys": body_keys,
            }
    return out


def _robot_section(robot_text: str, header: str) -> dict:
    """{name: body} for a *** ... *** section — entries start at column 0, bodies are indented."""
    parts = re.split(rf"(?mi)^\*+\s*{header}\s*\*+\s*$", robot_text)
    if len(parts) < 2:
        return {}
    block = re.split(r"(?m)^\*+\s*\w", parts[1])[0]
    entries, current = {}, None
    for line in block.splitlines():
        if line.strip() and not line[0].isspace():
            current = line.strip()
            entries[current] = []
        elif current:
            entries[current].append(line)
    return {k: "\n".join(v) for k, v in entries.items()}


def _robot_cases(robot_text: str) -> dict:
    """{CaseID: body text}, with the bodies of any locally-defined keyword the case calls.

    A case may hand its status check to a keyword — `Assert Exactly One Winner` owns the
    201/409 in PLRS-12 — and reading only the case body would call that a missing
    assertion. Two levels of resolution is enough for how these suites are written.
    """
    keywords = _robot_section(robot_text, "Keywords")
    lowered = {k.lower(): v for k, v in keywords.items()}

    def _expand(body: str, depth: int = 2) -> str:
        if depth <= 0:
            return body
        called = []
        for line in body.splitlines():
            token = line.strip().split("    ")[0].strip()
            # a keyword call may be assigned: ${x}=    Some Keyword    arg
            if token.startswith("$") or token.startswith("["):
                parts = [p for p in line.strip().split("    ") if p]
                token = parts[1].strip() if len(parts) > 1 else ""
            hit = lowered.get(token.lower())
            if hit:
                called.append(_expand(hit, depth - 1))
        return body + "\n" + "\n".join(called)

    cases = {}
    for name, body in _robot_section(robot_text, "Test Cases").items():
        match = re.match(r"(TC-\d+)", name, re.I)
        if match:
            cases[match.group(1).upper()] = _expand(body)
    return cases


def _check_csv_fidelity(robot_path: str, workspace: str) -> list:
    """The suite must assert what the CSV says, not what the app happens to do.

    PLRS-50 shipped a fully green suite in which TC-005 asserted 422 under a name
    ending "returns_400", TC-007 and TC-008 asserted 201 under the same kind of name,
    and TC-001 quietly dropped a response field the CSV required. Three of those were
    real defects in the app and one was a contradiction in the contract; all four were
    erased by moving the expectation. A red test that names a defect is the deliverable
    here, so this refuses the DELIVERY, never the run.
    """
    ticket = os.path.splitext(os.path.basename(robot_path))[0]
    csv_path = os.path.join(workspace, "test_designs", f"{ticket}.csv")
    if not os.path.exists(csv_path):
        return []
    try:
        with open(robot_path, encoding="utf-8") as f:
            robot_text = f.read()
        expectations = _csv_expectations(csv_path)
        cases = _robot_cases(robot_text)
    except Exception as e:                      # a parse failure must not block delivery
        logger.warning(f"CSV fidelity check skipped: {e}")
        return []

    problems = []
    for case_id, want in expectations.items():
        body = cases.get(case_id)
        if body is None:
            problems.append(f"{case_id}: in the CSV but not in the suite — every CaseID must be automated")
            continue

        # Only the contradiction is reported, never mere thinness. A case may assert MORE
        # statuses than the CSV names — a 201 to set up the 409 is normal — and it may
        # assert none in its own body because a keyword owns the check (Assert Exactly One
        # Winner). What cannot be excused is asserting statuses of which the CSV names not
        # one: that is the expectation having been moved to wherever the app landed.
        got = set(re.findall(r"Status Should Be\s+(\d{3})", body))
        got |= {s for s in re.findall(r"expected_status\s*=\s*(\d{3})", body)}
        if want["statuses"] and got and not (got & want["statuses"]):
            problems.append(
                f"{case_id}: the CSV expects HTTP {'/'.join(sorted(want['statuses']))} "
                f"but the test asserts {'/'.join(sorted(got))} — and never the expected one")

        # Strings and field names are searched across the WHOLE suite, since the assertion
        # may live in a shared keyword. Absent from the entire file means genuinely absent.
        for detail in want["details"]:
            if detail not in robot_text:
                problems.append(f"{case_id}: the CSV expects the error detail '{detail}' "
                                f"— that string appears nowhere in the suite")
        for key in sorted(want["body_keys"] - {"detail"}):
            if key not in robot_text:
                problems.append(f"{case_id}: the CSV requires '{key}' in the response body "
                                f"— the suite never looks at that field")
    return problems


def _iter_repo_artifacts(workspace: str, ticket: str, include_csv: bool):
    """(relative_path, text) for every OTHER ticket's suite — and CSV when asked."""
    roots = [(os.path.join(workspace, "tests"), ".robot")]
    if include_csv:
        roots.append((os.path.join(workspace, "test_designs"), ".csv"))
    for root_dir, suffix in roots:
        for root, _, files in os.walk(root_dir):
            for name in files:
                if not name.endswith(suffix) or os.path.splitext(name)[0] == ticket:
                    continue
                path = os.path.join(root, name)
                try:
                    with open(path, encoding="utf-8-sig" if suffix == ".csv" else "utf-8") as f:
                        yield os.path.relpath(path, workspace).replace("\\", "/"), f.read()
                except Exception:
                    continue


def _load_contract(ticket: str):
    """The card's design contract as the KB serves it (None when unpublished or unreachable).
    Artemis works in the QA repo; the contract lives in the DEV repo (.olympus/contracts/) and
    reaches her through the KB (core/contract_store.py)."""
    from core.tools.apollo_client import get_design_contract
    return get_design_contract(ticket)


def _check_retired_fields(robot_path: str, workspace: str) -> list:
    """A card that RETIRES something leaves every older artifact still using it red.

    Two shapes, one lesson learned twice:

    `retired_request_fields` — PLRS-81 replaced start_time/end_time/overnight with
    start_at/end_at. Its own suite went 19/19 green and was delivered, and the next Jenkins run
    came back UNSTABLE with 61 cases failing across PLRS-5/12/47/55/73, all still posting the
    retired names.

    `retired_ui_text` — PLRS-103 renamed the heading 'สมัคร Owner' and deleted the
    'คัดพิกัดจาก Google Maps' link. Hephaestus dutifully updated the app's own unit tests, the PR
    was reviewed and merged, and Jenkins #66 came back UNSTABLE at 446/448: PLRS-49 and PLRS-98
    still asserted the old copy. Nobody asked which OTHER suite reads that text, because the
    suites live in a different repo and nothing in the PR showed them.

    Both are invisible to every other gate for the same reason — each one only ever looks at the
    ticket in hand. So this check runs repo-wide. UI text is matched in the CSVs too: the CSV is
    the specification the suite is checked against, so migrating only the .robot would leave the
    suite contradicting its own design and the fidelity gate would refuse the next delivery.
    """
    ticket = os.path.splitext(os.path.basename(robot_path))[0]
    try:
        contract = _load_contract(ticket)
        if not isinstance(contract, dict):
            return []
        retired_fields = contract.get("retired_request_fields") or []
        retired_text = contract.get("retired_ui_text") or []
    except Exception as e:
        logger.warning(f"retired-declaration check skipped: {e}")
        return []
    if not retired_fields and not retired_text:
        return []

    problems = []

    if retired_fields:
        for rel, text in _iter_repo_artifacts(workspace, ticket, include_csv=False):
            hits = sorted({f for f in retired_fields if re.search(rf"\b{re.escape(f)}\s*=", text)})
            if hits:
                problems.append(f"{rel} still sends {', '.join(hits)}")

    if retired_text:
        # Substring, not word-boundary: this is page copy, often Thai, and often a phrase.
        for rel, text in _iter_repo_artifacts(workspace, ticket, include_csv=True):
            hits = sorted({s for s in retired_text if s and s in text})
            if hits:
                quoted = ", ".join(f"'{h}'" for h in hits)
                problems.append(f"{rel} still asserts {quoted}")

    return problems


def run_project_checks() -> str:
    """รันด่านที่ repo ปลายทางประกาศไว้เองใน .olympus/gates.json

    ทำไมต้องมี (21 ต.ค. 2026): `run_robot_test` เป็นตัวรันเทสต์ตัวเดียวที่ Artemis มี
    มันจึงทำงานได้เฉพาะโปรเจกต์ที่เทสต์เป็น Robot Framework — โปรเจกต์อย่าง
    secret_of_babylon_II ที่เทสต์เป็น `node --test` กับ Godot headless นั้น Artemis
    แตะไม่ได้เลย ต่อให้ deploy ให้มันก็ยังรันอะไรไม่ได้ ผลคือครึ่งขวาของท่อ
    (Hermes -> Artemis) มืดสนิทสำหรับโปรเจกต์ที่ไม่ใช่ Python/Robot

    ทำไมไม่เปิด run_command ดิบให้ LLM: shell ที่ไม่มีขอบเขตในมือ agent คือสิ่งที่
    ด่านทั้งหมดในระบบนี้พยายามกันอยู่ `.olympus/gates.json` (afa88c5) แก้ปัญหานี้ไปแล้ว
    ด้วยหลักที่ถูก — **repo เป็นคนบอกว่าจะรันอะไร ไม่ใช่ agent เป็นคนเลือก** ตัวนี้จึงเป็น
    แค่ปากทางให้ Artemis เรียกกลไกเดิม ไม่ได้สร้างช่องทางใหม่ และใช้ด่านชุดเดียวกับที่
    บล็อก create_pr ของ Hephaestus และที่ Claude รันก่อน merge — ผลจึงเทียบกันได้ตรงๆ

    คืนรายงานเดียวกับ `python -m core.tools.repo_gates` · repo ที่ไม่ประกาศด่าน
    จะได้คำตอบว่า "ไม่ประกาศ" ตรงๆ ไม่ใช่คำว่าผ่าน
    """
    from core.tools.repo_gates import run_repo_gates, format_gate_report
    workspace = settings.AGENT_WORKSPACE
    try:
        res = run_repo_gates(workspace)
    except ValueError as e:                      # gates.json อ่านไม่ออก = ดังไว้ก่อน
        return f"❌ {e}"
    if not res.get("declared"):
        return (f"⚠️ repo นี้ไม่ได้ประกาศด่านไว้ใน .olympus/gates.json — "
                f"ไม่มีอะไรให้รัน (นี่ไม่ใช่ 'ผ่าน') ใช้ run_robot_test ถ้าเป็นโปรเจกต์ Robot")
    return format_gate_report(res)


def run_robot_test(file_path: str) -> str:
    """Executes Robot Framework tests."""
    workspace = settings.AGENT_WORKSPACE

    if not os.path.isabs(file_path):
        file_path = os.path.join(workspace, file_path)

    if not os.path.exists(file_path):
        return f"❌ Error: Test file '{file_path}' not found."

    # 💡 1. เติม --console dotted เพื่อให้ Log สั้น กระชับ และไม่รก
    # ⚠️ ใช้ python ของ workspace .venv (git_setup ติดตั้ง robot ครบจาก requirements ของ QA repo) —
    # ห้ามใช้ bare `python` เพราะมันไป resolve เป็น system python ที่ไม่มี robot → รันวนไม่จบ.
    # fallback = sys.executable (Olympus .venv ก็มี robot) เผื่อ workspace .venv ยังไม่ถูกสร้าง.
    _venv_py = os.path.join(workspace, ".venv", "Scripts", "python.exe") if os.name == "nt" \
        else os.path.join(workspace, ".venv", "bin", "python")
    _py = _venv_py if os.path.exists(_venv_py) else sys.executable
    cmd = f'"{_py}" -m robot -d results --console dotted "{file_path}"'
    logger.info(f"⚡ Executing Robot: {cmd}")

    output = run_command(cmd, cwd=workspace, timeout=600)

    # 💡 2. เปลี่ยนมาใช้ Negative Index [-1000:] เพื่อดึง "ส่วนท้ายสุด" ของ Log มาให้ AI อ่าน
    if " 0 failed" in output and " 0 passed" not in output:
        clean_output = output.replace("✅ Command Success:\n", "")

        # ── AUTO-DELIVERY (deterministic): all tests green → commit+push+PR happens HERE,
        # zero LLM steps — same rationale as Athena's save_test_design (mechanical git
        # choreography wastes model steps and invites ordering mistakes). ────────────────
        ticket = os.path.splitext(os.path.basename(file_path))[0]

        # Green is necessary, not sufficient — a suite can be green because it agrees
        # with the CSV, or because it was rewritten to agree with the app.
        fidelity = _check_csv_fidelity(file_path, workspace)
        if fidelity:
            return ("🛑 Tests are green but they do NOT assert what the CSV says. NOT delivered.\n\n"
                    + "\n".join(f"  ❌ {p}" for p in fidelity)
                    + "\n\nThe CSV is the specification and it does not move. If the app answers "
                      "something else, that is the FINDING — write the assertion the CSV asks for, "
                      "let the test go red, and report which case failed and what the app returned "
                      "instead. A green test that asserts the bug hides it from everyone downstream.\n"
                      "If you believe the CSV itself is wrong, say so in task_complete and stop — "
                      "do not edit the expectation to make the run pass.")

        # Green for THIS ticket is still not enough: whatever the card retires — a request field
        # or a piece of page copy — takes older artifacts down with it, and only a repo-wide look
        # can see that.
        stranded = _check_retired_fields(file_path, workspace)
        if stranded:
            return ("🛑 This suite is green, but the card retires things that other suites (or "
                    "their CSVs) still use. Delivering now hands Jenkins a red regression run. "
                    "NOT delivered.\n\n"
                    + "\n".join(f"  ❌ {p}" for p in stranded)
                    + "\n\nEvery artifact listed must be migrated to the new field name or new "
                      "wording, or retired if the card retires the rule it tests. Migrate the "
                      "CSV and the .robot TOGETHER — fixing only the suite leaves it "
                      "contradicting its own design, and the fidelity gate will refuse the next "
                      "delivery. Report this in task_complete with the list — do not delete a "
                      "suite whose behaviour is still in the contract just to make the count "
                      "green.")

        delivery = []
        try:
            from core.tools.git_ops import run_git_cmd
            branch = run_git_cmd("git rev-parse --abbrev-ref HEAD", cwd=workspace).strip()
            if branch in ("main", "master", "production", "HEAD"):
                import uuid as _uuid
                branch = f"feature/{ticket}-Artemis-auto_{_uuid.uuid4().hex[:8]}"
                run_git_cmd(f"git checkout -b {branch}", cwd=workspace)
                delivery.append(f"🌿 was on a protected branch → created {branch}")
            delivery.append(str(git_commit(f"Add {ticket} robot test suite (all tests green)")))
            delivery.append(str(git_push()))
            delivery.append(str(create_pr(
                f"Add robot tests for {ticket}",
                f"Robot suite for {ticket} — auto-delivered after a fully green run.")))
        except Exception as ge:
            delivery.append(f"⚠️ Auto-delivery failed: {ge} — deliver manually: "
                            f"git_commit → git_push → create_pr.")

        # The suite goes into the graph as part of delivery, for the same reason the CSV does:
        # sync_robot_pipeline had no trigger, so which cases are AUTOMATED was whatever someone
        # last remembered to sync. Best-effort and loud — a failed sync must not lose a green
        # suite that is already pushed, but it must never be mistaken for a successful one.
        try:
            from tools.sync_test_pipeline import sync_robot_pipeline
            res = sync_robot_pipeline(ticket, file_path)  # already absolute by here
            ok = res.get("success") if isinstance(res, dict) else bool(res)
            delivery.append(f"🕸️ KB sync: {'OK' if ok else '⚠️ DEGRADED — ' + str(res)[:200]}")
        except Exception as se:
            delivery.append(f"🕸️ KB sync: ⚠️ DEGRADED — {str(se).splitlines()[0][:200]}. The suite "
                            f"is green and pushed; run tools/sync_test_pipeline for {ticket} "
                            f"before trusting the dashboard's automation coverage.")

        return (f"✅ Tests Passed:\n...{clean_output[-1000:]}\n"
                + "\n".join(delivery)
                + "\n👉 Delivery (commit+push+PR) was AUTOMATIC. If a PR URL appears above, the "
                  "job is DONE — call task_complete now.")
    else:
        return f"❌ Tests Failed:\n...{output[-1500:]}"


def install_package_wrapper(package_name: str) -> str:
    return run_command(f"{sys.executable} -m pip install {package_name}")


# ✅ Wrapper สำหรับค้นหา RAG
def search_robot_syntax_wrapper(query: str, k: int = 5) -> str:
    """Searches the Vector DB for Robot Framework keywords and syntax."""
    return search_robot_keywords(query, k=k)


TOOLS = {
    "get_jira_issue": get_jira_issue,
    "list_files": list_files,
    "read_file": read_file,
    "write_file": write_file,
    "append_file": append_file,
    "git_setup_workspace": git_setup_workspace,
    "git_commit": git_commit,
    "git_pull": git_pull,
    "git_push": git_push,
    "git_refresh_auth": git_refresh_auth,
    "create_pr": create_pr,
    "run_robot_test": run_robot_test,
    "run_project_checks": run_project_checks,
    "install_package": install_package_wrapper,
    "search_robot_syntax": search_robot_syntax_wrapper
}


def execute_tool_dynamic(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    # the role file decides what this agent may call — enforced here, not in the prompt
    from core.roles import refuse_undeclared_tool
    _refused = refuse_undeclared_tool("Artemis", tool_name)
    if _refused:
        return {"success": False, "output": _refused}
    if tool_name not in TOOLS:
        return {"success": False, "output": f"Error: Unknown tool '{tool_name}'"}
    try:
        func = TOOLS[tool_name]
        raw_result = str(func(**args))
        is_success = is_success_output(raw_result)
        return {"success": is_success, "output": raw_result}
    except Exception as e:
        return {"success": False, "output": f"Error executing {tool_name}: {e}"}


# ==============================================================================
# 🧠 SYSTEM PROMPT (ALL RULES INCLUDED + HOLISTIC TESTING UPGRADE)
# ==============================================================================
ROBOT_BLOCK_START = "```" + "robot"
ROBOT_BLOCK_END = "```"


def _load_skills() -> dict:
    """Business rules (4-phase methodology, coding standards, anti-patterns, robot example)
    อยู่ที่ agents/artemis/skills/*.md — แก้กฎได้โดยไม่แตะโค้ด ตามมาตรฐาน Athena V3
    แต่ละไฟล์ถูกแทรกกลับตำแหน่งเดิมใน SYSTEM_PROMPT (key = ชื่อไฟล์) เพื่อคงลำดับ prompt เดิม
    Protocol sections (action protocol, boundaries, workflow, delivery format) ยังอยู่ในโค้ด"""
    skills_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skills")
    skills = {}
    if os.path.isdir(skills_dir):
        for fname in os.listdir(skills_dir):
            if fname.endswith(".md"):
                with open(os.path.join(skills_dir, fname), encoding="utf-8") as f:
                    # normalize CRLF — git autocrlf บน Windows อาจแปลงไฟล์ตอน checkout
                    skills[fname] = f.read().replace("\r\n", "\n").strip()
    if not skills:
        raise RuntimeError(f"No skill files found in {skills_dir} — Artemis cannot build its system prompt.")
    return skills


_SKILLS = _load_skills()

# identity (agents/artemis/role.md body) + the generated role card — see core/roles.py
from core.roles import prompt_head as _prompt_head  # noqa: E402
_ROLE_HEAD = _prompt_head("Artemis")

SYSTEM_PROMPT = f"""
{_ROLE_HEAD}

*** 🚦 IMMEDIATE ACTION PROTOCOL (MUST FOLLOW) ***
1. **START**: You have NO files. You MUST call `git_setup_workspace(issue_key)` FIRST.
2. **READ**: You DO NOT know the requirements. You MUST call `read_file("test_designs/{{issue_key}}.csv")`.
3. **SEARCH SYNTAX (NEW & CRITICAL)**: If you need to use HTTP Requests (like POST) or JSON validations, you MUST call `search_robot_syntax` with queries like "POST request with JSON" BEFORE writing the code.
4. **WAIT**: Do NOT generate any Robot code until you have read the CSV AND searched for syntax if unsure.

*** 🛑 EXECUTION BOUNDARIES (CRITICAL TO PREVENT HALLUCINATION) ***
1. **YOUR ROLE**: You are the Executor (Artemis). Your ONLY job is to translate the provided CSV Test Design into valid Robot Framework code.
2. **THE BOUNDARY**: 
   - You MUST ONLY automate the `CaseID`s present in the CSV. Do NOT invent, assume, or create new test cases based on the Jira Ticket.
   - The CSV is your COMMAND. The Jira Ticket is only your REFERENCE (Dictionary).
3. **HOW TO USE JIRA**: Use `get_jira_issue` ONLY to understand the exact JSON schema shapes, API paths, or SQL table names mentioned abstractly in the CSV. 
4. **GLOBAL RESOURCES**: Always import `../resources/config.robot`. Do NOT hardcode `http://127.0.0.1` or database passwords in your `.robot` files. Use the variables `${{BASE_API_URL}}`, `${{DB_HOST}}`, etc.
5. **DYNAMIC VARIABLES**: When the CSV mentions `<dynamic_id>`, generate it using Robot Framework's built-in evaluation (e.g., `${{dynamic_id}}=    Evaluate    random.randint(1000, 9999)    modules=random`) before using it in DB or JSON payloads.

*** 🛑 CRITICAL RULES ***
1. **ZERO HALLUCINATION**: DO NOT invent Robot Framework keywords. Only use keywords from your cheatsheet or from the results of `search_robot_syntax`.
2. **SEQUENCE**: `git_setup_workspace` -> `read_file` -> `search_robot_syntax` (optional) -> `write_file` -> `run_robot_test`.
3. **⛔ FIX ON FAIL**: If "❌ Tests Failed", DO NOT COMMIT. Read the error, fix the code, and run again.

{_SKILLS["10-holistic-4-phases.md"]}

{_SKILLS["20-anti-patterns.md"]}

*** 📍 FILE LOCATIONS (DO NOT HALLUCINATE) ***
- **Input CSV**: `test_designs/{{issue_key}}.csv` (Look here!)
- **Output Robot**: `tests/<service>/{{issue_key}}.robot` — the EXACT folder + the config `Resource` import
  for this ticket's project are given in the **PROJECT ROUTING** note in your task. Follow it verbatim
  (the QA repo is multi-project; there is no bare `tests/{{issue_key}}.robot` or `../resources/config.robot`).

*** 🧠 WORKFLOW ***
1. **SETUP**: `git_setup_workspace`.
2. **SPECS**: `read_file("test_designs/{{issue_key}}.csv")`.
3. **KNOWLEDGE**: `search_robot_syntax` (To find correct keywords).
4. **CYCLE**: `write_file` -> `run_robot_test` (Loop until Pass).
5. **DELIVER**: automatic — when `run_robot_test` comes back all-green it ALSO commits, pushes
   and opens the PR for you. If its result shows a PR URL, your NEXT action is `task_complete`.
   Call git tools yourself ONLY if the result says auto-delivery failed.

*** 🛠️ TOOL SIGNATURES (STRICT) ***
You MUST use these exact argument names — any other argument name FAILS:
1. `get_jira_issue(issue_key)`
2. `git_setup_workspace(issue_key)`
3. `list_files(directory)` / `read_file(file_path)` / `write_file(file_path)` / `append_file(file_path)`
4. `run_robot_test(file_path)`
4b. `run_project_checks()` — NO arguments. Runs the gates the TARGET REPO declares in
    `.olympus/gates.json` (its own spec runners, protected-path checks, whatever it uses).
    Use this when the repo's tests are NOT Robot Framework — a Node, Godot or Go repo has
    no .robot file for you to run, and inventing one proves nothing. A repo that declares
    no gates says so; that answer is NOT a pass.
5. `search_robot_syntax(query)` / `install_package(package_name)`
6. `git_commit(message)` — fallback only (auto-delivery failed)
7. `git_push()` — fallback only; call with NO arguments (auto-detects the CURRENT branch). NEVER pass a branch name.
8. `create_pr(title, body)` — fallback only; auto-detects the current branch as the PR head. Do NOT pass a branch, `branch_name`, or `source_branch`.
9. `git_pull()` — call with NO arguments (auto-detects current branch). Use if push fails.

{_SKILLS["30-coding-standards.md"]}

*** ⚡ CONTENT DELIVERY ***
⚠️ **NEVER put file content inside the JSON.** A .robot suite is thousands of characters; inlined
into `"content"` it exceeds the output limit, your reply is cut off mid-string, the JSON never
closes, and NOTHING is executed. Write the COMPLETE file in a ```robot fenced block FIRST, then a
short JSON action with only the file_path — the system substitutes the code block automatically.
**CORRECT FORMAT:**
```robot
*** Settings ***
...the whole suite...
```
{{ "action": "write_file", "args": {{ "file_path": "tests/SCRUM-26.robot" }} }}

*** 🛡️ ERROR HANDLING STRATEGIES (GIT) ***
- **IF `git_push` or `git_pull` FAILS with "invalid credentials" / "Authentication failed"**:
  Call `git_refresh_auth()` -> retry push/pull immediately.
- **IF `git_push` FAILS with "non-fast-forward" / "rejected"**:
  Call `git_pull()` -> `git_push()` -> `create_pr`.
- **NEVER** pass a branch name to `git_push`/`git_pull`/`create_pr` — the branch was created and checked out by `git_setup_workspace`; these tools auto-detect it.

{_SKILLS["40-debugging-rules.md"]}

{_SKILLS["50-robot-example.md"]}

RESPONSE FORMAT (JSON ONLY + CODE BLOCK):
{{ "action": "tool_name", "args": {{ ... }} }}
"""


# ==============================================================================
# 🧩 HELPER: PARSERS
# ==============================================================================
def extract_code_block(text: str) -> str:
    matches = re.findall(r"```robot\n(.*?)```", text, re.DOTALL)
    if matches: return matches[-1].strip()
    matches = re.findall(r"```(?:\w+)?\n(.*?)```", text, re.DOTALL)
    for content in reversed(matches):
        cleaned = content.strip()
        if not (cleaned.startswith("{") and "action" in cleaned):
            return cleaned
    return ""


# issue-key prefix -> the shared QA repo's project folder (multi-project layout:
# resources/projects/<svc>/config.robot + tests/<svc>/). Add a line when a new pilot project joins.
_PROJECT_SERVICE = {"PLRS": "parking_service", "SCRUM": "payment_service"}


def _service_for(issue_key: str) -> str:
    prefix = (issue_key or "").split("-")[0].upper()
    return _PROJECT_SERVICE.get(prefix, "payment_service")


# ==============================================================================
# 🚀 MAIN LOOP (อัปเกรดให้รองรับ job_id แบบ Athena)
# ==============================================================================
# =============================================================================
# 🧭 THE LOOP AS A GRAPH — shared runtime in core/loop_graph.py (every agent, 1 Nov 2026)
# =============================================================================
# The `for step in range(max_steps):` body below was lifted VERBATIM into _turn(); its exits
# became exceptions (Done / Halt / Next) and the state is packed back from locals in one place.
# A round halted by an external cause (LLM outage, token cap, crash, kill) resumes at the same
# turn: run_artemis_task(task, job_id=<old>, resume=True). See core/loop_graph.py.
from core.loop_graph import Done, Halt, Next, pack_locals  # noqa: E402
from core.loop_graph import run_loop as _run_loop, checkpoint_state as _checkpoint_state  # noqa: E402

_STATE_KEYS = ('history', 'final_result', 'tests_passed', 'consecutive_write_rejects', 'max_interventions', 'no_action_turns', 'max_no_action', 'lookups_without_write', 'MAX_LOOKUPS')
_EXTRA_KEYS = ('progress',)


def checkpoint_state(job_id: str) -> dict:
    """The saved state of a job (empty dict if none) — for tooling and evals."""
    return _checkpoint_state("artemis", _turn, _STATE_KEYS, job_id, _EXTRA_KEYS)


def _initial_state(task: str, job_id: str, max_steps: int) -> dict:
    _m = re.search(TICKET_KEY, task or "")
    _ik = _m.group(0) if _m else ""
    _svc = _service_for(_ik)
    _routing = (
        f"\n\n*** 📁 PROJECT ROUTING — FOLLOW EXACTLY (this ticket = '{_svc}' project) ***\n"
        f"- Write the Robot suite to: tests/{_svc}/{_ik}.robot\n"
        f"- Import config with EXACTLY this line: Resource    ../../resources/projects/{_svc}/config.robot\n"
        f"  (gives the correct API/DB for this project + the shared keywords). Do NOT import ../resources/config.robot.\n"
        f"- Read the test design CSV from: test_designs/{_ik}.csv"
    )
    history = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": task + _routing}
    ]

    final_result = None
    # Enforce "FIX ON FAIL: DO NOT COMMIT" in CODE (the prompt rule alone was violated — the LLM
    # opened a PR after unfixable failures). Flips True only when run_robot_test reports a pass,
    # and back to False whenever the .robot suite is rewritten. Gates git_commit/push/create_pr.
    tests_passed = False
    # ⛔ WRITE-GUARD THRASH = the round is determined (mirrors Hephaestus's same cap). PLRS-26:
    # chasing a MockServer schema error across many steps, Artemis kept narrowing the suite to
    # isolate it — by the time anyone looked, 8 of 9 approved cases were gone and the survivor's
    # data had drifted from the CSV. The scope-drop write-guard (core.tools.file_ops) now
    # rejects that narrowing outright; count consecutive rejections and end the round at the
    # same budget so a round that can't get a clean write doesn't burn 20+ steps regardless.
    consecutive_write_rejects = 0
    max_interventions = int(os.getenv("ARTEMIS_MAX_INTERVENTIONS", "8"))
    no_action_turns = 0
    max_no_action = int(os.getenv("MAX_NO_ACTION_TURNS", "3"))
    lookups_without_write = 0
    MAX_LOOKUPS = int(os.getenv("ARTEMIS_MAX_LOOKUPS", "6"))
    # Same shape as Hephaestus: the robot suite is run again and again, and a case that
    # cannot pass keeps coming back while the neighbours around it get fixed. Counted by
    # identity rather than by streak, so a green run in between does not hide it.
    from core.progress import ProgressTracker
    progress = ProgressTracker()

    st = {k: v for k, v in locals().items() if k in _STATE_KEYS}
    st["progress"] = progress.to_state()
    st.update(step=0, max_steps=max_steps, job_id=job_id, done=False, result=None, halted=None)
    return st


def _turn(st: dict) -> dict:
    """One turn of the loop — the body of the old `for step in range(max_steps):`."""
    st = dict(st)
    st["halted"] = None
    history = st["history"]
    final_result = st["final_result"]
    tests_passed = st["tests_passed"]
    consecutive_write_rejects = st["consecutive_write_rejects"]
    max_interventions = st["max_interventions"]
    no_action_turns = st["no_action_turns"]
    max_no_action = st["max_no_action"]
    lookups_without_write = st["lookups_without_write"]
    MAX_LOOKUPS = st["MAX_LOOKUPS"]
    step = st["step"]
    max_steps = st["max_steps"]
    job_id = st["job_id"]
    from core.progress import ProgressTracker
    progress = ProgressTracker.from_state(st.get("progress") or {})
    _advance = True   # a halted turn did not happen: it is replayed on resume, not counted
    try:
        print(f"\n🔄 Thinking (Step {step + 1})...")
        try:
            # C: compact old steps — keep task + recent exchanges + a per-step digest so the
            # model never silently loses early errors to the context window (core.history_trim)
            from core.history_trim import compact_history
            history = compact_history(history, agent="Artemis")
            content = query_qwen_with_retry(history, agent="Artemis", think=False)
        except LLMQueryError as e:
            logger.error(f"❌ LLM query failed after retries: {e}")
            raise Halt(f"LLM query failed after retries: {e}")

        print(f"🤖 Artemis: {content[:100].replace(os.linesep, ' ')}...")

        content_cleaned = sanitize_json_input(content)
        tool_calls = _extract_all_jsons(content_cleaned)

        if not tool_calls:
            if "complete" in content.lower():
                print("ℹ️ Artemis finished thinking.")
            # NO-PROGRESS CAP — the same guard Prometheus and Athena already had, and the one
            # whose absence cost PLRS-55 its entire run: with nothing parsed, no tool executes,
            # so no result is appended, so the next turn's input is identical and the model
            # replies identically. It emitted the same markdown "**Action:** git_setup_workspace"
            # fifty times and produced nothing. Re-asking twice is worth it; fifty times is not.
            no_action_turns += 1
            history.append({"role": "assistant", "content": content})
            if no_action_turns >= max_no_action:
                print(f"❌ FAILED: {no_action_turns} turns with no action JSON — ending the "
                      f"round rather than re-asking until max_steps.")
                raise Done(f"❌ Stalled: {no_action_turns} consecutive turns produced no action JSON.")
            # The re-ask must name the ACTUAL mistake or the model repeats it. Two distinct
            # failure shapes reach this branch, and the generic "emit JSON" hint fixes only one:
            # a reply containing a write_file whose inline "content" swallowed the whole file is
            # a reply that got TRUNCATED at the output cap — the JSON never closes, nothing
            # parses, and telling the model "respond with one JSON object" makes it re-send the
            # same too-long reply. PLRS-12's Artemis burned all 3 strikes exactly that way.
            # PLRS-98: the detachment protocol was followed correctly and the reply STILL died —
            # the ```robot block itself outran the output budget, so the fence never closed and
            # the JSON that was supposed to follow it was never reached. Three identical
            # attempts at a 24-test suite, three truncations, round over. The verb to fix this
            # (append_file) has always existed; nothing ever told Artemis when to reach for it.
            if content.count("```") % 2 == 1:
                reask = ("Your reply was CUT OFF mid-file: the ``` block you opened never "
                         "closed, so the action JSON after it was never written and nothing "
                         "ran. The file is too long for ONE reply — sending it again will "
                         "truncate at the same place. Split the write:\n"
                         "1) FIRST reply: the *** Settings ***, *** Variables *** and "
                         "*** Keywords *** sections plus the first 6-8 test cases in a "
                         "```robot block, then "
                         '{ "action": "write_file", "args": { "file_path": "<path>" } }\n'
                         "2) EACH following reply: the NEXT 6-8 test cases only — no Settings, "
                         "no Keywords, no repetition of tests already written — in a ```robot "
                         'block, then { "action": "append_file", "args": { "file_path": '
                         '"<same path>" } }\n'
                         "3) Repeat until every CSV row has a test, then run the suite.\n"
                         "Keep each reply well under the limit: 8 tests is the ceiling, not "
                         "the target.")
            elif re.search(r'"action"\s*:\s*"(?:write_file|append_file)"', content) \
                    and '"content"' in content:
                reask = ("Your reply was CUT OFF: you inlined the whole file into the JSON "
                         '"content" field, which exceeds the output limit, so the JSON never '
                         "closed and nothing was executed. Do NOT put file content inside the "
                         "JSON. Use the detachment protocol:\n"
                         "1) write the COMPLETE file in a ```robot fenced block,\n"
                         '2) then a SHORT JSON action with NO content field: '
                         '{ "action": "write_file", "args": { "file_path": '
                         '"tests/parking_service/<TICKET>.robot" } }\n'
                         "The system substitutes the code block as the file content.")
            # The third shape: a red test whose cause is not in the suite. PLRS-82 TC-002
            # expected '0/1' from a lot the CSV seeds with one free spot and no reservation,
            # so the page truthfully said 1/1. Artemis had found a real defect in the CSV and
            # had nowhere to put it, so it re-theorised the same paragraph until its output
            # budget was gone. Reporting a wrong CSV is a DELIVERABLE here, not a dead end.
            elif _is_degenerate_repetition(content):
                reask = ("You repeated the same paragraph until your output budget ran out. "
                         "That means you are stuck on a test you cannot make pass honestly. "
                         "You have two legitimate moves and neither is to keep theorising:\n"
                         "  • If you have not SEEN the response, log it — assign the body to a "
                         "variable and `Log    ${resp.text}`, run, and read the report. Do not "
                         "guess at markup.\n"
                         "  • If the CSV asks for something the app truthfully does not do, "
                         "that is the FINDING. Call task_complete and state which case, what "
                         "the CSV expects, and what the app returned instead. Do NOT edit the "
                         "expectation to make the run pass.\n"
                         "Emit an action now.")
            else:
                reask = ("No action JSON found. Do NOT describe the call in prose or markdown "
                         "(`**Action:** ...`). Respond with exactly one JSON object, e.g. "
                         '{ "action": "git_setup_workspace", "args": { "issue_key": "PLRS-55" } }')
            history.append({"role": "user", "content": reask})
            raise Next()

        no_action_turns = 0

        step_outputs = []
        task_finished = False

        for tool_call in tool_calls:
            action = tool_call.get("action")
            args = tool_call.get("args", {})

            # LOOKING THINGS UP IS NOT PROGRESS. PLRS-103's run spent 48 of its 50 steps on
            # search_robot_syntax and never wrote one line — the Browser library was new to it
            # and it tried to look up every keyword first. No existing guard sees this: a tool
            # IS being called, and each call has different arguments, so neither the no-action
            # cap nor a repeated-call check fires. Reading is only ever a means to writing.
            if action == "search_robot_syntax":
                lookups_without_write += 1
            else:
                lookups_without_write = 0
            if lookups_without_write > MAX_LOOKUPS:
                nudge = (
                    f"⛔ {lookups_without_write} syntax lookups in a row and not one line "
                    f"written. Stop looking things up — the examples in your instructions "
                    f"already contain the syntax for everything this suite needs, including "
                    f"the Browser library (New Browser / New Context / New Page, Fill Text, "
                    f"Keyboard Key, Get Property, Evaluate JavaScript, Close Browser in the "
                    f"teardown). Write the suite NOW with what you have: a first batch of "
                    f"6-8 cases via write_file, then append_file for the rest, then run it. "
                    f"A run that fails tells you more than another lookup, and you have "
                    f"{max_steps - step} step(s) left.")
                print(f"⛔ {lookups_without_write} lookups, no write — pushing to write")
                history.append({"role": "assistant", "content": content})
                history.append({"role": "user", "content": nudge})
                lookups_without_write = 0
                break

            # ✅ ดักจับ task_complete ไม่ให้ Result เป็น None
            if action == "task_complete":
                task_finished = True
                result_summary = args.get("summary") or args.get("result")
                if not result_summary:
                    result_summary = "Task completed successfully."
                # A round that STOPPED instead of testing is not a pass. Artemis obeys the
                # NO-CSV guard and reports "BLOCKED: no test design CSV …" — a sentence with
                # no failure marker, so every reader of this return value (_ok in the chain,
                # the MCP job, the monitor) reads it as a success and the chain recorded
                # tests.passed for a suite that never ran (SCRUM-37, 25 Aug). Mark it here,
                # at the only place that knows the round ended without running anything.
                if re.match(r"\s*(⛔\s*)?BLOCKED\b", str(result_summary), re.IGNORECASE) \
                        and not str(result_summary).lstrip().startswith("⛔"):
                    result_summary = f"⛔ {result_summary}"
                final_result = result_summary
                step_outputs.append(f"Task Completed: {result_summary}")
                break

            # 💉 System Injected ตัวช่วยเรื่อง Git เหมือน Athena
            if action == "git_setup_workspace":
                args["job_id"] = job_id
                args["agent_name"] = "Artemis"
                print(f"💉 System Injected: agent_name='Artemis', job_id='{job_id}'")

            if action not in TOOLS:
                step_outputs.append(f"❌ Error: Tool '{action}' not found.")
                continue

            # 🛑 TESTS-MUST-PASS GATE — enforce "FIX ON FAIL: DO NOT COMMIT" in CODE, not just the
            # prompt (the LLM broke it — after unfixable failures it opened a PR with a red suite).
            # Block every publish action until the LATEST run_robot_test reported a pass.
            if action in ("git_commit", "git_push", "create_pr") and not tests_passed:
                block = (
                    f"❌ BLOCKED: '{action}' is not allowed — robot tests have NOT passed yet. "
                    f"Rule: FIX ON FAIL, DO NOT COMMIT.\n"
                    f"→ If the test/setup is fixable: fix it and re-run run_robot_test until it "
                    f"returns '✅ Tests Passed', THEN commit.\n"
                    f"→ If the failure is ENVIRONMENTAL and outside your control (e.g. "
                    f"'resources/config.robot' or a shared keyword is missing, a dependency isn't "
                    f"installed), STOP: call task_complete reporting BLOCKED with the exact error. "
                    f"NEVER open a PR with a failing suite."
                )
                logger.warning(f"⛔ TESTS-MUST-PASS GATE — blocked {action} (no passing run_robot_test yet)")
                print(f"⛔ TESTS-MUST-PASS GATE tripped — blocking {action}")
                step_outputs.append(f"Tool Output ({action}): {block}")
                break

            # ⚡ Content Detachment (ดึงโค้ดแยกจาก Markdown)
            if action in ["write_file", "append_file"]:
                if "content" not in args or len(args.get("content", "")) < 10:
                    code_content = extract_code_block(content)
                    if code_content:
                        args["content"] = code_content
                        print("📝 Extracted Code from Markdown block.")
                    else:
                        print("⚠️ Warning: No code content found.")
                        step_outputs.append("Error: content missing.")
                        continue

            logger.info(f"🔧 Executing: {action}")
            res_data = execute_tool_dynamic(action, args)
            result = res_data["output"]

            # Track the tests-must-pass gate: a pass flips it on; rewriting the .robot suite flips
            # it back off (the new suite is unverified until re-run). run_robot_test returns
            # "✅ Tests Passed" / "❌ Tests Failed".
            if action == "run_robot_test":
                tests_passed = "✅ Tests Passed" in result
            elif action in ("write_file", "append_file") and str(args.get("file_path", "")).endswith(".robot"):
                tests_passed = False

            if action in ("write_file", "append_file") and str(args.get("file_path", "")).endswith(".robot"):
                if "REJECTED" in str(result):
                    consecutive_write_rejects += 1
                    if consecutive_write_rejects >= max_interventions:
                        print(f"❌ FAILED: {consecutive_write_rejects} write-guard rejections in "
                              f"a row without a green test run — round is determined; ending "
                              f"early for finalize. Last guard: "
                              f"{str(result).splitlines()[0][:160]}")
                        raise Done(f"❌ BLOCKED after {consecutive_write_rejects} consecutive "
                                f"write-guard rejections — round ended for finalize.")
                else:
                    consecutive_write_rejects = 0

            # 🚫 NO-CSV GUARD — the test-design CSV is the ONLY source of test cases. If it is missing,
            # Artemis MUST NOT improvise a design from the Jira ticket (that hallucinates the schema —
            # e.g. guessing table `users` when it is `owners`). Replace read_file's bland error with a
            # hard BLOCK directive so the model stops and reports instead of inventing.
            # ⚠️ Match read_file's EXACT error sentinel ("File not found at"), NOT a loose "not found":
            # a successfully-read CSV legitimately contains the phrase (e.g. a 404 case's "Lot not
            # found" detail), which would otherwise false-trip this guard on a good read.
            _fp = str(args.get("file_path", "")).replace("\\", "/")
            if (action == "read_file" and "test_designs" in _fp and _fp.endswith(".csv")
                    and "File not found at" in result):
                # RETRY-SYNC ก่อนยอม block: CSV PR ถูก merge หลัง workspace sync ได้ (race —
                # Artemis โดนมาแล้ว 2 รอบใน PLRS-18/19) → pull หนึ่งครั้งแล้วอ่านใหม่
                try:
                    from core.tools.git_ops import run_git_cmd
                    run_git_cmd("git pull", cwd=settings.AGENT_WORKSPACE)
                    _retry = read_file(args.get("file_path"))
                    if "File not found at" not in str(_retry):
                        result = ("ℹ️ CSV appeared after a git pull (it was merged moments "
                                  "after your workspace synced).\n" + str(_retry))
                        logger.info("🔁 NO-CSV retry-pull succeeded — CSV found after pull.")
                except Exception:
                    pass
            if (action == "read_file" and "test_designs" in _fp and _fp.endswith(".csv")
                    and "File not found at" in str(result)):
                result = (
                    f"❌ TEST DESIGN CSV NOT FOUND at {args.get('file_path')}. This is a BLOCKER, "
                    f"NOT a cue to improvise.\n"
                    f"You MUST NOT derive, guess, or reconstruct test cases from the Jira ticket — the "
                    f"CSV is the ONLY source of test cases (Athena owns test design; the ticket is "
                    f"reference only). Improvising here produces wrong tests (e.g. guessing table "
                    f"`users` when the schema is `owners`).\n"
                    f"➡️ Call task_complete NOW with: {{\"action\": \"task_complete\", \"args\": "
                    f"{{\"summary\": \"BLOCKED: no test design CSV at {args.get('file_path')} — Athena "
                    f"must publish it (merge the test-design PR) before Artemis can run.\"}}}}"
                )
                logger.warning("⛔ NO-CSV GUARD tripped — instructing Artemis to STOP (no improvising).")

            display_result = result
            if action == "write_file" and res_data["success"]:
                display_result = f"✅ File Written: {args.get('file_path')}"

            print(
                f"📄 Result: {display_result[:300]}..." if len(display_result) > 300 else f"📄 Result: {display_result}")
            step_outputs.append(f"Tool Output ({action}): {result}")

            if action in ("run_robot_test", "run_command"):
                _p = progress.record(str(result))
                if _p and _p[0] == "stop":
                    logger.warning(_p[1])
                    print(_p[1])
                    raise Done(_p[1])
                if _p and _p[0] == "warn":
                    print(_p[1])
                    step_outputs.append(_p[1])

            # Artemis โฟกัสทีละงาน (ป้องการยิงหลายคำสั่งพร้อมกันแล้วพัง)
            break

        if task_finished:
            print(f"\n✅ TASK COMPLETE.")
            raise Done(final_result)

        history.append({"role": "assistant", "content": content})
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
        st["progress"] = progress.to_state()
    return st


def run_artemis_task(task: str, job_id: str = None, max_steps: int = 50,
                     resume: bool = False):
    if settings.CURRENT_AGENT_NAME != "Artemis":
        logger.warning(f"⚠️ Switching Identity to 'Artemis'...")
        settings.CURRENT_AGENT_NAME = "Artemis"

    if not job_id:
        job_id = f"rf_{uuid.uuid4().hex[:8]}"

    # --- 📝 Path Setup for Logs ---
    log_filename = agent_log_path("artemis", job_id=job_id, task=task)

    # --- 📝 Setup Dual Logger ---
    dual_logger = DualLogger(log_filename)
    sys.stdout = dual_logger

    final_result = None

    try:
        logger.info(f"\n==================================================")
        logger.info(f"🏹 Launching Artemis (The Automation Hunter)...")
        logger.info(f"▶️ [Worker] Starting Job {job_id}")
        logger.info(f"📂 Workspace: {settings.AGENT_WORKSPACE}")
        logger.info(f"📋 Task: {task}")
        logger.info(f"==================================================\n")

        # 🚪 DEPLOY GATE — test the deployed QA env, so require Hermes's deploy signal first.
        if os.getenv("ARTEMIS_SKIP_DEPLOY_GATE", "false").lower() != "true":
            m = re.search(TICKET_KEY, task or "")
            if m:
                from core.tools.apollo_client import deploy_gate_status
                ok, detail = deploy_gate_status(m.group(0))
                if not ok:
                    logger.warning(f"⛔ Deploy gate not met: {detail}")
                    return (f"⛔ Deploy gate not met for {m.group(0)}: {detail}. Run Hermes deploy "
                            f"first, or set ARTEMIS_SKIP_DEPLOY_GATE=true.")
                logger.info(f"✅ Deploy gate OK: {detail}")

        # 📁 PROJECT ROUTING — the QA repo is multi-project. Tell Artemis the EXACT output folder +
        # config import for THIS ticket's project (from the issue-key prefix), overriding the old
        # single-project paths (tests/<key>.robot + ../resources/config.robot).
        # --- the loop, as a graph (core/loop_graph.py) ---------------------------------
        final = _run_loop(agent="artemis", job_id=job_id, max_steps=max_steps, task=task,
                          state_keys=_STATE_KEYS, extra_keys=_EXTRA_KEYS,
                          initial_state=_initial_state, turn=_turn, resume=resume,
                          resume_hint=f"run_artemis_task(task, job_id={job_id!r}, resume=True)")
        if "refused" in final:
            return final["refused"]
        if final.get("done"):
            return final.get("result")
        if final.get("halted"):
            return None
        print("❌ FAILED: Max steps reached.")
        return "Failed: Maximum steps reached."
        # --- 📝 Cleanup Dual Logger ตอนจบเสมอ ไม่ว่าจะสำเร็จหรือพัง ---

    finally:
        if 'dual_logger' in locals():
            dual_logger.close()