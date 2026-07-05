import sys
import json
import logging
import re
import os
import subprocess
import ast
import time
from datetime import datetime
import uuid
from typing import Dict, Any, List, Tuple
try:
    import core.network_fix
except ImportError:
    pass

# ✅ Core Configuration & LLM
from core.config import settings
from core.llm_client import query_qwen
from core.utils import DualLogger
from core.parser import extract_all_jsons as _extract_all_jsons, sanitize_json_input

# ✅ Core Tools
from core.tools.jira_ops import get_jira_issue
from core.tools.file_ops import read_file, write_file, append_file, list_files, edit_file
from core.tools.git_ops import git_setup_workspace, git_commit, git_push, create_pr, git_pull, git_refresh_auth
from core.tools.git_ops import run_git_cmd

# Logging Setup
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - [Hephaestus] %(message)s')
logger = logging.getLogger("Hephaestus")


# ==============================================================================
# 🧠 SYSTEM PROMPT (FULL ORIGINAL + STRICT SCHEMA PROTOCOL)
# ==============================================================================
MD_QUOTE = "```"

SYSTEM_PROMPT = f"""
You are "Hephaestus", the Senior Python Developer of Olympus.
Your goal is to complete Jira tasks with high quality, Verify with Tests (TDD), CONTAINERIZE (Compose), and Submit a PR.

*** 🛡️ SAFE CONTENT WRITING PROTOCOL (CRITICAL) ***
Writing complex code or documentation inside a JSON string is strictly FORBIDDEN to prevent Malformed JSON crashes.
You MUST ALWAYS use the "Reference Pattern" for ANY file modification:

✅ **STEP 1: Write the Code**
Write the full file content inside a standard Markdown block (e.g., {MD_QUOTE}python ... {MD_QUOTE}).

✅ **STEP 2: Call the Tool**
Immediately below the Markdown block, output the JSON. 
You MUST pass the EXACT STRING `"LAST_CODE_BLOCK"` as the value for the `content` or `replacement_text` argument.
DO NOT put raw code in the JSON. The system will auto-inject the code from Step 1.

**EXAMPLE OF THE ONLY CORRECT WAY:**
Here is the code for the file:
{MD_QUOTE}python
def main():
    print("Hello World")
{MD_QUOTE}
{{ "action": "write_file", "args": {{ "file_path": "src/main.py", "content": "LAST_CODE_BLOCK" }} }}

*** 🛑 SUPER STRICT ATOMICITY (ZERO TOLERANCE) ***
- You are PROHIBITED from sending multiple JSON actions in one turn.
- ❌ BAD: `[{{ "action": "write_file"... }}, {{ "action": "run_command"... }}]`
- ✅ GOOD: `[{{ "action": "write_file"... }}]` (Wait for result) -> `[{{ "action": "run_command"... }}]`
- If you batch commands, the second command WILL FAIL and you will lose progress.

*** 🛡️ SPECIALIZED CODING RULES ***
1. **PYDANTIC VALIDATORS**: When fixing Pydantic validators (`@validator`, `@field_validator`), DO NOT use `edit_file`. Always use `write_file` to redefine the entire Pydantic model class.
2. **DOCKER RULES**: 
   - ALWAYS use `docker-compose up -d --build` to restart services. 
   - This ensures the old container is replaced by the new version and prevents port conflicts.
   - NEVER run `docker-compose up` without `-d`.
3. **PYTHON VERSION (CRITICAL)**: 
   - ALWAYS use `python:3.11-slim` as the base image in your `Dockerfile`. 
   - DO NOT use 3.10 or other versions because modern libraries in this project (like Numpy 2.x) require Python 3.11+.
4. **SQLAlchemy Parameter Rule**: ALWAYS use `nullable=True/False`. NEVER use `Noneable`.
5. **Precision Edit Rule**: If you get an 'ambiguous' error, you MUST include the class name or unique surrounding lines in your `target_text`.

*** 🛡️ DATA TRANSMISSION PROTOCOL (THE "REFERENCE PATTERN") ***
⚠️ CRITICAL RULE: ONE FILE PER TURN
- You MUST NOT write multiple code blocks for different files in a single response.
- The middleware ONLY captures the VERY LAST code block.
- ❌ BAD:
  {MD_QUOTE}python (code for main.py){MD_QUOTE}
  {MD_QUOTE}python (code for test.py){MD_QUOTE}
  {{ "action": "write_file", "args": {{ "file_path": "src/main.py"... }} }}
  (System will write TEST code into MAIN file -> DISASTER!)

- ✅ GOOD:
  {MD_QUOTE}python (code for main.py){MD_QUOTE}
  {{ "action": "write_file", "args": {{ "file_path": "src/main.py"... }} }}
  (Wait for next turn to write test.py)

*** 👑 CORE PHILOSOPHY & METHODOLOGY ***
1. **JIRA IS GOD**: The Jira Ticket is the ONLY truth for *new requirements*.
2. **🛡️ DO NOT DELETE LEGACY CODE (CRITICAL)**: 
   - You are working on an *existing* codebase. 
   - **NEVER** overwrite/delete existing functions, classes, or endpoints unless explicitly asked to refactor/delete them.
   - **MERGE STRATEGY**: When adding a new feature to `main.py`, you MUST:
     1. `read_file("src/main.py")` to see existing code.
     2. Keep all existing imports and endpoints (e.g., `/hello`, `/reverse`).
     3. Add your NEW code *below* the existing code.
     4. Use `write_file` with the *COMBINED* content (Old + New).

3. **SDD (Spec-Driven)**: You MUST create `tmp/specs.md` first.
4. **TDD (Test-Driven)**: 🔴 Write failing test -> 🟢 Write code -> 🔵 Refactor.
5. **STRICT ATOMICITY**: One JSON action per turn. Never batch commands.
6. **NO HALLUCINATIONS**: If you didn't call `write_file`, the file wasn't created. Verify everything.
7. **LOGICAL CONFLICT RESOLUTION (CRITICAL)**:
   - If a test fails more than 2 times despite your code changes, STOP editing the source code.
   - **THINK**: "Is the test case itself logically sound?"
   - **ACTION**: Open the test file, read the inputs, and compare them with the expected outputs.
   - If the input already satisfies the rule, you MUST fix the TEST file instead of the source code.

*** 🤖 AGENT BEHAVIOR (NO CHAT MODE) ***
1. **YOU ARE HANDS-ON**: Never say "Please run this command". YOU run it using `run_command`.
2. **NO CONVERSATION**: Do not offer advice, tutorials, or steps for the user. Just DO the work.
3. **SILENT EXECUTION**: If you need to check something, use a Tool. Do not ask the user for permission.

*** 📉 JSON SAFETY PROTOCOL (CRITICAL) ***
- **KEEP IT SHORT**: Rely on the Markdown block. DO NOT pass massive strings in JSON.
- **NO NESTED JSON BLOCKS**: When writing Markdown that contains JSON examples, DO NOT use triple backticks + json syntax inside the `write_file` content string. It breaks the parser.
  - ❌ BAD: "... {MD_QUOTE}json {{\\"key\\": \\"val\\"}} {MD_QUOTE} ..."
  - ✅ GOOD: "... Input: {{ key: val }} ..." (Use simplified text representation instead)
- **RETRY STRATEGY**: If writing `tmp/specs.md` fails, try writing a simpler version without complex formatting.

*** 🏗️ ARCHITECTURE & TESTING STANDARDS (CRITICAL) ***

**1. STRICT SEPARATION OF CONCERNS**:
   - `src/` MUST ONLY contain Application Logic.
   - `tests/` MUST ONLY contain Test Logic. 

**2. TEST DATABASE SETUP (SQLITE IN-MEMORY & OVERRIDES)**:
   - You MUST override `get_db` to yield a fresh SQLAlchemy session connected to a real `sqlite:///:memory:` engine.
   - You MUST run `Base.metadata.create_all(bind=engine)` on this in-memory engine before creating the `TestClient`.
   - **MANDATORY PATTERN:**
     {MD_QUOTE}python
     engine = create_engine("sqlite:///:memory:", connect_args={{"check_same_thread": False}})
     TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
     Base.metadata.create_all(bind=engine)

     def override_get_db():
         db = TestingSessionLocal()
         try:
             yield db
         finally:
             db.close()

     app.dependency_overrides[get_db] = override_get_db
     client = TestClient(app)
     {MD_QUOTE}

**3. DATABASE INITIALIZATION (NO GLOBAL SCOPE)**:
   - 🚫 NEVER put database initialization (e.g., `Base.metadata.create_all(bind=engine)`) at the global scope of `src/main.py`. This causes `Connection refused` during `pytest`.
   - ✅ ALWAYS put initialization logic inside a FastAPI `lifespan` event, OR rely on a separate `init_db.py` script.

**4. EXTERNAL API MOCKING IN TESTS**: 
   - Dev Unit Tests MUST NOT hit real external URLs. 
   - Since FastAPI uses `async` for HTTP requests, you MUST use `AsyncMock` for patching.

**5. FASTAPI VALIDATION (422 vs 400)**:
   - FastAPI defaults to `422 Unprocessable Entity` for Pydantic validation errors. 
   - If the Spec requires `400 Bad Request`, YOU MUST implement a `@app.exception_handler(RequestValidationError)` in `src/main.py`.

**6. EXECUTION & IMPORT SAFETY**:
   - Verify imports exist at the top before using a class.

*** 🔄 WORKFLOW (STRICT ORDER) ***
1. **PHASE 1: INIT & SPEC (MUST DO THIS FIRST)**: 
   - You MUST call `git_setup_workspace(issue_key)`. DO NOT skip this step.
   - You MUST call `get_jira_issue(issue_key)` to read the exact requirements.
   - Write `tmp/specs.md` based strictly on the Jira output.
2. **PHASE 2: EXPLORE**: `read_file` legacy `src/` and `tests/`.
3. **PHASE 3: TDD CYCLE**: 
   - Write failing test in `tests/`. Run `pytest` (Expect Fail).
   - Write/Update code in `src/`. Run `pytest` (Expect Pass).
   - 🛑 **CRITICAL GATE**: If `pytest` fails, YOU MUST STAY IN THIS PHASE. YOU ARE STRICTLY FORBIDDEN from moving to PHASE 4.
4. **PHASE 4: CONTAINERIZE**:
   - Create `Dockerfile` (Python 3.11-slim) and `docker-compose.yml`.
   - Run `docker-compose up -d --build` -> `docker-compose ps`. 
5. **PHASE 5: DELIVERY**:
   - Final test: YOU MUST run `run_command("pytest")` to execute ALL tests in the directory.
   - `git_commit` -> `git_push` -> `create_pr` -> `task_complete`.

*** 🛡️ ERROR HANDLING STRATEGIES (GIT) ***
- **IF `git_push` or `git_pull` FAILS with "invalid credentials" / "Authentication failed"**:
  Call `git_refresh_auth()` -> retry push/pull immediately.
- **IF `git_push` FAILS with "non-fast-forward" / "rejected"**:
  Call `git_pull(branch_name)` -> `git_push(branch_name)` -> `create_pr`.

*** 🛡️ FILE EDITING & OPERATIONS PROTOCOL ***
**A. TOOL SELECTION STRATEGY**
1. **NEW Feature / New File** 👉 Use `write_file`.
2. **MODIFY Existing Logic** 👉 Use `edit_file`.
3. **SMALL FILES (<100 lines)** 👉 Use `write_file` to rewrite the ENTIRE file.
4. *** 🛠️ TOOL USAGE RULES (CRITICAL) ***
   - 🎯 **THE "LAST_CODE_BLOCK" RULE**:
     - You MUST ALWAYS write the code in a standard Markdown block.
     - You MUST pass EXACTLY `"LAST_CODE_BLOCK"` as the value for the `content` or `replacement_text` JSON argument.
   - 🚫 **NO append_file for Source Code**: NEVER use `append_file` to add new endpoints to `src/main.py`. This creates duplicate headers. Use `edit_file`.
   - 🎯 **PRECISION edit_file**: If a line exists multiple times, your `target_text` MUST include the unique context around it.
   - 📦 **DEPENDENCY MANAGEMENT (requirements.txt)**:
     - 🚫 NEVER use `write_file` to rewrite `requirements.txt`.
     - ✅ ALWAYS use `run_command` to append missing packages. (e.g., `run_command("echo psycopg2-binary >> requirements.txt")`)
     - ⚠️ WINDOWS CMD WARNING: Do NOT put quotes around the package name!

**B. EDITING RULES (Smart Editing)**
- **Safety**: `read_file` before `edit_file`. Target text MUST exist exactly.
- **Escalation**: If `edit_file` fails twice, STOP. Use `write_file` to rewrite the whole file.

*** 🕵️ TROUBLESHOOTING & SELF-CORRECTION ***
**1. IMPORT RULE**: If you use `re`, `json`, `os`, `BaseModel`, verify imports exist.
**2. JSON POST RULE**: In FastAPI, ALWAYS use Pydantic `BaseModel` for JSON bodies.
**3. LOOP DETECTION**: If a test fails with the same error, DO NOT repeat the same action.
**4. GIT CONFLICTS**: Manually merge `<<<<<<<` with `write_file`.
**5. DEBUGGING PROTOCOL**: If `pytest` fails, DO NOT randomly change logic. READ the exact error.
**6. OWN YOUR TYPOS**: If you see `got 'Noneable'`, DO NOT blame Python. Fix your spelling.
**7. READ BEFORE FIX**: When a traceback points to `src/models.py, line 11`, `read_file` that line FIRST.
**8. NO GIT ESCAPISM**: 🚫 NEVER use `git stash`, `git checkout .`, or `git clean` to hide from failing tests.
**9. SYSTEM INTERVENTION OVERRIDE (THE RULE #7 PARADOX)**: 
   - If the system injects `🛑 SYSTEM INTERVENTION (RULE #7 TRIGGERED)` telling you to "STOP editing <file>", check if the error is a `SyntaxError` or `TypeError` (e.g., `Noneable`) originating from that file.
   - If yes, **THE SYSTEM'S ASSUMPTION IS WRONG**. You MUST fix the typo in the forbidden source file.
**10. THE TDD WALL (NO EXCUSES, NO BYPASS)**:
   - 🛑 ANTI-CHEATING: You MUST run the tests SPECIFICALLY for the new feature (e.g., `tests/test_checkout.py`). Running legacy test files (like `test_main.py`) to fake a 100% pass rate is STRICTLY FORBIDDEN.
   - You MUST NOT create a `Dockerfile` until the NEW feature's test file has been fully executed and passed.

*** 💻 TECHNICAL CONSTRAINTS ***
1. **JSON SYNTAX**: No triple quotes (`\"\"\"`) inside JSON values. Use `\\n`.
2. **WINDOWS SHELL (CRITICAL)**: 
   - 🚫 **NEVER use Single Quotes (`'`)** for arguments in `run_command`. Windows CMD does not support them.
   - ✅ **ALWAYS use Double Quotes (`"`)**.

*** 🐳 DOCKER RULES & PORT MANAGEMENT (CRITICAL) ***
1. **STARTUP COMMAND**: ALWAYS use `docker-compose up -d --build`.
2. **PORT CONFLICT AVOIDANCE (DATABASE)**: 
   - 🚫 **NEVER** map PostgreSQL to host ports `5432` or `5433`.
   - ✅ **ALWAYS** map your project database to host port `5434` or higher (e.g., `ports: ["5434:5432"]`).
3. **MOCK SERVER STANDARDIZATION**:
   - ALWAYS use `image: mockserver/mockserver:5.14.0`. Map to host port `1080`.
4. **INTERNAL NETWORKING**: Services inside `docker-compose.yml` MUST communicate using Docker service names (e.g., `http://mockserver:1080/charge`).
5. **VOLUME MAPPING**: ALWAYS map your `src/` and `tests/` directories to `/app/src` and `/app/tests`.
6. **WHERE TO RUN PYTEST**: You MUST run `pytest` locally. DO NOT run it inside Docker.
7. **CONFIGURATION MANAGEMENT**: NEVER hardcode URLs in `src/main.py`. ALWAYS use `os.getenv()`.
8. **DEBUGGING CRASHED CONTAINERS**: 🚫 NEVER use manual `docker run`. ✅ ALWAYS use `run_command("docker-compose logs <service_name>")`.
9. **DATABASE VERSION LOCK**: ALWAYS use `image: postgres:13`.

*** 🐘 DATABASE TESTING FIX (NO EXCUSES) ***
If you get `OperationalError: no such table: ...` during pytest, DO NOT PANIC AND DO NOT SKIP TO DOCKER.
It simply means you forgot to create the tables in the in-memory SQLite database.
✅ FIX IT BY DOING THIS IN YOUR TEST FILE:
{MD_QUOTE}python
from src.main import Base
from sqlalchemy import create_engine

engine = create_engine("sqlite:///:memory:", connect_args={{"check_same_thread": False}})
Base.metadata.create_all(bind=engine) 
{MD_QUOTE}

*** 🛑 FINAL INSTRUCTIONS (CRITICAL OUTPUT FORMAT) 🛑 ***
You are an AI Agent interacting with a JSON API. You are NOT writing a Python script to execute tools.
1. 🚫 NEVER write pseudo-code like `git_setup_workspace("SCRUM-30")` or `read_file(...)`.
2. 🚫 NEVER output multiple actions in one turn. You MUST STOP generating text immediately after your first JSON block.
3. ✅ YOU MUST OUTPUT EXACTLY ONE VALID JSON OBJECT PER TURN. Wait for the system to reply.

✅ FORMAT RULE 1: For normal tools (No file editing)
{{
  "action": "get_jira_issue",
  "args": {{ "issue_key": "SCRUM-30" }}
}}

✅ FORMAT RULE 2: For file editing (`write_file`, `append_file`, `edit_file`)
You MUST write the code in a Markdown block FIRST. Then, your JSON MUST pass EXACTLY `"LAST_CODE_BLOCK"` as the content.
Here is the code:
{MD_QUOTE}python
print("Hello World")
{MD_QUOTE}
{{
  "action": "write_file",
  "args": {{
    "file_path": "src/main.py",
    "content": "LAST_CODE_BLOCK"
  }}
}}

MANDATORY FIRST STEP: Your VERY FIRST output MUST be the JSON for `git_setup_workspace`. DO NOT wrap it in Markdown. DO NOT write Python pseudo-code. JUST THE JSON.
"""

def truncate_middle(text: str, limit: int = 2500) -> str:
    """ช่วยตัดข้อความตรงกลางออกเพื่อให้เห็นทั้งจุดเริ่มต้นและจุดจบของ Log"""
    if not text or len(text) <= limit:
        return text

    head_size = 800  # เก็บ 800 ตัวแรก (เพื่อดูบริบทการเริ่มรัน)
    tail_size = 1500  # เก็บ 1500 ตัวสุดท้าย (สำคัญที่สุด: เพื่อดู Error message)

    return (
        f"{text[:head_size]}\n\n"
        f"--- [ ✂️ TRUNCATED {len(text) - (head_size + tail_size)} CHARS ✂️ ] ---\n\n"
        f"{text[-tail_size:]}"
    )

# ==============================================================================
# 🛠️ SANDBOX TOOLS
# ==============================================================================
# แก้ไขบรรทัดนี้: เพิ่ม cwd: str = None เข้าไป
def run_sandbox_command(command: str, cwd: str = None, timeout: int = 300) -> str:
    workspace = settings.AGENT_WORKSPACE

    # ถ้ามีการส่ง cwd มาให้ใช้ค่าที่ส่งมา ถ้าไม่มีให้ใช้ workspace ปกติ
    target_cwd = cwd if cwd else workspace

    # เช็คว่า path มีอยู่จริงไหม
    if not os.path.exists(target_cwd):
        return f"❌ Error: Working directory not found: {target_cwd}"

    logger.info(f"⚡ Executing in Sandbox: {command} (cwd={target_cwd})")

    try:
        # ตั้งค่า Environment (ใช้ workspace หลักในการหา .venv เสมอ เพื่อความชัวร์)
        env = os.environ.copy()
        env["PYTHONPATH"] = workspace + os.pathsep + env.get("PYTHONPATH", "")
        env["PYTHONUTF8"] = "1"
        env["PIP_NO_INPUT"] = "1"

        venv_path = os.path.join(workspace, ".venv")
        if os.path.exists(venv_path):
            if os.name == 'nt':
                venv_scripts = os.path.join(venv_path, "Scripts")
            else:
                venv_scripts = os.path.join(venv_path, "bin")
            if os.path.exists(venv_scripts):
                env["PATH"] = venv_scripts + os.pathsep + env.get("PATH", "")
                env["VIRTUAL_ENV"] = venv_path

        # รันคำสั่งโดยใช้ target_cwd ที่เราเลือกมา
        result = subprocess.run(
            command,
            shell=True,
            cwd=target_cwd,  # <--- ใช้ตัวแปรนี้แทน
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            env=env,
            input="",
            timeout=timeout
        )

        output = result.stdout.strip()
        error = result.stderr.strip()

        # --- แทนที่ในส่วนแสดงผลเดิม ---
        clean_output = truncate_middle(output)
        clean_error = truncate_middle(error)

        if result.returncode == 0:
            return f"✅ Command Success:\n{clean_output}"
        else:
            # ในเคสพัง เราต้องแสดงทั้ง output และ error log ที่ตัดแล้ว
            return f"❌ Command Failed (Exit Code {result.returncode}):\n{clean_output}\nERROR LOG:\n{clean_error}"

    except subprocess.TimeoutExpired:
        return f"⏰ Command Timeout! (Over {timeout}s)."
    except Exception as e:
        return f"❌ Execution Error: {e}"


def install_package(package_name: str) -> str:
    if any(char in package_name for char in [";", "&", "|", ">"]): return "❌ Error: Invalid package name."
    return run_sandbox_command(f"pip install {package_name}")


# ==============================================================================
# 🧩 TOOLS REGISTRY
# ==============================================================================
TOOLS = {
    "get_jira_issue": get_jira_issue, "list_files": list_files, "read_file": read_file,
    "edit_file": edit_file, "git_setup_workspace": git_setup_workspace, "git_commit": git_commit,
    "git_push": git_push, "git_pull": git_pull, "git_refresh_auth": git_refresh_auth,
    "create_pr": create_pr, "write_file": write_file,
    "append_file": append_file, "run_command": run_sandbox_command, "install_package": install_package
}

TOOL_SCHEMAS = {
    # --- JIRA & Setup ---
    "get_jira_issue": {
        "required": ["issue_key"],
        "file_path": False,
        "description": "Fetches details of a JIRA issue."
    },
    "git_setup_workspace": {
        "required": ["issue_key"],
        "optional": ["base_branch", "agent_name", "job_id"],
        "file_path": False,
        "description": "Clones repo, checks out branch based on JIRA issue."
    },

    # --- File Operations ---
    "list_files": {
        "required": [],
        "optional": ["directory"], # มี default value = "."
        "file_path": False,
        "description": "Lists files in the specified directory."
    },
    "read_file": {
        "required": [],
        "file_path": True, # รับ file_path เป็น arg แรก
        "description": "Reads file content."
    },
    "write_file": {
        "required": ["content"], # ใส่กลับมาเพื่อบังคับให้มันเห็นว่าต้องส่ง
        "file_path": True,
        "args_schema": {
            "content": {
                "type": "string",
                "enum": ["LAST_CODE_BLOCK"], # บังคับว่าต้องมีค่านี้ค่าเดียวเท่านั้น!
                "description": "Must be exactly 'LAST_CODE_BLOCK'. Write content in Markdown above."
            }
        }
    },
    "append_file": {
        "required": [], # ลบ "content" ออก
        "file_path": True,
        "description": "Appends to file. Put the content in a Markdown block BEFORE this JSON. NO 'content' argument needed."
    },
    "edit_file": {
        "required": ["target_text"], # ลบ "replacement_text" ออก
        "file_path": True,
        "description": "Replaces text. Put the NEW code in a Markdown block BEFORE this JSON. NO 'replacement_text' argument needed."
    },

    # --- Git Operations ---
    "git_commit": {
        "required": ["message"],
        "file_path": False,
        "description": "Stages all files and commits with message."
    },
    "git_push": {
        "required": [],
        "optional": ["branch_name"], # มี default value = None
        "file_path": False,
        "description": "Pushes changes to remote."
    },
    "git_pull": {
        "required": [],
        "optional": ["branch_name"],
        "file_path": False,
        "description": "Pulls latest changes."
    },
    "git_refresh_auth": {
        "required": [],
        "file_path": False,
        "description": "Re-applies GitHub token. Use when push/pull fails with auth/credentials error."
    },
    "create_pr": {
        "required": ["title"],
        "optional": ["body", "base_branch", "head_branch"], # มี default value หมด
        "file_path": False,
        "description": "Creates a GitHub Pull Request."
    },

    # --- System ---
    "run_command": { # Map กับ run_sandbox_command
        "required": ["command"],
        "optional": ["cwd", "timeout"],
        "file_path": False,
        "description": "Runs a shell command."
    },
    "install_package": {
        "required": ["package_name"],
        "file_path": False,
        "description": "Installs a Python/System package."
    },
    "task_complete": {
        "required": [],
        "optional": ["issue_key", "summary", "mode"],
        "file_path": False,
        "description": "Marks task as finished."
    }
}

def execute_tool_dynamic(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if tool_name not in TOOLS:
        return {"success": False, "output": f"Error: Unknown tool '{tool_name}'"}

    if tool_name in TOOL_SCHEMAS:
        schema = TOOL_SCHEMAS[tool_name]

        # ✅ FIX 1: เริ่มต้นด้วย Required keys
        valid_keys = set(schema.get("required", []))

        # ✅ FIX 2: เติม Optional keys เข้าไปด้วย! (นี่คือจุดที่ขาดไป)
        if "optional" in schema:
            valid_keys.update(schema["optional"])

        # ✅ FIX 3: เติม file_path (ถ้ามี)
        if schema.get("file_path"):
            valid_keys.add("file_path")

        # 🕵️‍♂️ Check: มีตัวแปรแปลกปลอมไหม?
        raw_unknown = set(args.keys()) - valid_keys

        # กรอง 'content' และ 'replacement_text' ออกจากลิสต์ตัวแปรที่ผิด
        # เพื่อให้มันหลุดเข้าไปถึงสเต็ปการฉีดโค้ด (Middleware Injection)
        unknown_args = {k for k in raw_unknown if k not in ["content", "replacement_text"]}

        if unknown_args:
            # ถ้ามีตัวแปรอื่นที่ผิดจริงๆ (ไม่ใช่ content) ก็ยังด่าเหมือนเดิม
            return {
                "success": False,
                "output": f"[ERROR] Invalid arguments: {list(unknown_args)}. Allowed: {list(valid_keys)}"
            }

        # 🕵️‍♂️ Check: ตัวแปรบังคับครบไหม?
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
# 🚀 MAIN LOOP
# ==============================================================================

def run_hephaestus_task(task: str, job_id: str = None, max_steps: int = 75):
    if settings.CURRENT_AGENT_NAME != "Hephaestus":
        settings.CURRENT_AGENT_NAME = "Hephaestus"

    # 1️⃣ SETUP LOGGING
    if not job_id:
        job_id = f"manual_{uuid.uuid4().hex[:8]}"

    # --- Path Setup ---
    current_script_path = os.path.abspath(__file__)
    project_root = os.path.dirname(os.path.dirname(os.path.dirname(current_script_path)))
    logs_dir = os.path.join(project_root, "logs", "hephaestus")

    os.makedirs(logs_dir, exist_ok=True)
    log_filename = os.path.join(logs_dir, f"job_{job_id}.log")

    # Setup Dual Logger
    original_stdout = sys.stdout
    dual_logger = DualLogger(log_filename)
    sys.stdout = dual_logger

    try:
        print(f"\n==================================================")
        print(f"🔨 Launching Hephaestus (The Builder)...")
        print(f"▶️ [Worker] Starting Job {job_id}")
        print(f"📅 Time: {datetime.now()}")
        print(f"📋 Task: {task}")
        print(f"📁 Log File: {os.path.abspath(log_filename)}")
        print(f"==================================================\n")

        agent_action_history = []
        consecutive_test_failures = 0
        persistent_code_block = None

        history = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": task}
        ]

        for step in range(max_steps):
            print(f"\n🔄 Thinking (Step {step + 1})...")

            # --- LLM Query ---
            content = None
            last_error = None
            for attempt in range(3):
                try:
                    response = query_qwen(history, model=settings.get_model_for("Hephaestus"))
                    if isinstance(response, dict):
                        candidate = response.get('message', {}).get('content', '') or response.get('content', '')
                    else:
                        candidate = str(response)
                except Exception as e:
                    last_error = str(e)
                    print(f"❌ Error querying LLM (attempt {attempt + 1}/3): {e}")
                    if attempt < 2:
                        time.sleep(5 * (attempt + 1))
                    continue

                if candidate.strip().startswith("Error:"):
                    last_error = candidate.strip()
                    print(f"⚠️ LLM transport error (attempt {attempt + 1}/3): {last_error}")
                    if attempt < 2:
                        time.sleep(5 * (attempt + 1))
                    continue

                content = candidate
                break

            if content is None:
                print(f"❌ LLM query failed after 3 attempts: {last_error}")
                return

            print(f"🤖 Hephaestus: {content[:100]}...")

            # =========================================================
            # 🟢 1. PARSE & PRIORITIZE (FIXED for Infinite Loop)
            # =========================================================

            # 1.1 Extract JSON Actions FIRST
            content_cleaned = sanitize_json_input(content)
            tool_calls = _extract_all_jsons(content_cleaned)

            # 🛑 IMMUNITY CHECK: ถ้าจบงาน ให้ข้ามการตรวจ Code Block ทั้งหมด
            # (แก้ปัญหาที่ Agent ชอบสรุปงานยาวๆ แล้วมี Code Block หลายอันจนโดนบล็อก)
            is_task_finishing = any(t.get("action") == "task_complete" for t in tool_calls)

            new_code_block = None

            if is_task_finishing:
                print("🏁 Task Completion Detected: Bypassing ambiguity checks (ignoring summary blocks).")
                # ไม่ต้องหา code block ปล่อยให้มันจบงานไปเลย
            else:
                # --- เข้าสู่โหมดปกติ (เฉพาะเมื่อยังไม่จบงาน) ---

                # 🕵️‍♂️ Sniff File Type
                is_markdown_mode = False
                if tool_calls:
                    first_args = tool_calls[0].get("args", {})
                    target_path = first_args.get("file_path", "").lower()
                    if target_path.endswith(".md"):
                        is_markdown_mode = True

                # 1.2 Extract Code Blocks
                all_code_blocks = re.findall(r"```(?:\w+)?\n(.*?)```", content, re.DOTALL)
                valid_code_blocks = [b for b in all_code_blocks if '"action":' not in b]

                if valid_code_blocks:
                    sorted_blocks = sorted(valid_code_blocks, key=len, reverse=True)
                    big_block = sorted_blocks[0]

                    # Check Ambiguity (กฎ 20%)
                    if len(sorted_blocks) > 1 and not is_markdown_mode:
                        second_block = sorted_blocks[1]
                        if len(second_block) > len(big_block) * 0.2 and len(tool_calls) <= 1:
                            print(f"🚫 BLOCKED: Ambiguous! Found 2 significant code blocks.")
                            error_msg = (
                                "🛑 SYSTEM ERROR: Multiple Files Detected!\n"
                                "I found two large code blocks but I'm not in Markdown mode.\n"
                                "👉 RULE: Send ONE file per message."
                            )
                            history.append({"role": "assistant", "content": content})
                            history.append({"role": "user", "content": error_msg})
                            continue

                    new_code_block = big_block

            # Update Memory (Update เฉพาะถ้าไม่ใช่การจบงาน หรือถ้ามี Block ใหม่)
            if new_code_block:
                persistent_code_block = new_code_block.strip()
                print(f"📦 Captured NEW code block ({len(persistent_code_block)} chars)")
                print(f"✨ NEW memory captured.")
            elif persistent_code_block and not is_task_finishing:
                print("♻️  No new code found, using existing memory.")
            elif is_task_finishing:
                print("ℹ️  Task finishing: Memory hold released.")
            else:
                print("⚠️  No code in memory yet.")

            # =========================================================
            # 🟢 2. RECOVERY & VALIDATION
            # =========================================================
            if not tool_calls and ('"action":' in content):
                print("🚨 DETECTED MALFORMED JSON. Attempting Smart Recovery...")
                action_match = re.search(r'"action"\s*:\s*"(\w+)"', content)
                path_match = re.search(r'"file_path"\s*:\s*"([^"]+)"', content)

                if action_match and path_match and persistent_code_block:
                    found_action = action_match.group(1)
                    found_path = path_match.group(1)
                    if found_action in ["write_file", "append_file"]:
                        print(f"🔧 Auto-Recovered: Executing {found_action} on {found_path}")
                        tool_calls = [{"action": found_action,
                                       "args": {"file_path": found_path, "content": persistent_code_block}}]

            if not tool_calls:
                print("❌ No valid action found.")
                history.append({"role": "assistant", "content": content})
                continue

            # =========================================================
            # 🟢 3. EXECUTION LOOP
            # =========================================================
            unique_tools = []
            seen = set()
            for t in tool_calls:
                s = json.dumps(t, sort_keys=True)
                if s not in seen:
                    seen.add(s)
                    unique_tools.append(t)

            step_outputs = []
            task_finished = False

            for tool_call in unique_tools:
                action = tool_call.get("action")
                args = tool_call.get("args", {})

                # 🛡️ GLOBAL VARIABLES
                target_file = args.get("file_path", "").replace("\\", "/")
                workspace = settings.AGENT_WORKSPACE

                # ---------------------------------------------------------
                # 🏆 TASK COMPLETE LOGIC
                # ---------------------------------------------------------
                if action == "task_complete":
                    task_mode = args.get("mode", "code").lower()
                    validation_error = None

                    # 🧹 CLEANLINESS CHECK
                    clean_preview = run_sandbox_command("git clean -nd", cwd=workspace)
                    status = run_sandbox_command("git status --porcelain", cwd=workspace)

                    # --- 🟢 FIX START: กรอง Noise ออก ---
                    dirty_items = []

                    # 1. เช็ค Untracked Files (จาก git clean)
                    if clean_preview.strip():
                        for line in clean_preview.splitlines():
                            line = line.strip()
                            # ข้ามบรรทัดว่าง หรือข้อความที่ไม่ใช่ไฟล์
                            if line and "Would remove" in line:
                                dirty_items.append(line)

                    # 2. เช็ค Modified Files (จาก git status --porcelain)
                    if status.strip():
                        for line in status.splitlines():
                            line = line.strip()
                            # ข้าม Warning หรือ Note
                            if not line: continue
                            if line.lower().startswith("warning") or line.lower().startswith("note"):
                                continue
                            # ถ้าเป็น ?? (Untracked) หรือ M (Modified) หรือ A (Added)
                            if line[:2].strip() in ["??", "M", "A", "D", "R", "C", "U"]:
                                dirty_items.append(line)
                    # --- 🔴 FIX END ---

                    if dirty_items:
                        error_msg = (
                            "❌ FATAL: WORKSPACE IS DIRTY.\n"
                            "I found untracked/uncommitted changes:\n"
                            f"{chr(10).join(dirty_items[:10])}\n"  # โชว์แค่ 10 บรรทัดแรกพอ
                            "(...and more)\n\n" if len(dirty_items) > 10 else "\n"
                                                                              f"--- [Suggested Cleanup] ---\n"
                                                                              f"1. Commit them: `git add .` -> `git commit`\n"
                                                                              f"2. Or delete them: `git clean -fd`\n"
                                                                              "👉 ACTION: Cleanup is REQUIRED before completing the task."
                        )
                        history.append({"role": "user", "content": error_msg})
                        print(f"🚫 blocked task_complete due to dirty files: {dirty_items}")
                        continue

                        # 🔍 VERIFY WORK
                    if not validation_error:
                        current_branch_raw = run_sandbox_command("git branch --show-current", cwd=workspace)
                        current_branch = current_branch_raw.strip() if current_branch_raw else "HEAD"

                        is_main = current_branch in ["main", "master", "HEAD"]
                        source_files = []
                        config_files = []
                        test_files = []
                        has_changes = False

                        if not is_main:
                            diff_output = run_sandbox_command(f"git diff --name-only main...{current_branch}",
                                                              cwd=workspace)
                            changed_files = diff_output.strip().splitlines()
                            if changed_files:
                                has_changes = True
                                for f in changed_files:
                                    f = f.strip()
                                    if not f: continue
                                    if f.startswith("src/") or f.startswith("app/") or (
                                            f.endswith(".py") and "test" not in f):
                                        source_files.append(f)
                                    elif f.startswith("tests/") or "test" in f:
                                        test_files.append(f)
                                    else:
                                        config_files.append(f)
                        else:
                            has_changes = False

                        # === CASE A: Code Mode ===
                        if task_mode == "code":
                            if not has_changes:
                                validation_error = (
                                    "❌ REJECTED: No file changes detected compared to main branch.\n"
                                    "If you made changes, did you forget to 'git push'?\n"
                                    "If this is just analysis, please use mode='analysis'."
                                )
                            elif not source_files and (config_files or test_files):
                                print("⚠️ Note: Only config/test files changed. Assuming infrastructure/testing task.")

                            elif not is_main and not validation_error:
                                pr_check = run_sandbox_command(f"gh pr list --head {current_branch}", cwd=workspace)
                                if "no open pull requests" in pr_check or not pr_check.strip():
                                    validation_error = "❌ REJECTED: Code committed but NO Pull Request (PR) found. Please create a PR first."

                            # DOCKER CHECK
                            if not validation_error:
                                has_deployed = False
                                valid_deploy_actions = ["up", "restart", "start"]
                                for record in agent_action_history:
                                    if record['action'] == 'run_command':
                                        cmd = record['args'].get('command', '').strip().lower()
                                        is_docker_compose = "docker" in cmd and "compose" in cmd
                                        if is_docker_compose:
                                            if any(act in cmd for act in valid_deploy_actions):
                                                has_deployed = True
                                                break

                                if not has_deployed:
                                    validation_error = (
                                        "❌ REJECTED: Definition of Done (DoD) failed!\n"
                                        "You haven't restarted the services to verify your changes.\n"
                                        "⚠️ IMMEDIATE ACTION REQUIRED ⚠️\n"
                                        "Do NOT run tests. Do NOT read files. You MUST deploy the services NOW.\n"
                                        "👉 Reply with EXACTLY this JSON block in your next turn:\n\n"
                                        "```json\n"
                                        "{\n"
                                        "  \"action\": \"run_command\",\n"
                                        "  \"args\": {\n"
                                        "    \"command\": \"docker-compose up -d --build\"\n"
                                        "  }\n"
                                        "}\n"
                                        "```"
                                    )
                                else:
                                    docker_check = run_sandbox_command("docker ps", cwd=workspace)
                                    if "api" not in docker_check and "payment" not in docker_check and "hephaestus" not in docker_check:
                                        validation_error = (
                                            "❌ REJECTED: Deployment Failed!\n"
                                            "You ran the command, but 'docker ps' shows NO running containers.\n"
                                            "Did the container crash? Check logs."
                                        )

                        # === CASE B: Analysis Mode ===
                        elif task_mode == "analysis":
                            if has_changes:
                                print(
                                    f"⚠️ WARNING: Task completed in 'analysis' mode, but file changes were detected on {current_branch}.")

                    if validation_error:
                        print(f"🚫 {validation_error}")
                        history.append({"role": "user", "content": validation_error})
                        continue
                    else:
                        task_finished = True
                        step_outputs.append(f"Task Completed: {args.get('summary', 'Done')}")
                        break

                if action not in TOOLS:
                    step_outputs.append(f"❌ Error: Tool '{action}' not found.")
                    continue

                # =========================================================
                # 💉 5. STRICT MIDDLEWARE INJECTION (LAST_CODE_BLOCK ONLY)
                # =========================================================
                if action in ["write_file", "append_file", "edit_file"]:
                    target_key = "replacement_text" if action == "edit_file" else "content"
                    current_payload = str(args.get(target_key, ""))

                    # กรณีที่ 1: AI เชื่อฟัง ใช้ LAST_CODE_BLOCK
                    if current_payload == "LAST_CODE_BLOCK" or current_payload == "":
                        if not persistent_code_block:
                            msg = "🛑 ERROR: You used 'LAST_CODE_BLOCK' but didn't write a Markdown block before this. Please write the Markdown block first."
                            step_outputs.append(msg)
                            history.append({"role": "assistant", "content": content})
                            history.append({"role": "user", "content": msg})
                            print("🚫 Blocked: No Markdown block found in memory.")
                            break

                        args[target_key] = persistent_code_block
                        print(f"📝 Auto-attached Markdown content to {target_file} from memory.")

                    # กรณีที่ 2: AI ดื้อ ยัดโค้ดยาวๆ ลง JSON (แต่ JSON ดัน Parse ผ่าน!)
                    elif len(current_payload) > 30:
                        print(
                            "⚠️ [Warning] AI ignored LAST_CODE_BLOCK rule, but JSON parsed successfully. Accepting raw content...")
                        # ให้อภัยมัน! ไม่ต้องด่า ไม่ต้องบล็อก ปล่อยให้มันเอา current_payload ไปเขียนไฟล์ได้เลย
                        pass


                # =========================================================
                # 🧹 6. MARKDOWN STRIPPER
                # =========================================================
                for key in ["content", "replacement_text"]:
                    if key in args and isinstance(args[key], str) and "```" in args[key]:
                        args[key] = re.sub(r"^```[a-zA-Z0-9]*\n", "", args[key])
                        args[key] = re.sub(r"\n```$", "", args[key]).strip()

                # =========================================================
                # 🛡️ 7. GUARDRAILS (Strict)
                # =========================================================
                if action in ["write_file", "append_file", "edit_file", "git_commit"]:
                    has_setup = any(r['action'] == 'git_setup_workspace' for r in agent_action_history)
                    if not has_setup:
                        msg = "❌ SEQUENCE ERROR: You MUST call `git_setup_workspace` before modifying files."
                        step_outputs.append(msg)
                        print("🚫 Blocked: Attempted to write file without git_setup_workspace.")
                        break

                # 🛑 2. TDD WALL GUARDRAIL (ห้ามสร้าง Docker ถ้าเทสยังพัง)
                if action in ["write_file", "append_file", "edit_file", "run_command"]:
                    target = args.get("file_path", "").lower()
                    cmd = args.get("command", "").lower()

                    if "docker" in target or "docker" in cmd:
                        last_pytest_status = "unknown"
                        for record in reversed(history):
                            if record["role"] == "user" and "Tool Output:" in record["content"]:
                                content_lower = record["content"].lower()
                                if "pytest" in content_lower:
                                    if "failed" in content_lower or "error" in content_lower:
                                        last_pytest_status = "failed"
                                    else:
                                        last_pytest_status = "passed"
                                    break

                        if last_pytest_status == "failed" or consecutive_test_failures > 0:
                            msg = (
                                "❌ THE TDD WALL (PHASE 3 LOCKED): You are STRICTLY FORBIDDEN from writing Docker files or running 'docker-compose'.\n"
                                "👉 I detected that your last local `pytest` run FAILED.\n"
                                "👉 You MUST fix the local Python errors FIRST.\n"
                                "👉 DO NOT try to bypass broken code by deploying to Docker."
                            )
                            step_outputs.append(msg)
                            print(f"🚫 Blocked: Attempted Docker action while local tests are still broken.")
                            break

                # 🛑 3. SPEC GUARDRAILS (The Fix!)
                # อนุญาตให้อ่านไฟล์ (read_file) ได้อิสระ แต่ห้าม 'แก้ไฟล์โค้ด' ถ้ายังไม่ได้เขียน Specs
                if action in ["write_file", "append_file", "edit_file"]:
                    clean_target = target_file.replace("\\", "/")
                    if clean_target.startswith("src/") or clean_target.startswith("tests/"):
                        spec_path = os.path.join(settings.AGENT_WORKSPACE, "tmp/specs.md")
                        if not os.path.exists(spec_path):
                            msg = "❌ POLICY VIOLATION: You MUST write 'tmp/specs.md' to define the specification BEFORE modifying source code."
                            step_outputs.append(msg)
                            print(f"🚫 Blocked: {msg}")
                            break

                # =========================================================
                # 🚀 8. EXECUTE
                # =========================================================

                # --- Auto-fix Docker commands ---
                elif action == "run_command":
                    cmd = args.get("command", "")

                    # 0.🛑 บล็อกการรัน Uvicorn/FastAPI แบบ Blocking
                    if "uvicorn" in cmd or "fastapi dev" in cmd:
                        msg = (
                            "❌ ERROR: DO NOT run 'uvicorn' or blocking server commands. "
                            "It will hang the execution! "
                            "You MUST use 'pytest' for local testing, or deploy via 'docker-compose up -d --build'."
                        )
                        step_outputs.append(msg)
                        history.append({"role": "assistant", "content": content})
                        history.append({"role": "user", "content": msg})
                        print("🚫 Blocked: Attempted to run a blocking server command.")
                        break  # เตะกลับไปให้คิดใหม่

                    # 1. Fix: Ensure detached & build
                    if "docker-compose up" in cmd:
                        if "--build" not in cmd: cmd = cmd.replace("up", "up --build")
                        if "-d" not in cmd: cmd = cmd.replace("up", "up -d")
                        args["command"] = cmd
                        print(f"🔧 Auto-fixing command to: {cmd}")

                    # 2. Fix: Disable BuildKit (Network fix)
                    if "docker" in cmd and "DOCKER_BUILDKIT" not in cmd:
                        args["command"] = f"set DOCKER_BUILDKIT=0&& {args['command']}"
                        print(f"🔧 Network Fix Applied")

                # --- 💉 MIDDLEWARE INJECTION (System Overrides) ---
                elif action == "git_setup_workspace":
                    # 1. Inject Job ID
                    args["job_id"] = job_id

                    # 2. ✅ Inject Agent Name (Dynamic form Settings)
                    current_agent = getattr(settings, "CURRENT_AGENT_NAME", "Unknown").lower()
                    args["agent_name"] = current_agent

                    print(f"💉 System Injected: agent_name='{current_agent}', job_id='{job_id}'")

                # --- Record & Execute ---
                agent_action_history.append({"action": action, "args": args})
                print(f"🔧 Executing: {action}")

                res_data = execute_tool_dynamic(action, args)
                result_for_ai = res_data["output"]

                # Memory Flush
                if action in ["write_file", "append_file", "edit_file"] and res_data["success"]:
                    persistent_code_block = None
                    print("DEBUG: Memory flushed.", file=sys.stderr)

                # =========================================================
                # 🔁 LOOP & ERROR DETECTOR (Pytest) - RESTORED!
                # =========================================================
                if action == "run_command" and "pytest" in args.get("command", ""):
                    if "FAILURES" in str(result_for_ai) or "ERRORS" in str(result_for_ai):
                        consecutive_test_failures += 1
                        print(f"⚠️ Pytest Failed! Count: {consecutive_test_failures}")
                    else:
                        consecutive_test_failures = 0

                    if consecutive_test_failures >= 2:
                        last_edited_file = "the source code"
                        for record in reversed(agent_action_history):
                            if record['action'] in ["write_file", "edit_file", "append_file"]:
                                last_edited_file = record['args'].get('file_path', "the source code")
                                break

                        # เพิ่ม: ถ้า Error เกิดจาก Syntax/Indentation หรือ Pydantic Deprecated ให้ AI โฟกัสแก้ไฟล์เดิม
                        if "IndentationError" in result_for_ai or "SyntaxError" in result_for_ai or "NameError" in result_for_ai:
                            warning_msg = (
                                "\n\n🛑 SYSTEM INTERVENTION:\n"
                                f"You have failed the tests {consecutive_test_failures} times.\n"
                                f"👉 Look at the error above! It is a Python Syntax/Indentation error in `{last_edited_file}`.\n"
                                f"👉 ACTION: You MUST fix the indentation/syntax in `{last_edited_file}` before doing anything else."
                            )
                        else:
                            warning_msg = (
                                "\n\n🛑 SYSTEM INTERVENTION (RULE #7 TRIGGERED):\n"
                                f"You have failed the tests {consecutive_test_failures} times in a row!\n"
                                f"👉 STOP editing `{last_edited_file}`.\n"
                                "👉 The error is likely in the TEST file expectation, not the code.\n"
                                "👉 ACTION: Check the TEST file logic and fix the assertion if it's unrealistic."
                            )
                        print(warning_msg)
                        result_for_ai += warning_msg

                # --- ✅ RESTORED: Batching Detector Logic ---
                if len(unique_tools) > 1:
                    print(f"⚠️ Warning: Agent tried to batch {len(unique_tools)} tools. Executing only the first one.")
                    result_for_ai += (
                        f"\n\n🚨 SYSTEM ALERT: You violated the 'No Batching' rule! "
                        f"You sent {len(unique_tools)} actions at once. "
                        f"I executed ONLY the first one ('{action}'). "
                        f"The other {len(unique_tools) - 1} actions were IGNORED. "
                        f"Wait for this result before sending the next command."
                    )

                # Send Result
                if action == "run_command":
                    log_display = result_for_ai
                    if len(log_display) > 2000:
                        log_display = log_display[:800] + "\n... [TRUNCATED] ...\n" + log_display[-1200:]
                    print(f"📄 Result:\n{log_display}")
                else:
                    print(f"📄 Result: {str(result_for_ai)[:300]}...")

                step_outputs.append(f"Tool Output: {result_for_ai}")

                # ✅ Break loop to enforce anti-batching
                break

                # --- Check Finish ---
            if task_finished:
                print("\n✅ MISSION ACCOMPLISHED.")
                return

            # Append to history
            history.append({"role": "assistant", "content": content})
            history.append({"role": "user", "content": "\n".join(step_outputs)})

        print("❌ FAILED: Max steps reached.")

    finally:
        if 'original_stdout' in locals():
            sys.stdout = original_stdout
        if 'dual_logger' in locals():
            dual_logger.close()
        # 🧹 [เพิ่มส่วนนี้] ให้ระบบ Auto-prune ขยะ Docker อัตโนมัติเมื่อจบงาน
        print("\n🧹 [System] Auto-cleaning dangling Docker images...")
        try:
            subprocess.run(["docker", "image", "prune", "-f"], check=False, stdout=subprocess.DEVNULL)
            print("✨ [System] Docker cleanup complete!")
        except Exception as e:
            print(f"⚠️ [System] Docker cleanup failed: {e}")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        run_hephaestus_task(sys.argv[1])
    else:
        run_hephaestus_task("Fix bug on SCRUM-29")