import sys
import json
import logging
import re
import os
import subprocess
import ast
import inspect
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
from core.tool_result import is_success_output
from core.llm_client import query_qwen_with_retry, LLMQueryError
from core.utils import DualLogger, agent_log_path
from core.parser import (extract_all_jsons as _extract_all_jsons, sanitize_json_input,
                         is_degenerate_repetition as _is_degenerate_repetition,
                         repeats_previous as _repeats_previous)

# ✅ Core Tools
from core.tools.jira_ops import get_jira_issue
from core.tools.file_ops import (read_file, write_file, append_file, list_files, edit_file,
                                revert_file, replace_function, move_functions)
from core.tools.git_ops import git_setup_workspace, git_commit, git_push, create_pr, git_pull, git_refresh_auth
from core.tools.git_ops import run_git_cmd
from core.tools.repo_gates import run_repo_gates, format_gate_report

# Logging Setup
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - [Hephaestus] %(message)s')
logger = logging.getLogger("Hephaestus")


# ==============================================================================
# 🧠 SYSTEM PROMPT (FULL ORIGINAL + STRICT SCHEMA PROTOCOL)
# ==============================================================================
MD_QUOTE = "```"


def _load_skills() -> dict:
    """Business rules (coding standards, Docker conventions, troubleshooting recipes)
    อยู่ที่ agents/hephaestus/skills/*.md — แก้กฎได้โดยไม่แตะโค้ด ตามมาตรฐาน Athena V3
    แต่ละไฟล์ถูกแทรกกลับตำแหน่งเดิมใน SYSTEM_PROMPT (key = ชื่อไฟล์) เพื่อคงลำดับ prompt เดิม
    Protocol sections (Reference Pattern, atomicity, workflow, output format) ยังอยู่ในโค้ด
    เพราะผูกกับ parser และ tool registry"""
    skills_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skills")
    skills = {}
    if os.path.isdir(skills_dir):
        for fname in os.listdir(skills_dir):
            if fname.endswith(".md"):
                with open(os.path.join(skills_dir, fname), encoding="utf-8") as f:
                    # normalize CRLF — git autocrlf บน Windows อาจแปลงไฟล์ตอน checkout
                    skills[fname] = f.read().replace("\r\n", "\n").strip()
    if not skills:
        raise RuntimeError(f"No skill files found in {skills_dir} — Hephaestus cannot build its system prompt.")
    return skills


_SKILLS = _load_skills()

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

{_SKILLS["10-coding-rules.md"]}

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

{_SKILLS["20-core-philosophy.md"]}

*** 🤖 AGENT BEHAVIOR (NO CHAT MODE) ***
1. **YOU ARE HANDS-ON**: Never say "Please run this command". YOU run it using `run_command`.
2. **NO CONVERSATION**: Do not offer advice, tutorials, or steps for the user. Just DO the work.
3. **SILENT EXECUTION**: If you need to check something, use a Tool. Do not ask the user for permission.

*** 📉 JSON SAFETY PROTOCOL (CRITICAL) ***
- **KEEP IT SHORT**: Rely on the Markdown block. DO NOT pass massive strings in JSON.
- **NO NESTED JSON BLOCKS**: When writing Markdown that contains JSON examples, DO NOT use triple backticks + json syntax inside the `write_file` content string. It breaks the parser.
  - ❌ BAD: "... {MD_QUOTE}json {{\\"key\\": \\"val\\"}} {MD_QUOTE} ..."
  - ✅ GOOD: "... Input: {{ key: val }} ..." (Use simplified text representation instead)
- **RETRY STRATEGY**: If a file write fails, try a simpler version without complex formatting.

{_SKILLS["30-architecture-testing.md"]}

*** 🔄 WORKFLOW (STRICT ORDER) ***
1. **PHASE 1: INIT & SPEC (MUST DO THIS FIRST)**:
   - You MUST call `git_setup_workspace(issue_key)`. DO NOT skip this step.
   - You MUST call `get_jira_issue(issue_key)` to read the exact requirements.
   - Retrieve the published Design Contract (`ask_apollo`) — it IS the spec (endpoints, error
     strings verbatim, worked examples as your oracle). Do NOT write a separate spec file.
2. **PHASE 2: EXPLORE**: `read_file` legacy `src/` and `tests/` — ALWAYS read `src/models.py`
   before touching any entity: every scaffold table (owners, lots, spots, drivers, reservations,
   sessions, penalties, payments) ALREADY has a model class. REUSE it — never define a new model
   for an existing table.
3. **PHASE 3: TDD CYCLE**: 
   - Write failing test in `tests/`. Run `pytest` (Expect Fail).
   - Write/Update code in `src/`. Run `pytest` (Expect Pass).
   - 🛑 **CRITICAL GATE**: If `pytest` fails, YOU MUST STAY IN THIS PHASE. YOU ARE STRICTLY FORBIDDEN from moving to PHASE 4.
4. **PHASE 4: (RETIRED — DO NOT CONTAINERIZE)**:
   - 🚫 **You do NOT build images, and you do NOT start containers.** Deploying is HERMES's job:
     it brings up the QA stack from `docker-compose.qa.yml` and smoke-tests it. Your `pytest` runs
     LOCALLY against SQLite, so a running container proves nothing you have not already proven.
   - `Dockerfile` and `docker-compose.yml` already exist in the repo. Touch them ONLY when the
     card explicitly asks (a new service, a new dependency) — then edit and STOP; do not run them.
   - This phase used to say "create a Dockerfile, run docker-compose up -d --build". It cost real
     steps every round (PLRS-46 spent 4 on it and then ran out before it could commit its finished
     work) and left a duplicate app+db+mockserver stack running beside Hermes's QA one forever.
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
   - 🧩 **EXACTLY ONE CODE BLOCK PER MESSAGE (HARD RULE)**:
     - Your message may contain **only ONE** ```code``` block — the COMPLETE, FINAL content of the ONE file you are writing. That block is what `LAST_CODE_BLOCK` captures.
     - 🚫 NEVER add a SECOND code block: no "# Corrected line" snippet, no "before/after", no diff, no partial patch shown next to the full file, no second file. TWO significant blocks → the message is REJECTED (`🚫 Ambiguous! Found 2 significant code blocks`) and the whole step is WASTED.
     - ✅ Spotted a bug in your own code? FIX IT INSIDE the single full-file block and resend the ENTIRE file — do NOT append a small "fixed" snippet as a second block. One file, one block, every time.
   - ✅ **append_file is the PREFERRED way to ADD a new endpoint/function/class to an existing .py** (send ONLY the new code — the write tool validates syntax and blocks deletions, so appending is always safe). Use `edit_file` for small in-place changes; full `write_file` rewrites are a last resort. NEVER append a second copy of imports or a `router = APIRouter(...)` line — appended code continues the SAME module.
   - ✂️ **SPLITTING AN OVERSIZED MODULE / RELOCATING LEGACY INLINE MODELS → `move_functions`**: name the functions or classes, not their line numbers — `{{ "action": "move_functions", "args": {{ "file_path": "src/web/pages.py", "target_file": "src/web/lots.py", "function_names": "lots_page, lot_availability_fragment" }} }}`. Nothing is retyped, so nothing can be lost in transcription, and it is the ONLY write that may remove code: an ordinary write dropping those functions is refused by the additive rule. Do NOT hunt for line numbers with `run_command` — a whole round has been spent dumping the AST one line at a time to plan a move that needs no line numbers at all. Move a group, add the imports the new file needs, run the tests, repeat.
   - 🔁 **CHANGING AN EXISTING FUNCTION → `replace_function`, never `edit_file`**: `edit_file` anchors on ONE short line, so it cannot express "this function now reads like this". Anchoring on a docstring or a decorator and pasting a whole function over it leaves the ORIGINAL body dangling underneath — the function then runs its query twice and the next attempt trips the duplicate-definition guard. Send the COMPLETE new function (decorators included) in the ```python block, then `{{ "action": "replace_function", "args": {{ "file_path": "<path>", "function_name": "<name>" }} }}`. Boundaries are found from the syntax tree, so you never describe where the function ends.
   - 🎯 **PRECISION edit_file**: reserve it for genuinely ONE-LINE changes. If that line exists several times, pass `"occurrence": <n>` (1-based; the error lists the line numbers) — do NOT lengthen the anchor into multiple lines, which puts newlines in the JSON and truncates the action.
   - 📦 **DEPENDENCY MANAGEMENT (requirements.txt)**:
     - 🚫 NEVER use `write_file` to rewrite `requirements.txt`.
     - ✅ ALWAYS use `run_command` to append missing packages. (e.g., `run_command("echo psycopg2-binary >> requirements.txt")`)
     - ⚠️ WINDOWS CMD WARNING: Do NOT put quotes around the package name!

**B. EDITING RULES (Smart Editing)**
- **Safety**: `read_file` before `edit_file`. Target text MUST exist exactly.
- **Escalation**: If `edit_file` fails twice, STOP. Use `write_file` to rewrite the whole file.
- **Syntax errors → rewrite, don't patch**: If pytest reports a `SyntaxError` / `IndentationError` /
  "error during collection", the file no longer parses — almost always a bad `edit_file` patch (a
  stray or unmatched bracket/paren). Do NOT try to fix it with more `edit_file` patches (that usually
  makes it worse). `read_file` the whole file, then `write_file` the ENTIRE corrected file in one shot.

{_SKILLS["40-troubleshooting.md"]}

{_SKILLS["50-technical-constraints.md"]}

{_SKILLS["60-docker-rules.md"]}

{_SKILLS["70-database-testing-fix.md"]}

*** 🧾 TOOL SIGNATURES (STRICT — USE THESE EXACT ARGUMENT NAMES) ***
Guessing argument names gets your action REJECTED and wastes steps. Use these EXACTLY:
1. `git_setup_workspace(issue_key)`
2. `read_file(file_path)` | `list_files(directory)`
3. `write_file(file_path, content="LAST_CODE_BLOCK")` — code in a Markdown block ABOVE
4. `edit_file(file_path, target_text)` — new code in a Markdown block ABOVE
5. `append_file(file_path)` — content in a Markdown block ABOVE
6. `run_command(command)`
7. `git_commit(message)`
8. `git_push(branch_name)`
9. `git_pull(branch_name)`
10. `create_pr(title, body, base_branch, head_branch)` — args are ONLY `title`, `body`, `base_branch`, `head_branch`. There is NO `description`, NO `source_branch`, NO `target_branch`. Example: {{ "action": "create_pr", "args": {{ "title": "SCRUM-XX: ...", "body": "..." }} }}
11. `task_complete(summary)` — the arg is `summary` (NOT `message`). To END the task you MUST emit {{ "action": "task_complete", "args": {{ "summary": "..." }} }}. Emitting JSON WITHOUT an "action" field does NOT end the task and will loop until max steps.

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
⚠️ EXACTLY ONE code block before the JSON — the complete file. A second block (even a tiny "corrected line") gets the message REJECTED as ambiguous.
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
from core.tools.apollo_client import ask_apollo

# --- การเลือก code block จากคำตอบของโมเดล (reference pattern) ---
# แยกออกมาเป็นฟังก์ชันเพื่อให้ **มีที่เดียว** การทดลอง experiments/protocol_ab/ ต้องให้คะแนน
# ด้วยกฎเดียวกับ loop จริง ไม่ใช่กฎที่ใกล้เคียง · รอบแรกการทดลองใช้ "fence ตัวสุดท้าย" แล้ว
# รายงานว่า text-mode ส่งโค้ด 4,817 ตัวอักษรหายไปเหลือ 122 ซึ่งไม่เคยเกิดใน production เลย
# เพราะกฎจริงกรองบล็อกที่มี '"action":' ออกก่อน แล้วเอาบล็อก **ใหญ่สุด** ไม่ใช่ตัวสุดท้าย
# ⇒ ตัววัดที่ไม่ตรงกับของจริง รายงานความพังที่ไม่มีอยู่ ดู [[feedback-detector-must-outsee-parser]]
_FENCE_RE = re.compile("```(?:" + chr(92) + "w+)?" + chr(92) + "n(.*?)```", re.DOTALL)


def extract_code_block(content: str, tool_calls: list, is_markdown_mode: bool = False) -> tuple:
    """คืน (code block ที่เลือก, ambiguous)

    กฎ (พฤติกรรมเดิมเป๊ะ ย้ายที่อยู่เท่านั้น):
      1. เก็บทุก fence แล้ว **ตัดบล็อกที่มี '"action":' ออก** — action JSON ที่โมเดลห่อ fence
         ไว้ไม่ใช่เนื้อไฟล์ · วัดจาก log จริง 874 เทิร์นที่ส่งโค้ด มี 76 เทิร์น (9%) ที่ fence
         ตัวสุดท้ายเป็น action JSON ตัวกรองนี้คือเหตุที่ production ไม่เคยเขียน action ลงไฟล์
      2. เอาบล็อก **ใหญ่สุด** ไม่ใช่ตัวสุดท้าย
      3. ถ้าบล็อกที่ใหญ่รองลงมา > 20% ของตัวใหญ่สุด และมี tool call <= 1 => ambiguous
         (ยกเว้นโหมด .md ที่บล็อกหลายก้อนเป็นเรื่องปกติ) ผู้เรียกต้องส่งกลับให้โมเดลแก้
         ไม่ใช่เดาเอาก้อนใดก้อนหนึ่ง
    """
    blocks = _FENCE_RE.findall(content or "")
    valid = [b for b in blocks if '"action":' not in b]
    if not valid:
        return None, False
    sorted_blocks = sorted(valid, key=len, reverse=True)
    big = sorted_blocks[0]
    if len(sorted_blocks) > 1 and not is_markdown_mode:
        if len(sorted_blocks[1]) > len(big) * 0.2 and len(tool_calls or []) <= 1:
            return None, True
    return big, False


TOOLS = {
    "get_jira_issue": get_jira_issue, "ask_apollo": ask_apollo, "list_files": list_files, "read_file": read_file,
    "edit_file": edit_file, "replace_function": replace_function,
    "move_functions": move_functions,
    "git_setup_workspace": git_setup_workspace, "git_commit": git_commit,
    "git_push": git_push, "git_pull": git_pull, "git_refresh_auth": git_refresh_auth,
    "create_pr": create_pr, "write_file": write_file,
    "append_file": append_file, "revert_file": revert_file,
    "run_command": run_sandbox_command, "install_package": install_package
}

TOOL_SCHEMAS = {
    # --- JIRA & Setup ---
    "get_jira_issue": {
        "required": ["issue_key"],
        "file_path": False,
        "description": "Fetches details of a JIRA issue."
    },
    "ask_apollo": {
        "required": ["question"],
        "file_path": False,
        "description": "Ask Apollo's knowledge base for a ticket's requirement AND its design contract "
                       "(name the ticket key, e.g. 'design contract for SCRUM-29')."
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
        "description": "Replaces text. Put the NEW code in a Markdown block BEFORE this JSON. NO "
                       "'replacement_text' argument needed. `target_text` must be ONE SHORT LINE "
                       "— if that line appears several times, add \"occurrence\": <n> (1-based; "
                       "the error lists the line numbers) instead of lengthening the anchor. A "
                       "multi-line anchor puts newlines in the JSON and truncates the action. "
                       "This is how a file too large to rewrite is still edited."
    },
    "replace_function": {
        "required": ["function_name"],
        "file_path": True,
        "description": "Replaces a WHOLE top-level function (decorators included) with the code "
                       "in the Markdown block BEFORE this JSON. NO 'replacement_text' argument. "
                       "Use this whenever the change is bigger than one line — edit_file anchors "
                       "on a single line and cannot express 'this function now reads like this'."
    },
    "move_functions": {
        "required": ["target_file", "function_names"],
        "file_path": True,
        "description": "Moves whole top-level functions (decorators included) from file_path to "
                       "target_file. `function_names` is a comma-separated list. NO code block "
                       "needed — nothing is retyped, so nothing can be lost in transcription. "
                       "This is the ONLY way to split an oversized module: an ordinary write that "
                       "removed those functions would be refused by the additive rule."
    },
    "revert_file": {
        "required": [],
        "file_path": True,
        "description": "UNDO: restore the file to its last COMMITTED (git HEAD) version. Use when "
                       "your own edits broke previously-green tests in bulk — revert, then re-apply "
                       "ONLY the new code. An untracked (new) file is deleted instead."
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

        # ✅ FIX 4: เติมพารามิเตอร์จริงของฟังก์ชัน — schema ห้ามโกหกว่ารับอะไรได้
        # PLRS-82 รอบ 1: edit_file รับ occurrence= ได้จริง และ error message ก็บอกให้ใช้
        # แต่ schema ไม่ได้ประกาศ → validator ตอบว่า "Invalid arguments: ['occurrence']"
        # agent ทำถูกแล้วโดนปฏิเสธ เลยวนซ้ำจนหมด output budget
        try:
            valid_keys.update(inspect.signature(TOOLS[tool_name]).parameters)
        except (KeyError, TypeError, ValueError):
            pass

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
        is_success = is_success_output(raw_result)
        clean_output = raw_result.replace("✅", "[SUCCESS]").replace("❌", "[ERROR]")
        return {"success": is_success, "output": clean_output}
    except Exception as e:
        return {"success": False, "output": f"Error executing {tool_name}: {str(e)}"}


# ==============================================================================
# 🚀 MAIN LOOP
# ==============================================================================

def conftest_facts(workspace: str) -> str:
    """สิ่งที่ tests/conftest.py ของ repo นี้ 'มีจริง' — ฉีดเข้า prompt ตอนรัน (SCRUM-64)

    ทำไมต้องอ่านของจริงแทนที่จะเขียนไว้ใน skill: skill บอกว่า conftest มี fixture `client`/`db`
    ซึ่งจริงกับ repo PLRS แต่ payment มีแต่บรรทัดตั้ง DATABASE_URL — SCRUM-37 รอบ 7 เขียนเทสตาม
    คำสั่ง แล้วเทสตกเพราะ fixture ไม่มีอยู่จริง 8 ครั้งจนหมดรอบ โดยที่ agent ก็รู้ตัว (มันเขียนว่า
    "This is contradictory") แต่ไม่มีอำนาจแก้ prompt. ข้อเท็จจริงของ repo ต้องมาจาก repo เสมอ.
    """
    from core.repo_facts import conftest_fixtures, existing_test_client_pattern
    path = os.path.join(workspace, "tests", "conftest.py")
    fixtures = conftest_fixtures(workspace)
    if fixtures is None:
        return ""      # อ่าน conftest ไม่ได้ = ไม่รู้ ⇒ เงียบ ดีกว่าใส่ข้อเท็จจริงที่อาจผิด
    lines = ["FACTS about THIS repo's tests (read from disk, they override any example in the "
             "skills):"]
    if fixtures:
        lines.append(f"- tests/conftest.py PROVIDES these fixtures: {sorted(fixtures)}. "
                     f"Take them as test-function PARAMETERS; never import or redefine them. "
                     f"Building your own TestClient in a test file is REJECTED here.")
        lines.append("- conftest.py itself is read-only: do NOT edit it to add fixtures.")
    else:
        example = existing_test_client_pattern(workspace)
        where = "exists but provides NO fixtures" if os.path.isfile(path) else "does NOT exist"
        lines.append(f"- tests/conftest.py {where}. There is no `client` or `db` fixture to take "
                     f"as a parameter — a test that asks for one ERRORS before it runs. Build the "
                     f"client in your test file the same way this repo's merged tests already do"
                     + (f": `{example}`." if example else " (module-level TestClient(app)).")
                     + " Create any DB session your test needs inside the test file too.")
        if os.path.isfile(path):
            lines.append("- conftest.py itself is read-only: do NOT edit it to add fixtures.")
    return "\n".join(lines)


_SOURCE_EXTS = (".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".gd",
                ".c", ".cc", ".cpp", ".h", ".hpp", ".ino", ".sql")


def _preexisting_failing_tests(pytest_output: str, workspace: str) -> list:
    """Failing tests (from pytest's `FAILED path::[Class::]name` lines) whose test function
    already exists on origin/main — i.e. tests this round did not write. Function-level, not
    file-level: appending a new test to an existing file is normal and that new test may well be
    the buggy one. Best-effort: any git trouble answers [] and the old escalation applies."""
    pinned = []
    for path, name in re.findall(r"FAILED\s+([\w./\\-]+\.py)::(?:\w+::)*(\w+)", str(pytest_output or "")):
        path = path.replace("\\", "/")
        for base in ("origin/main", "origin/master"):
            try:
                src = run_git_cmd(f'git show "{base}:{path}"', cwd=workspace, timeout=15, check=False)
            except Exception:
                src = ""
            if src and re.search(rf"^\s*(?:async\s+)?def\s+{re.escape(name)}\s*\(", src, re.M):
                pinned.append(f"{path}::{name}")
                break
    return list(dict.fromkeys(pinned))


def _drop_duplicate_rejections(history: list) -> int:
    """ตัด guard rejection ที่ข้อความ 'เหมือนเดิม' ออกจาก history เหลือไว้ตัวล่าสุดตัวเดียว (SCRUM-64)

    ทำไม: การถูกปัดซ้ำข้อความเดิมสิบครั้งไม่ได้บอกอะไรมากกว่าครั้งเดียว แต่มันครองสัดส่วน context
    จนคำสั่งงานจริงจมหาย และเป็นเชื้อไฟของ loop (โมเดลอ่านกำแพงเดิมซ้ำ ๆ ก็สรุปเดิมซ้ำ ๆ).
    เก็บตัวล่าสุดไว้เสมอ — นั่นคือกำแพงที่ยังต้องข้าม; ที่ลบคือสำเนาเก่าของกำแพงเดียวกัน.
    คืนจำนวนที่ลบ."""
    seen, keep_from_end = set(), []
    for msg in reversed(history):
        text = msg.get("content") or ""
        if msg.get("role") == "user" and "❌ REJECTED" in text:
            fingerprint = " ".join(text.split())[:400]
            if fingerprint in seen:
                continue          # สำเนาเก่าของ rejection ที่เก็บตัวล่าสุดไว้แล้ว
            seen.add(fingerprint)
        keep_from_end.append(msg)
    removed = len(history) - len(keep_from_end)
    if removed:
        history[:] = list(reversed(keep_from_end))
    return removed


# =============================================================================
# 🧭 THE LOOP AS A GRAPH (LangGraph pilot, 1 Nov 2026)
# =============================================================================
# One node = one turn of the loop below, checkpointed after every turn (SqliteSaver), so a round
# that stops for a reason that is NOT the round's own fault — LLM outage, RUN_TOKEN_CAP, a crash,
# a kill — resumes from the turn it stopped at with the same history and counters, instead of
# starting a fresh job that re-reads every file. A round that ends because it is DETERMINED
# (nothing written by 2/3, stalled, same read ×4, intervention cap, progress stop) is `done`
# and is deliberately not resumable: the same context leads to the same dead end.
#
# The loop body itself is unchanged — it was lifted verbatim into _turn(). Its exits became
# exceptions (_Done / _Halt / _Next) so the body did not have to be rewritten around a state
# object; the state is packed back from the function's locals in one place (finally:).
# The artifact side of resume (the git branch) is git_setup_workspace's job — see core/tools/
# git_ops.py; this is the conversation side.
_STATE_KEYS = ('history', 'agent_action_history', 'consecutive_test_failures', 'persistent_code_block', 'intervention_count', 'consecutive_write_rejects', 'max_interventions', 'no_action_turns', 'max_no_action', 'last_assistant_content', 'wrote_anything', 'budget_warned', 'read_only_streak', '_edit_budget_chars', 'seen_reads', 'same_read_repeats', 'cache_serves_since_write', 'step', 'max_steps', 'job_id')


class _Done(BaseException):
    """The round finished or is determined; `value` is what run_hephaestus_task returns."""
    def __init__(self, value):
        self.value = value


class _Halt(BaseException):
    """The round stopped for an external reason — resumable."""


class _Next(BaseException):
    """Outer-loop `continue`: nothing to execute this turn, go to the next."""


def _checkpoint_path() -> str:
    d = os.getenv("CHECKPOINT_DIR") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "logs", "checkpoints")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "hephaestus.sqlite")


def _make_checkpointer():
    """SqliteSaver on logs/checkpoints/hephaestus.sqlite — LOOP_CHECKPOINT=0 turns it off.
    Fail-open: if the saver cannot be created the round still runs, just without resume."""
    if str(os.getenv("LOOP_CHECKPOINT", "1")).strip().lower() in ("0", "false", "no", ""):
        return None
    try:
        import sqlite3
        from langgraph.checkpoint.sqlite import SqliteSaver
        saver = SqliteSaver(sqlite3.connect(_checkpoint_path(), check_same_thread=False))
        saver.setup()
        return saver
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ checkpointer unavailable ({e}) — running without resume support")
        return None


def _build_graph(checkpointer=None):
    from typing import TypedDict
    from langgraph.graph import StateGraph, START, END

    class HState(TypedDict, total=False):
        history: list; agent_action_history: list; consecutive_test_failures: int
        persistent_code_block: object; intervention_count: int; consecutive_write_rejects: int
        max_interventions: int; no_action_turns: int; max_no_action: int
        last_assistant_content: str; wrote_anything: bool; budget_warned: bool
        read_only_streak: int; _edit_budget_chars: int; seen_reads: dict
        same_read_repeats: dict; cache_serves_since_write: int; step: int; max_steps: int
        job_id: str; progress: dict; done: bool; result: object; halted: object

    def route(st):
        if st.get("done") or st.get("halted") or st["step"] >= st["max_steps"]:
            return END
        return "turn"

    g = StateGraph(HState)
    g.add_node("turn", _turn)
    g.add_edge(START, "turn")
    g.add_conditional_edges("turn", route, {END: END, "turn": "turn"})
    return g.compile(checkpointer=checkpointer)


def _graph_config(job_id: str, max_steps: int) -> dict:
    return {"configurable": {"thread_id": job_id}, "recursion_limit": max_steps + 50}


def checkpoint_state(job_id: str) -> dict:
    """The saved state of a job (empty dict if none) — for tooling and evals."""
    cp = _make_checkpointer()
    if cp is None:
        return {}
    graph = _build_graph(cp)
    snap = graph.get_state(_graph_config(job_id, 0))
    return dict(snap.values or {})


def _initial_state(task: str, job_id: str, max_steps: int) -> dict:

    agent_action_history = []
    consecutive_test_failures = 0
    persistent_code_block = None
    # นโยบาย 1-รอบ (user 2026-07-29): จม SYSTEM INTERVENTION ครบ N ครั้ง = รอบ determined —
    # ตัดจบเองไม่รอ max_steps (PLRS-20 r1: 9 interventions / 48 steps โดย endpoint ยังไม่เกิด)
    intervention_count = 0
    consecutive_write_rejects = 0
    # Every other stop condition here counts a STREAK, so one green run in between resets it
    # and a round can iterate on an unpassable assertion until the budget is gone. This one
    # counts IDENTITY: the same test failing again, whatever happened between.
    from core.progress import ProgressTracker
    progress = ProgressTracker()
    max_interventions = int(os.getenv("HEPHAESTUS_MAX_INTERVENTIONS", "8"))
    no_action_turns = 0
    max_no_action = int(os.getenv("MAX_NO_ACTION_TURNS", "3"))
    last_assistant_content = ""   # SCRUM-64: จับคำตอบซ้ำข้ามเทิร์น

    # ข้อเท็จจริงของ repo ตัวจริงต่อท้าย prompt: skill เขียนจากประสบการณ์ repo หนึ่ง แต่ agent
    # ทำงานหลาย repo — ตรงไหนที่ตัวอย่างใน skill ขัดกับของจริง ให้ของจริงชนะ (SCRUM-64)
    facts = conftest_facts(settings.AGENT_WORKSPACE)
    history = [
        {"role": "system", "content": SYSTEM_PROMPT + (f"\n\n{facts}" if facts else "")},
        {"role": "user", "content": task}
    ]

    # EXPLORATION BUDGET. Compaction drops old tool results, so a file read early falls out of
    # context and gets read again — PLRS-48 spent 65 of 75 steps on read_file/list_files,
    # re-reading pages.py 8 times and PLRS-47's tests 6 times, and never wrote a line. PLRS-46
    # did the same and only just finished, then ran out before it could commit. The model
    # cannot see its own budget, so it is told, once, at the point where reading has to stop.
    wrote_anything = False
    budget_warned = False
    read_only_streak = 0
    # Duplicate-read cache (ported from Prometheus after PLRS-83 round 2: 63 reads, ~30 of
    # them repeats — pages.py ×7, the card ×6 — and zero writes). Compaction drops old file
    # contents, so "it's in your history" is a lie; a repeat read is answered from this cache
    # instead of re-executing, and a round that keeps replaying reads it already has is ended.
    # A write to a file invalidates its entry — re-reading AFTER an edit is legitimate.
    # How much file text fits in ONE reply for THIS agent's configured output budget —
    # computed, because a hardcoded number is wrong the moment num_predict or the model
    # changes (see core/edit_budget.py for the derivation).
    from core.edit_budget import max_editable_chars
    _edit_budget_chars = max_editable_chars("Hephaestus")

    seen_reads = {}          # key -> {"step": n, "snippet": str}
    # What counts as a LOOP, learned the hard way across PLRS-83/85:
    #   - duplicates "since the last write" killed a round mid-progress (too broad)
    #   - consecutive duplicates of DIFFERENT files killed a round that was rehydrating its
    #     context after compaction dropped every tool result (also too broad — serving those
    #     from cache is cheap and correct, and the model needs them all before it can write)
    # A loop is the SAME read repeating. Rehydration is bounded separately, generously.
    same_read_repeats = {}   # read key -> times served from cache
    cache_serves_since_write = 0

    st = {k: v for k, v in locals().items() if k in _STATE_KEYS}
    st.update(progress=progress.to_state(), step=0, max_steps=max_steps, job_id=job_id,
              done=False, result=None, halted=None)
    return st


def _turn(st: dict) -> dict:
    """One turn of the loop — the body of the old `for step in range(max_steps):`."""
    st = dict(st)
    st["halted"] = None

    history = st["history"]
    agent_action_history = st["agent_action_history"]
    consecutive_test_failures = st["consecutive_test_failures"]
    persistent_code_block = st["persistent_code_block"]
    intervention_count = st["intervention_count"]
    consecutive_write_rejects = st["consecutive_write_rejects"]
    max_interventions = st["max_interventions"]
    no_action_turns = st["no_action_turns"]
    max_no_action = st["max_no_action"]
    last_assistant_content = st["last_assistant_content"]
    wrote_anything = st["wrote_anything"]
    budget_warned = st["budget_warned"]
    read_only_streak = st["read_only_streak"]
    _edit_budget_chars = st["_edit_budget_chars"]
    seen_reads = st["seen_reads"]
    same_read_repeats = st["same_read_repeats"]
    cache_serves_since_write = st["cache_serves_since_write"]
    step = st["step"]
    max_steps = st["max_steps"]
    job_id = st["job_id"]
    from core.progress import ProgressTracker
    progress = ProgressTracker.from_state(st.get("progress") or {})
    _advance = True   # a halted turn did not happen: it is replayed on resume, not counted
    try:

        print(f"\n🔄 Thinking (Step {step + 1})...")

        # A nudge that gets ignored costs the WHOLE budget. PLRS-50: warned at step 31 with
        # "no code written yet", then read files for 44 more steps and finished with no branch,
        # no commit, nothing — 75 steps to produce zero. Past two thirds with still nothing
        # written, the round cannot land anyway (committing, pushing and opening a PR takes
        # several steps on its own), so end it while the reason is still legible.
        if not wrote_anything and step >= max_steps * 0.67:
            print(f"\n❌ FAILED: {step + 1} of {max_steps} steps, no code written.")
            raise _Done(f"❌ Round ended at step {step + 1}/{max_steps} with NOTHING written — "
                    f"the budget nudge at step {int(max_steps * 0.4) + 1} was ignored and the "
                    f"remaining steps could not have delivered a PR anyway.\n"
                    f"   This is what an oversized card looks like from the inside: the "
                    f"contract's files_to_touch is large enough that reading it all consumes "
                    f"the round. Split the card, or hand the implementation over — re-running "
                    f"as-is will spend the same 75 steps the same way.")

        if not budget_warned and not wrote_anything and step >= max_steps * 0.4:
            budget_warned = True
            history.append({"role": "user", "content":
                f"⏳ BUDGET CHECK — step {step + 1} of {max_steps}, and you have not written "
                f"any code yet. Reading is not progress. STOP exploring now and start PHASE 3: "
                f"write the failing test, then the implementation. If a file you read earlier "
                f"has scrolled out of context, do NOT re-read it — write what you know and fix "
                f"what the tests tell you. You must still commit, push and open a PR before "
                f"step {max_steps}, and that takes several steps."})
            print(f"⏳ budget nudge at step {step + 1}: no code written yet")

        # --- LLM Query ---
        try:
            # C: compact old steps into a digest — full files/old test logs drop out, the model
            # keeps a per-step progress memory + the last N exchanges verbatim (core.history_trim)
            from core.history_trim import compact_history
            history = compact_history(history, agent="Hephaestus")
            content = query_qwen_with_retry(history, agent="Hephaestus", think=False)
        except LLMQueryError as e:
            print(f"❌ LLM query failed after retries: {e}")
            raise _Halt(f"LLM query failed after retries: {e}")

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

            # 1.2 Extract Code Blocks — ตรรกะอยู่ใน extract_code_block() ข้างล่างไฟล์นี้
            new_code_block, ambiguous = extract_code_block(content, tool_calls,
                                                           is_markdown_mode)
            if ambiguous:
                print(f"🚫 BLOCKED: Ambiguous! Found 2 significant code blocks.")
                error_msg = (
                    "🛑 SYSTEM ERROR: Multiple Files Detected!\n"
                    "I found two large code blocks but I'm not in Markdown mode.\n"
                    "👉 RULE: Send ONE file per message."
                )
                history.append({"role": "assistant", "content": content})
                history.append({"role": "user", "content": error_msg})
                raise _Next()

        # An EMPTY fenced block is how a deletion is expressed: "replace this anchor with
        # nothing". It is not a missing block. PLRS-82 round 2 died on this — the agent sent
        # ```python``` with nothing in it, memory strip()ed to "", and the delivery guard then
        # reported "no Markdown block found" for a block that was right there. Deleting dead
        # code is ordinary work; it must not require rewriting the whole file.
        wants_empty_replacement = new_code_block is not None and not new_code_block.strip()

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
            # NO-PROGRESS CAP — matches Prometheus/Athena/Artemis. Nothing parsed means no tool
            # runs, so no result is appended and the next turn's input is identical: the model
            # gives the identical answer and the round grinds to max_steps having done nothing.
            print("❌ No valid action found.")
            no_action_turns += 1
            history.append({"role": "assistant", "content": content})
            if no_action_turns >= max_no_action:
                print(f"❌ FAILED: {no_action_turns} turns with no action JSON — ending the "
                      f"round rather than re-asking until max_steps.")
                raise _Done(f"❌ Stalled: {no_action_turns} consecutive turns produced no action JSON.")
            # A quote-heavy `python -c "..."` one-liner inside the JSON is the classic way to
            # get here (PLRS-83: nested quotes + {braces} in the command string broke three
            # turns in a row and killed the round) — name the escape hatch explicitly.
            if '"run_command"' in content and ("python -c" in content or '\\"' in content):
                hint = ("Your run_command string embeds quotes/braces that break the JSON. "
                        "Do NOT retry it inline. Write the probe as a file instead: a "
                        "```python code block, then "
                        '{ "action": "write_file", "args": { "file_path": "tests/_probe.py", '
                        '"content": "LAST_CODE_BLOCK" } }, then run_command '
                        '"python tests/_probe.py".')
            # A multi-line `target_text` is the same failure in a different tool: PLRS-81 put
            # a whole class definition (newlines + escaped quotes) inside the JSON and the
            # object was cut off mid-string. LAST_CODE_BLOCK detaches the REPLACEMENT, never
            # the anchor — so the anchor itself has to be small.
            elif '"edit_file"' in content and ('\\n' in content or '\\"' in content):
                hint = ("Your edit_file `target_text` spans multiple lines, so the JSON was "
                        "cut off before it closed. `target_text` must be ONE short unique "
                        "line to anchor on (e.g. `    driver_id: int | None = None`). If the "
                        "change is bigger than that, do NOT anchor on a block: rewrite the "
                        "whole file with a ```python block followed by "
                        '{ "action": "write_file", "args": { "file_path": "<path>", '
                        '"content": "LAST_CODE_BLOCK" } }.')
            # A very long reply with no action is the third face of the same problem: the
            # model tried to REWRITE a big file, spent its whole output budget inside the
            # code block, and never reached the JSON (PLRS-86: 656 lines of pages.py). For
            # an ADDITIVE change that rewrite was never necessary.
            elif "```" in content and len(content) > _edit_budget_chars:
                hint = (f"Your reply spent its whole output budget (~{_edit_budget_chars} "
                        f"characters of file text per reply) inside a code block and never "
                        f"reached the action JSON. Do NOT rewrite a large file to add to it: "
                        f"send ONLY THE NEW CODE in the ```python block and use "
                        '{ "action": "append_file", "args": { "file_path": "<path>", '
                        '"content": "LAST_CODE_BLOCK" } } — appended code continues the SAME '
                        "module, so do not repeat imports or the router line. Put the JSON "
                        "on the FIRST line if you are unsure it will fit.")
            # The fourth face: the reply never reached an action because it repeated the SAME
            # paragraph until the output budget ran out (PLRS-82: 12 copies of "Let me try a
            # different approach"). Degenerate repetition always means the model is stuck on a
            # constraint it thinks is unsolvable — so answer the constraint, not the format.
            elif _is_degenerate_repetition(content):
                hint = ("You repeated the same paragraph until your output budget ran out. "
                        "That means you believe you are stuck. You are not — pick the escape "
                        "that matches your case and emit the JSON on the FIRST line:\n"
                        "  • anchor appears more than once → add \"occurrence\": <n> "
                        "(1-based, the error lists the line numbers). Do NOT lengthen the "
                        "anchor into multiple lines.\n"
                        "  • you need to DELETE a block → anchor on its first line and "
                        "replace it with the code that should remain.\n"
                        "  • nothing else works → rewrite the whole file with write_file.\n"
                        "Do not explain the plan again. Emit the action.")
            else:
                hint = ("No action JSON found. Do NOT describe the call in prose "
                        "or markdown (`**Action:** ...`). Respond with exactly one "
                        'JSON object, e.g. { "action": "read_file", '
                        '"args": { "file_path": "src/main.py" } }')

            # CROSS-TURN REPETITION (SCRUM-64): the reply is the PREVIOUS reply again. Nothing
            # new entered the context (no action ⇒ no tool result) and the same hint went back,
            # so the model re-derives the same dead end until the no-action cap ends the round
            # (SCRUM-37 rounds 5+6 died here, one step short of a PR). Repeating the format
            # rule cannot break a loop whose cause is an unchanged input — so change the input:
            # drop the duplicated guard rejections that are feeding the dead end, and answer
            # the obstacle with a concrete, minimal next move.
            if _repeats_previous(content, last_assistant_content or ""):
                pruned = _drop_duplicate_rejections(history)
                print(f"🔁 Repeat of the previous reply — escalating "
                      f"(pruned {pruned} duplicate rejection(s) from context)")
                hint = ("You just sent the SAME reply as your previous turn, so you are in a "
                        "loop: re-reasoning about a constraint instead of acting on it. Stop "
                        "analysing. In THIS reply do all three, nothing else:\n"
                        "  1. one sentence: the single concrete obstacle you are stuck on;\n"
                        "  2. the SMALLEST action that makes progress even if imperfect — "
                        "read_file to see the current text, or append_file with only the new "
                        "code; a partial step that runs beats a perfect plan that never does;\n"
                        "  3. the action JSON on the FIRST line of the reply.\n"
                        "If a guard rejected a write, its message names the allowed route — "
                        "take that route; do not re-argue it. If a file's real content is "
                        "unclear, read_file it rather than reasoning about what it might hold.")
            last_assistant_content = content
            history.append({"role": "user", "content": hint})
            raise _Next()
        no_action_turns = 0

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
                # `git status --porcelain` is the ONLY authority on uncommitted work, and it is
                # deliberately the only source here. This used to also treat every
                # `git clean -nd` line as dirt, which deadlocked PLRS-55: an EMPTY untracked
                # directory (tmp/) is reported by `git clean -nd` but git cannot track empty
                # directories, so `git add .` + `git commit` can never clear it and
                # `git status` never even mentions it. The agent kept answering, truthfully,
                # "the working tree is clean" and burned its whole remaining step budget.
                # A directory with nothing in it is not uncommitted work.
                status = run_sandbox_command("git status --porcelain", cwd=workspace)

                dirty_items = []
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

                if dirty_items:
                    # ⚠️ Build this with an explicit join, NOT a conditional expression spanning
                    # concatenated literals: `"a" "b" if cond else "c" "d"` binds the ternary
                    # across the WHOLE concatenation, so the previous version silently threw the
                    # file list away whenever there were <= 10 items — i.e. always. The operator
                    # log printed the dirty paths while the model received nothing but
                    # subject-less boilerplate telling it to clean up something it was never
                    # shown. Naming the paths and the exact command is the whole point.
                    shown = dirty_items[:10]
                    paths = [ln[2:].strip().strip('"') for ln in shown]
                    error_msg = "\n".join([
                        "❌ FATAL: WORKSPACE IS DIRTY.",
                        "I found untracked/uncommitted changes:",
                        *shown,
                        (f"(...and {len(dirty_items) - 10} more)" if len(dirty_items) > 10 else ""),
                        "",
                        "--- [Suggested Cleanup] ---",
                        "1. Commit them (if they are part of the deliverable):",
                        '   {"action": "git_commit", "args": {"message": "<what these files are>"}}',
                        "2. Or delete them (if they are scratch files):",
                        '   {"action": "run_command", "args": {"command": "git clean -fd '
                        + " ".join(paths) + '"}}',
                        "👉 ACTION: Cleanup is REQUIRED before completing the task.",
                    ])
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
                                # any code file counts as source, not only .py — a Node/Godot repo
                                # (SOB2: server/answer/index.mjs) was read as "tests-only" and rejected
                                if f.startswith("src/") or f.startswith("app/") or (
                                        f.endswith(_SOURCE_EXTS) and "test" not in f
                                        and "/spec/" not in f"/{f}"):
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
                        elif test_files and not source_files:
                            # กัน PR ที่มีแต่ test แต่ source fix หายไป (เคยเกิด: agent revert fix ตัวเอง
                            # เหลือแต่ test → gate เดิมปล่อยผ่านเป็น "infra task" → PR ไม่มีโค้ดจริง)
                            validation_error = (
                                "❌ REJECTED: You changed TEST files but NO source files (src/ or app/).\n"
                                "For a code/bugfix task this means your actual fix is MISSING from the source.\n"
                                "👉 Verify the source file (e.g. src/main.py) really contains your change "
                                "(read it back), then git_commit + git_push again.\n"
                                "Do NOT complete with tests-only."
                            )
                        elif config_files and not source_files:
                            print("⚠️ Note: Only config files changed. Assuming infrastructure task.")

                        if not validation_error and has_changes:
                            gate_res = run_repo_gates(workspace)
                            if not gate_res["ok"]:
                                validation_error = ("❌ REJECTED: the repo's own gates fail on your branch.\n"
                                                    + format_gate_report(gate_res))
                        if not validation_error and not is_main:
                            pr_check = run_sandbox_command(f"gh pr list --head {current_branch}", cwd=workspace)
                            if "no open pull requests" in pr_check or not pr_check.strip():
                                validation_error = "❌ REJECTED: Code committed but NO Pull Request (PR) found. Please create a PR first."

                        # DOCKER CHECK — only when the pilot explicitly wants the DEV agent to
                        # locally deploy (HEPHAESTUS_REQUIRE_LOCAL_DEPLOY=on). Default OFF: a code
                        # task's DoD is "tests pass + PR"; the real deploy is Hermes's separate
                        # stage. Requiring a local docker-compose up here deadlocks the
                        # unit-test→PR flow (and the TDD wall then blocks the very deploy it demands).
                        if not validation_error and settings.HEPHAESTUS_REQUIRE_LOCAL_DEPLOY:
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
            if action in ["write_file", "append_file", "edit_file",
                          "replace_function"]:
                target_key = ("replacement_text"
                              if action in ("edit_file", "replace_function")
                              else "content")
                current_payload = str(args.get(target_key, ""))

                # กรณีที่ 1: AI เชื่อฟัง ใช้ LAST_CODE_BLOCK
                if current_payload == "LAST_CODE_BLOCK" or current_payload == "":
                    # A deliberate empty block on edit_file means "delete this anchor".
                    if action == "edit_file" and wants_empty_replacement:
                        args[target_key] = ""
                        print(f"🗑️  Empty block → deleting the anchor in {target_file}.")
                    elif not persistent_code_block:
                        msg = "🛑 ERROR: You used 'LAST_CODE_BLOCK' but didn't write a Markdown block before this. Please write the Markdown block first."
                        step_outputs.append(msg)
                        history.append({"role": "assistant", "content": content})
                        history.append({"role": "user", "content": msg})
                        print("🚫 Blocked: No Markdown block found in memory.")
                        break

                    # A STALE block must never become an edit_file REPLACEMENT. Memory exists
                    # to rehydrate a whole-file write after a rejection; an edit's replacement
                    # is written FOR its anchor, so reusing the last block silently swaps one
                    # line for a whole file and the duplicate-binding guard rejects it —
                    # forever, because the next turn reattaches the same stale block (SCRUM-37
                    # round 10: eight identical rejections; the model even diagnosed it
                    # correctly — "the tool is treating my markdown code block as a full file
                    # replacement" — and had no way to say "use a smaller one").
                    if action == "edit_file" and not new_code_block:
                        msg = ("🛑 ERROR: edit_file needs the replacement written in THIS reply. "
                               "Your last Markdown block belongs to an earlier step, and using "
                               f"it would replace `{str(args.get('target_text', ''))[:60]}` with "
                               f"that whole {len(persistent_code_block)}-char block. Send a "
                               "```python block containing ONLY the lines that replace the "
                               "anchor, then the edit_file JSON. (An empty block deletes the "
                               "anchor.)")
                        step_outputs.append(msg)
                        history.append({"role": "assistant", "content": content})
                        history.append({"role": "user", "content": msg})
                        print("🚫 Blocked: stale memory would become an edit replacement.")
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
                                # Read the pytest SUMMARY, not a stray "error" substring. A passing
                                # run's deprecation warning (e.g. "errors.pydantic.dev") contains
                                # "error" and must NOT be read as a failure — that false match
                                # deadlocked PLRS-4 (6 passed, yet the wall blocked deploy). Real
                                # failures show a COUNT: "1 failed" / "2 errors" / "no tests ran".
                                if re.search(r"\b\d+\s+(failed|error)", content_lower) or "no tests ran" in content_lower:
                                    last_pytest_status = "failed"
                                elif "passed" in content_lower:
                                    last_pytest_status = "passed"
                                else:
                                    last_pytest_status = "failed"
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

            # (specs.md gate removed: the published Design Contract IS the spec — forcing a
            # hand-written tmp/specs.md duplicated it, cost 1-2 steps per run, and drifted.)

            # 🛑 3b. CONFTEST GUARD — the scaffold's tests/conftest.py already wires the fixtures
            # (client, db, in-memory schema). A "'function' object has no attribute 'post'/'get'"
            # error is a TEST-FILE bug (the fixture wasn't injected), NOT a conftest bug — so do
            # NOT let the agent rewrite the working conftest and break it (the PLRS-4 fixture loop
            # where it patched a correct conftest 5× and never touched the real bug in test_lots.py).
            if action in ["write_file", "append_file", "edit_file", "replace_function"]:
                conftest_path = os.path.join(settings.AGENT_WORKSPACE, "tests", "conftest.py")
                if target_file.replace("\\", "/").endswith("tests/conftest.py") and os.path.exists(conftest_path):
                    msg = (
                        "❌ BLOCKED: tests/conftest.py already exists — the scaffold provides the fixtures "
                        "`client`, `db`, and the in-memory schema. Do NOT rewrite or edit it.\n"
                        "👉 A `'function' object has no attribute 'post'` / `'get'` error is a bug in YOUR "
                        "TEST FILE, not conftest: a pytest fixture is INJECTED as a test-function PARAMETER, "
                        "never imported.\n"
                        "   WRONG:  `from tests.conftest import client`  +  `def test_x():`  +  `client.post(...)`\n"
                        "   RIGHT:  `def test_x(client):`  +  `client.post(...)`   (no import of the fixture at all)\n"
                        "👉 Open tests/test_health.py and copy EXACTLY how it uses `client`. Fix your test file "
                        "to take `client` as a parameter and delete any `from ...conftest import ...` line."
                    )
                    step_outputs.append(msg)
                    history.append({"role": "assistant", "content": content})
                    history.append({"role": "user", "content": msg})
                    print("🚫 Blocked: Attempted to modify the scaffold's tests/conftest.py.")
                    break

            # 🛑 3c. REPO GATES — the target repo's own declared checks (.olympus/gates.json:
            # protected spec files, an executable spec) must pass before a PR can exist.
            # GitHub cannot enforce them on a private free-plan repo, and gate 3 never sees a
            # card fired outside the chain — so this is the one place every run passes through.
            if action == "create_pr":
                gate_res = run_repo_gates(settings.AGENT_WORKSPACE)
                if not gate_res["ok"]:
                    msg = ("❌ BLOCKED: the repo's own gates failed — no PR until they pass.\n"
                           + format_gate_report(gate_res) +
                           "\n👉 Fix your IMPLEMENTATION. If a protected spec file changed, revert it "
                           "(revert_file) — those files are the card, never the fix.")
                    step_outputs.append(msg)
                    history.append({"role": "assistant", "content": content})
                    history.append({"role": "user", "content": msg})
                    print("🚫 Blocked: create_pr while repo gates fail.")
                    break

                if gate_res["ok"] and not gate_res["declared"]:
                    # ผ่านเพราะไม่มีด่าน ไม่ใช่ผ่านเพราะตรวจแล้ว — ต้องเห็นใน log ของรอบ
                    print("⚠️ " + format_gate_report(gate_res))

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

            # --- 🚧 DUPLICATE-READ CACHE ---
            if action in ("read_file", "list_files", "get_jira_issue"):
                _rk = f"{action}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
                _prev = seen_reads.get(_rk)
                # A TRUNCATED cache entry is not a substitute for the read: PLRS-85 round 1
                # died because pages.py is 24k chars and the cache stored 4k — the model got
                # a prefix that lacked what it needed, asked again, got the same prefix, and
                # the replay counter killed a round that was starving, not looping. Only a
                # complete cached copy may answer a repeat; anything truncated re-reads.
                if _prev and _prev.get("snippet") and _prev.get("complete"):
                    same_read_repeats[_rk] = same_read_repeats.get(_rk, 0) + 1
                    cache_serves_since_write += 1
                    if same_read_repeats[_rk] >= 3:
                        print(f"❌ FAILED: the same read was requested "
                              f"{same_read_repeats[_rk] + 1} times — genuine loop.")
                        raise _Done(f"❌ Stalled: {action} {str(args)[:80]} requested "
                                f"{same_read_repeats[_rk] + 1} times with the full content "
                                f"served back each time.")
                    if cache_serves_since_write >= 12:
                        print(f"❌ FAILED: {cache_serves_since_write} cached reads without a "
                              f"single write — exploration is consuming the round.")
                        raise _Done(f"❌ Stalled: {cache_serves_since_write} cached reads with no "
                                f"file written.")
                    print(f"♻️ duplicate read served from cache: {action} {str(args)[:60]}")
                    step_outputs.append(
                        f"♻️ You already read this at step {_prev['step']} — full cached "
                        f"result below (it has NOT changed since; asking again returns this "
                        f"same text):\n{_prev['snippet']}\n"
                        f"⚠️ You have everything you asked for. Write the failing test or the "
                        f"implementation now.")
                    continue

            # --- Record & Execute ---
            agent_action_history.append({"action": action, "args": args})
            print(f"🔧 Executing: {action}")

            res_data = execute_tool_dynamic(action, args)
            result_for_ai = res_data["output"]

            # cache read results; a successful write invalidates the touched file's entry
            if action in ("read_file", "list_files", "get_jira_issue"):
                _rk = f"{action}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
                _full = str(result_for_ai)
                # Cap only to stop a pathological megafile from living in memory forever;
                # 60k covers every source file in these repos, so the cached copy is the
                # WHOLE read and re-serving it is exactly what the tool would have returned.
                seen_reads[_rk] = {"step": step + 1, "snippet": _full[:60000],
                                   "complete": len(_full) <= 60000}
            elif action in ("write_file", "append_file", "edit_file") and res_data["success"]:
                cache_serves_since_write = 0
                same_read_repeats.clear()
                _touched = args.get("file_path", "")
                seen_reads = {k: v for k, v in seen_reads.items() if _touched not in k}

            # Memory Flush
            if action in ["write_file", "append_file", "edit_file", "replace_function"] and res_data["success"]:
                persistent_code_block = None
                print("DEBUG: Memory flushed.", file=sys.stderr)

            # exploration budget: a successful write means the round is producing something
            if action in ("write_file", "append_file", "edit_file") and res_data["success"]:
                wrote_anything = True
                read_only_streak = 0
            elif action in ("read_file", "list_files"):
                read_only_streak += 1
                if read_only_streak == 12:
                    step_outputs.append(
                        "⏳ That is 12 reads in a row with nothing written. Whatever you are "
                        "looking for, decide without it — write the test and let it fail; a "
                        "failing test tells you more than another file will.")
                    print("⏳ read-only streak 12 — nudged")
            else:
                read_only_streak = 0

            # ⛔ WRITE-GUARD THRASH = the round is determined too. The pytest cap below only
            # counts FAILED TEST RUNS, so a round that never gets a file written never trips it:
            # PLRS-25 burned 41 steps on 25 guard rejections without running pytest ONCE
            # (inventing src/schemas.py, an src/integrations/ package shadowing
            # src/integrations.py, phantom services). Count consecutive rejected writes and end
            # the round at the same budget.
            if action in ["write_file", "append_file", "edit_file", "replace_function"]:
                if "REJECTED" in str(result_for_ai):
                    consecutive_write_rejects += 1
                    if consecutive_write_rejects >= max_interventions:
                        print(f"❌ FAILED: {consecutive_write_rejects} write-guard rejections in "
                              f"a row without a green test run — round is determined; ending "
                              f"early for finalize. Last guard: "
                              f"{str(result_for_ai).splitlines()[0][:160]}")
                        raise _Done(None)
                else:
                    consecutive_write_rejects = 0

            # No-progress check — runs on EVERY command result, not just pytest: the
            # robot suite and a plain `python -m pytest` both reach here, and the failure
            # identity is what matters, not which tool produced it.
            if action == "run_command":
                _p = progress.record(str(result_for_ai))
                if _p and _p[0] == "stop":
                    print(_p[1])
                    raise _Done(None)
                if _p and _p[0] == "warn":
                    print(_p[1])
                    result_for_ai += _p[1]

            # =========================================================
            # 🔁 LOOP & ERROR DETECTOR (Pytest) - RESTORED!
            # =========================================================
            if action == "run_command" and "pytest" in args.get("command", ""):
                if "FAILURES" in str(result_for_ai) or "ERRORS" in str(result_for_ai):
                    consecutive_test_failures += 1
                    print(f"⚠️ Pytest Failed! Count: {consecutive_test_failures}")
                else:
                    consecutive_test_failures = 0

                # ⛔ SYNTAX / COLLECTION error → tell the agent to REWRITE THE WHOLE FILE immediately,
                # INDEPENDENT of the failure counter. A collection error can appear while the counter
                # is still < 2 (it resets on any passing run), so the rewrite guidance below never
                # fired for it (PLRS-9: owners.py IndentationError patched into a worse one). A file
                # that won't parse is almost always a broken edit_file patch — rewriting beats patching.
                _pl = str(result_for_ai).lower()
                if ("syntaxerror" in _pl or "indentationerror" in _pl
                        or "error during collection" in _pl or "importerror while loading conftest" in _pl):
                    _broken = "the file you just edited"
                    for record in reversed(agent_action_history):
                        if record['action'] in ["write_file", "edit_file", "append_file"]:
                            _broken = record['args'].get('file_path', _broken)
                            break
                    result_for_ai += (
                        f"\n\n⛔ SYNTAX / COLLECTION ERROR — `{_broken}` does not parse (a stray/unmatched "
                        "bracket or paren, or a bad indent from an edit_file patch). Do NOT send another "
                        "edit_file — more partial patches make it worse. `read_file` the WHOLE file, then "
                        "`write_file` the ENTIRE corrected file in one shot."
                    )
                    print(f"⛔ Syntax/collection error in {_broken} → advising full rewrite.")

                if consecutive_test_failures >= 2:
                    last_edited_file = "the source code"
                    for record in reversed(agent_action_history):
                        if record['action'] in ["write_file", "edit_file", "append_file"]:
                            last_edited_file = record['args'].get('file_path', "the source code")
                            break

                    # Surface the ACTUAL pytest error verbatim — never guess a category.
                    # pytest already names the true cause on its `E   ...` lines and in the
                    # short summary; distilling those (instead of asserting "it's a syntax
                    # error") lets the agent fix the real root cause rather than chase a
                    # hardcoded wrong diagnosis.
                    _err_lines = []
                    for _ln in str(result_for_ai).splitlines():
                        _s = _ln.strip()
                        if _s.startswith(("E   ", "ERROR ", "FAILED ")):
                            _err_lines.append(_s)
                    distilled = "\n".join(dict.fromkeys(_err_lines))[:800]  # dedupe + cap
                    err_block = ("--- actual pytest error ---\n" + distilled
                                 if distilled else "Re-read the full pytest output above.")
                    # A SyntaxError / "error during collection" means the file won't even parse —
                    # almost always a broken edit_file patch (a stray/unmatched bracket). Patching
                    # further with edit_file tends to make it worse; rewrite the whole file instead.
                    _res_low = str(result_for_ai).lower()
                    rewrite_hint = ""
                    if ("syntaxerror" in _res_low or "indentationerror" in _res_low
                            or "error during collection" in _res_low):
                        rewrite_hint = (
                            f"\n⛔ SYNTAX / COLLECTION error — `{last_edited_file}` does not parse (usually a "
                            "bad edit_file patch: a stray or unmatched bracket/paren). STOP patching with "
                            "edit_file — more partial edits make it worse. Re-read the whole file, then REWRITE "
                            "IT COMPLETELY with ONE `write_file` (a full, valid file). Do NOT send another edit_file.\n"
                        )
                    # escalation: the SAME assertion failing repeatedly usually means the TEST
                    # is wrong, not the code (coder:32b burned 20+ steps re-"fixing" working
                    # code against a broken self-written assertion on PLRS-8/13)
                    # ...but only a test THIS round wrote can be the bug. A failing test that was
                    # already on origin/main is somebody's spec (SOB2 keeps 27 rule invariants
                    # as tests): "fix the TEST" there is how a suite goes green on wrong code
                    # (PLRS-50). Which side of that line a test sits on is a git fact, so the
                    # machine decides it instead of asking the model to judge.
                    test_suspect_hint = ""
                    if consecutive_test_failures >= 3:
                        _pinned = _preexisting_failing_tests(result_for_ai, settings.AGENT_WORKSPACE)
                        if _pinned:
                            test_suspect_hint = (
                                "\n🔒 ESCALATION — these failing tests already existed on origin/main "
                                "BEFORE this round: " + ", ".join(_pinned) + ". They are the "
                                "specification, not your draft — the SOURCE is wrong. Do NOT edit, "
                                "weaken, skip or delete them; fix the code until they pass.\n")
                        else:
                            test_suspect_hint = (
                                "\n🔁 ESCALATION — the same failure keeps repeating. STOP editing the "
                                "source. Re-derive the expected value BY HAND from the design "
                                "contract's worked_examples; if your test asserts anything else, the "
                                "TEST is the bug — fix the assertion/seed in the TEST file now.\n")
                    # ENDPOINT-FIRST: pytest ตกทั้งที่รอบนี้ยังไม่เคยเขียนไฟล์ใต้ src/ เลย =
                    # ของจริงยังไม่ถูกสร้าง — ไล่แก้เทสไปก็ไม่มีวันเขียว (PLRS-20 r1: 48 steps
                    # หมดไปกับ test_penalty.py ล้วนๆ) และต้องกลบ test_suspect_hint ที่จะพาไป
                    # แก้เทสอีกทาง
                    _src_written = any(
                        rec["action"] in ("write_file", "append_file", "edit_file")
                        and "src" in str(rec["args"].get("file_path", "")).replace("\\", "/").split("/")
                        for rec in agent_action_history)
                    no_src_hint = ""
                    if not _src_written:
                        no_src_hint = (
                            "\n🏗️ YOU HAVE NOT WRITTEN ANY src/ CODE THIS ROUND — the endpoint "
                            "you are testing DOES NOT EXIST yet. Failing tests cannot be fixed "
                            "from the test file. STOP editing tests: read the design contract, "
                            "then implement the endpoint in src/routers/ (append to the existing "
                            "router) FIRST.\n")
                    # เทสที่เคยเขียวพังยกแผง = write ล่าสุดของตัวเองไปพังของ SHARED —
                    # ให้ทางถอย (revert_file) แทนการไล่ปะทีละอาการ (PLRS-15 r1 เผา 20+ steps)
                    mass_hint = ""
                    _mf = re.search(r"(\d+) failed", str(result_for_ai))
                    if _mf and int(_mf.group(1)) >= 5:
                        mass_hint = (
                            f"\n💥 {_mf.group(1)} tests failed AT ONCE — previously-green tests "
                            "breaking in bulk means your LAST write broke something SHARED (an "
                            "import, the router object, a model). Do NOT patch symptom by "
                            f"symptom: call revert_file(\"{last_edited_file}\") to restore the "
                            "committed version, then re-apply ONLY your new endpoint/function "
                            "with append_file.\n")
                    if no_src_hint:
                        test_suspect_hint = ""  # "เทสอาจผิด" ตรงข้ามกับ "ไปเขียน src ก่อน"
                    warning_msg = (
                        "\n\n🛑 SYSTEM INTERVENTION:\n"
                        f"pytest has failed {consecutive_test_failures} times in a row. "
                        "Stop guessing — read the exact error and fix its ROOT CAUSE.\n"
                        f"{no_src_hint}"
                        f"{mass_hint}"
                        f"{test_suspect_hint}"
                        f"{err_block}\n"
                        f"{rewrite_hint}"
                        "👉 Diagnose the specific exception: e.g. a NameError = a missing/renamed import "
                        "or undefined symbol; an ImportError = wrong module path; an AssertionError = the "
                        "code's output disagrees with the expected value.\n"
                        "👉 Fix the real cause in the RIGHT file. Do NOT weaken, loosen, or delete a test "
                        "assertion just to force a pass — the design contract's worked_examples are the "
                        f"oracle. (Last file you edited: `{last_edited_file}`.)"
                    )
                    print(warning_msg)
                    result_for_ai += warning_msg
                    intervention_count += 1
                    if intervention_count >= max_interventions:
                        print(f"❌ FAILED: intervention cap reached "
                              f"({intervention_count}/{max_interventions}) — round is "
                              f"determined; ending early for finalize. Last error class: "
                              f"{distilled.splitlines()[0][:160] if distilled else 'see log'}")
                        raise _Done(None)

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
            raise _Done(None)

        # Append to history
        history.append({"role": "assistant", "content": content})
        history.append({"role": "user", "content": "\n".join(step_outputs)})

    except _Done as d:
        st["done"] = True
        st["result"] = d.value
    except _Halt as h:
        st["halted"] = str(h)
        _advance = False
    except _Next:
        pass
    finally:
        _l = locals()
        for _k in _STATE_KEYS:
            st[_k] = _l[_k]
        st["progress"] = progress.to_state()
        st["step"] = step + (1 if _advance else 0)
    return st



def run_hephaestus_task(task: str, job_id: str = None, max_steps: int = 75,
                        resume: bool = False):
    if settings.CURRENT_AGENT_NAME != "Hephaestus":
        settings.CURRENT_AGENT_NAME = "Hephaestus"

    # 1️⃣ SETUP LOGGING
    if not job_id:
        job_id = f"manual_{uuid.uuid4().hex[:8]}"

    # --- Path Setup ---
    log_filename = agent_log_path("hephaestus", job_id=job_id, task=task)

    # Setup Dual Logger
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

        # --- the loop, as a graph: see "THE LOOP AS A GRAPH" above ---------------------------
        checkpointer = _make_checkpointer()
        graph = _build_graph(checkpointer)
        cfg = _graph_config(job_id, max_steps)
        start = None
        if resume:
            if checkpointer is None:
                print("❌ resume requested but checkpointing is off (LOOP_CHECKPOINT=0)")
                return "❌ Cannot resume: checkpointing is disabled."
            saved = dict(graph.get_state(cfg).values or {})
            if not saved:
                print(f"ℹ️ no checkpoint for job {job_id} — starting fresh")
                start = _initial_state(task, job_id, max_steps)
            elif saved.get("done"):
                print(f"❌ job {job_id} already ended as determined: {str(saved.get('result'))[:200]}")
                return (f"❌ Cannot resume {job_id}: that round ended on its own verdict "
                        f"({str(saved.get('result'))[:160]}). Start a new job instead.")
            else:
                print(f"⏯️ RESUMING job {job_id} at step {saved['step'] + 1} "
                      f"(stopped because: {saved.get('halted') or 'max_steps'})")
                # as_node="turn": the routing edge re-evaluates from the restored state, so a
                # thread that reached END (halted / out of steps) can continue.
                graph.update_state(cfg, {"halted": None, "max_steps": max_steps}, as_node="turn")
        else:
            start = _initial_state(task, job_id, max_steps)

        final = graph.invoke(start, cfg)
        if final.get("done"):
            # A finished round refuses resume anyway, and its checkpoints are the whole history
            # at every turn: SOB2-12's first live round left 28 of them, 11.7 MB, for 26 turns.
            # Halted rounds keep theirs — that is what resume reads.
            # The thread is replaced by one small tombstone (done + verdict) so a later
            # resume=True is still refused with the original verdict instead of silently
            # starting over.
            if checkpointer is not None:
                try:
                    checkpointer.delete_thread(job_id)
                    graph.update_state(cfg, {"done": True, "result": final.get("result"),
                                             "step": final.get("step"), "halted": None,
                                             "max_steps": max_steps}, as_node="turn")
                except Exception as e:  # noqa: BLE001
                    print(f"⚠️ checkpoint cleanup skipped: {e}")
            return final.get("result")
        if final.get("halted"):
            print(f"⏸️ HALTED at step {final['step']}: {final['halted']}\n"
                  f"   resumable: run_hephaestus_task(task, job_id={job_id!r}, resume=True)")
            return
        print("❌ FAILED: Max steps reached.")

    finally:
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