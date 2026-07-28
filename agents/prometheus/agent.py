import sys
import json
import logging
import re
import os
import ast
import uuid
from datetime import datetime
from typing import Dict, Any
import core.network_fix

# ✅ Core Configuration & LLM
from core.config import settings
from core.llm_client import query_qwen_with_retry, LLMQueryError
from core.utils import DualLogger
from core.parser import extract_all_jsons as _extract_all_jsons, sanitize_json_input

# ✅ Core Tools
from core.tools.jira_ops import get_jira_issue

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - [Prometheus] %(message)s')
logger = logging.getLogger("Prometheus")

# Prometheus ไม่มี git repo (upstream ของ Hephaestus/Athena) — เก็บ contract ไว้ที่ folder กลาง
DESIGN_CONTRACT_DIR = os.path.join(settings.BASE_WORKSPACE_DIR, "design_contracts")

JSON_BLOCK_START = "```json"
JSON_BLOCK_END = "```"

REQUIRED_KEYS = ["ticket", "summary", "endpoints", "request", "success",
                 "error_contract", "business_rules", "edge_cases",
                 "worked_examples", "files_to_touch", "out_of_scope"]

# rules_code เป็น field บังคับ "เมื่อ feature คำนวณผลลัพธ์" — validator จะ exec แล้วตรวจ worked_examples
# Banned-construct guard lives in core.rules_sandbox (single source of truth shared with Themis's
# review gate) so the two can never drift and dead-end the design loop.
from core.rules_sandbox import RULES_BANNED as _RULES_BANNED


# ==============================================================================
# 🛠️ AGENT SPECIFIC TOOLS
# ==============================================================================

def _validate_contract(contract) -> list:
    """ตรวจโครง Design Contract — generic (ไม่รู้ business rule ของ ticket ไหน)
    คืน list ของ error strings (ว่าง = ผ่าน)"""
    errors = []
    if not isinstance(contract, dict):
        return ["The contract must be a single JSON object with the required keys."]

    for key in REQUIRED_KEYS:
        if key not in contract:
            errors.append(f"missing required key '{key}'.")

    eps = contract.get("endpoints")
    if not isinstance(eps, list) or not eps:
        errors.append("'endpoints' must be a non-empty list of {method, path}.")
    else:
        for i, ep in enumerate(eps):
            if not isinstance(ep, dict) or "method" not in ep or "path" not in ep:
                errors.append(f"endpoints[{i}] must have both 'method' and 'path'.")

    errc = contract.get("error_contract")
    if not isinstance(errc, list):
        errors.append("'error_contract' must be a list (use [] only if the endpoint truly has no error path).")
    else:
        for i, e in enumerate(errc):
            if not isinstance(e, dict):
                errors.append(f"error_contract[{i}] must be an object.")
                continue
            for k in ("condition", "status", "body"):
                if k not in e:
                    errors.append(f"error_contract[{i}] missing '{k}'.")

    ex = contract.get("worked_examples")
    if not isinstance(ex, list) or len(ex) < 3:
        errors.append("'worked_examples' must have AT LEAST 3 entries (normal + boundary + error).")
    else:
        for i, w in enumerate(ex):
            if not isinstance(w, dict) or "input" not in w or "expected" not in w:
                errors.append(f"worked_examples[{i}] must have both 'input' and 'expected'.")

    for list_key in ("business_rules", "edge_cases", "files_to_touch", "out_of_scope"):
        if list_key in contract and not isinstance(contract[list_key], list):
            errors.append(f"'{list_key}' must be a list.")

    return errors


def _check_worked_examples(contract: dict) -> list:
    """Executable gate: exec the contract's own rules_code and verify EVERY worked_example
    against it. worked_examples are the oracle Hephaestus/Athena trust — an LLM-computed
    example that contradicts the rules poisons both. Generic — no ticket-specific logic.
    คืน list ของ error strings (ว่าง = ผ่าน / หรือไม่มี rules_code = ข้าม)"""
    rules_code = contract.get("rules_code")
    examples = contract.get("worked_examples", [])
    if not rules_code or not isinstance(rules_code, str):
        # ไม่มี rules_code — ตรวจไม่ได้ (feature ที่ไม่ได้คำนวณผล ไม่ต้องมีก็ได้)
        return []

    lowered = rules_code.lower()
    for banned in _RULES_BANNED:
        if banned in lowered:
            return [f"rules_code contains forbidden construct '{banned}' — must be pure computation "
                    f"(no imports except re/math, no I/O)."]

    ns = {}
    try:
        exec(rules_code, ns)  # noqa: S102 — banned-token guarded, sandboxed by convention
    except Exception as e:
        return [f"rules_code crashed on load: {type(e).__name__}: {e}"]

    fn = ns.get("expected")
    if not callable(fn):
        return ["rules_code must define a function with signature `def expected(payload):` "
                "(exactly one parameter, a dict)."]

    errors = []
    for i, w in enumerate(examples):
        if not isinstance(w, dict):
            continue
        payload = w.get("input")
        stated = w.get("expected")
        try:
            computed = fn(payload)
        except Exception as e:
            errors.append(
                f"worked_examples[{i}] rules_code raised {type(e).__name__} on input {payload!r}. "
                f"`expected(payload)` must take ONE dict and read fields with payload.get(...); "
                f"do NOT use named parameters — inputs that lack a key must fall through to `return None`.")
            continue
        if computed is None:
            continue  # error-contract case: rules_code opts out
        # เทียบเฉพาะ key ที่ stated ระบุ (stated อาจมี status/body wrapper ของ error case)
        if isinstance(stated, dict) and isinstance(computed, dict):
            for k, v in computed.items():
                if k in stated and stated[k] != v:
                    errors.append(
                        f"worked_examples[{i}] ({payload!r}): '{k}' says {stated[k]!r} but your own "
                        f"rules_code computes {v!r} — fix the example (or the rule) to match.")
                elif k not in stated:
                    errors.append(
                        f"worked_examples[{i}] ({payload!r}): rules_code produces '{k}'={v!r} but the "
                        f"example omits it — add it.")
    return errors


def _render_markdown(contract: dict) -> str:
    """สร้าง .md อ่านง่ายสำหรับมนุษย์ / review — JSON คือ source of truth"""
    lines = [f"# Design Contract — {contract.get('ticket', '?')}", "",
             f"> {contract.get('summary', '')}", ""]

    def section(title, body):
        lines.append(f"## {title}")
        lines.append(body)
        lines.append("")

    eps = "\n".join(f"- `{e.get('method','')} {e.get('path','')}`" for e in contract.get("endpoints", []))
    section("Endpoints", eps or "_none_")
    section("Request", "```json\n" + json.dumps(contract.get("request", {}), indent=2, ensure_ascii=False) + "\n```")
    section("Success", "```json\n" + json.dumps(contract.get("success", {}), indent=2, ensure_ascii=False) + "\n```")

    errc = "\n".join(
        f"- **{e.get('condition','')}** → `{e.get('status','')}` `{json.dumps(e.get('body',{}), ensure_ascii=False)}`"
        for e in contract.get("error_contract", []))
    section("Error contract", errc or "_none_")
    section("Business rules", "\n".join(f"- {r}" for r in contract.get("business_rules", [])) or "_none_")
    section("Edge cases", "\n".join(f"- {c}" for c in contract.get("edge_cases", [])) or "_none_")

    ex = "\n".join(
        f"- `{json.dumps(w.get('input'), ensure_ascii=False)}` → `{json.dumps(w.get('expected'), ensure_ascii=False)}`"
        for w in contract.get("worked_examples", []))
    section("Worked examples (oracle)", ex)
    section("Files to touch", "\n".join(f"- {f}" for f in contract.get("files_to_touch", [])) or "_none_")
    section("Out of scope (regression guard)", "\n".join(f"- {o}" for o in contract.get("out_of_scope", [])) or "_none_")
    return "\n".join(lines)


# --- 🗄️ schema gate -----------------------------------------------------------
# setup/teardown SQL must reference tables/columns that EXIST in the project's real DB.
# The LLM invented a `bookings` table + an `expired` column for PLRS-13 (the entity actually
# lives in `reservations`) and Themis's gates can't see schema — so every downstream artifact
# (CSV, robot, deploy smoke) would have failed. Deterministic check against information_schema,
# same philosophy as the worked-example oracle: reject + name the real schema so the model can
# self-correct in its retry loop. Best-effort: no SCHEMA_DB_<PREFIX> env / DB unreachable → skip
# (an infra outage must never block designing).

_SQL_INSERT_RE = re.compile(r"INSERT\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)", re.IGNORECASE)
_SQL_TABLE_RE = re.compile(r"(?:TRUNCATE(?:\s+TABLE)?|DELETE\s+FROM|UPDATE)\s+([A-Za-z_][A-Za-z0-9_]*)",
                           re.IGNORECASE)


def _load_live_schema(issue_key: str):
    """{table: {columns}} from the project's QA DB, resolved via env `SCHEMA_DB_<PREFIX>`
    (e.g. SCHEMA_DB_PLRS=postgresql://parking:parking@localhost:5438/parking).
    None → schema not checkable (no env / connect failed) — caller skips the gate."""
    prefix = (issue_key or "").split("-")[0].upper()
    from core.config import env_value
    uri = env_value(f"SCHEMA_DB_{prefix}")
    if not uri:
        return None
    try:
        import psycopg2
        conn = psycopg2.connect(uri, connect_timeout=5)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT table_name, column_name FROM information_schema.columns "
                            "WHERE table_schema = 'public'")
                schema = {}
                for table, col in cur.fetchall():
                    schema.setdefault(table.lower(), set()).add(col.lower())
                return schema or None
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"schema gate skipped — cannot read {prefix} schema: {e}")
        return None


def _check_schema(contract: dict) -> list:
    """Validate every setup/teardown statement's table+columns against the live schema.
    Returns error strings naming the REAL tables/columns (the model's retry feedback)."""
    schema = _load_live_schema(contract.get("ticket") or "")
    if schema is None:
        return []
    errors = []
    for section in ("setup", "teardown"):
        for stmt in contract.get(section) or []:
            if not isinstance(stmt, str):
                continue
            m = _SQL_INSERT_RE.search(stmt)
            if m:
                table = m.group(1).lower()
                cols = [c.strip().strip('"').lower() for c in m.group(2).split(",") if c.strip()]
                if table not in schema:
                    errors.append(
                        f"{section}: table '{table}' does NOT exist in the project DB. Real tables: "
                        f"{sorted(schema)}. A follow-on story must REUSE the existing entity's table "
                        f"— never invent a new one.")
                else:
                    unknown = [c for c in cols if c not in schema[table]]
                    if unknown:
                        errors.append(
                            f"{section}: table '{table}' has no column(s) {unknown}. Its real columns: "
                            f"{sorted(schema[table])}. Derived states (e.g. 'expired') are computed "
                            f"from real columns, not stored ones.")
                continue
            m = _SQL_TABLE_RE.search(stmt)
            if m:
                table = m.group(1).lower()
                if table not in schema:
                    errors.append(
                        f"{section}: table '{table}' does NOT exist in the project DB. Real tables: "
                        f"{sorted(schema)}.")
    return errors


def save_design_contract(filename: str, content) -> str:
    """Validate the design contract JSON and persist it (JSON + rendered Markdown)."""
    if isinstance(content, str):
        try:
            contract = json.loads(content)
        except json.JSONDecodeError:
            try:
                contract = ast.literal_eval(content)
            except (ValueError, SyntaxError) as e:
                return (f"❌ Contract Validation Failed (1 error(s)). Fix and call save_design_contract again:\n"
                        f"  - could not parse the JSON block: {e}")
    else:
        contract = content

    errors = _validate_contract(contract)
    if errors:
        error_list = "\n".join(f"  - {e}" for e in errors)
        return (f"❌ Contract Validation Failed ({len(errors)} error(s)). Fix ALL issues and call "
                f"save_design_contract again:\n{error_list}")

    # 🧾 Executable gate — รัน rules_code ตรวจ worked_examples (oracle ต้องเชื่อถือได้)
    oracle_errors = _check_worked_examples(contract)
    if oracle_errors:
        error_list = "\n".join(f"  - {e}" for e in oracle_errors)
        return (f"❌ Worked-Example Check Failed ({len(oracle_errors)} error(s)). The contract was NOT "
                f"saved — your worked_examples (the oracle) disagree with your own rules_code.\n{error_list}\n"
                f"Fix the examples (or the rule) so every example matches, then call save_design_contract again.")

    # 🗄️ Schema gate — setup/teardown ต้องอ้างตาราง/คอลัมน์ที่มีจริงใน DB ของ project
    schema_errors = _check_schema(contract)
    if schema_errors:
        error_list = "\n".join(f"  - {e}" for e in schema_errors)
        return (f"❌ Schema Check Failed ({len(schema_errors)} error(s)). The contract was NOT saved — "
                f"its setup/teardown SQL references tables/columns that do not exist in the project's "
                f"database.\n{error_list}\n"
                f"Rewrite the SQL against the REAL schema listed above, then call save_design_contract again.")

    if not filename.endswith(".json"):
        filename = filename.rsplit(".", 1)[0] + ".json"

    os.makedirs(DESIGN_CONTRACT_DIR, exist_ok=True)
    json_path = os.path.join(DESIGN_CONTRACT_DIR, filename)
    md_path = json_path[:-5] + ".md"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(contract, f, indent=2, ensure_ascii=False)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(_render_markdown(contract))

    return (f"✅ Design Contract saved: {json_path}\n"
            f"   ({len(contract.get('error_contract', []))} error cases, "
            f"{len(contract.get('worked_examples', []))} worked examples, "
            f"{len(contract.get('edge_cases', []))} edge cases)\n"
            f"   Rendered: {md_path}\n"
            f"   Next: publish to Apollo (KB + linked Jira sub-ticket) — then Hephaestus & Athena consume it.")


from core.tools.apollo_client import publish_design_contract

TOOLS = {
    "get_jira_issue": get_jira_issue,
    "save_design_contract": save_design_contract,
    "publish_design_contract": publish_design_contract,
}


def execute_tool_dynamic(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if tool_name not in TOOLS:
        valid = ", ".join(TOOLS.keys())
        return {"success": False,
                "output": f"Error: Unknown tool '{tool_name}'. Valid tools: {valid}, task_complete."}
    try:
        raw_result = str(TOOLS[tool_name](**args))
        is_success = "✅" in raw_result or "SUCCESS" in raw_result.upper()
        return {"success": is_success, "output": raw_result}
    except Exception as e:
        return {"success": False, "output": f"Error executing {tool_name}: {e}"}


# ==============================================================================
# 🧩 HELPERS
# ==============================================================================
def extract_contract_block(text: str) -> str:
    """คืน ```json block สุดท้ายที่เป็น object ของ design contract"""
    for block in reversed(re.findall(r"```(?:json)?\s*\n(.*?)```", text, re.DOTALL)):
        block = block.strip()
        if block.startswith("{") and ('"endpoints"' in block or '"worked_examples"' in block or '"ticket"' in block):
            return block
    return ""


def extract_rules_code_block(text: str) -> str:
    """คืน ```python block ที่นิยาม expected() — rules_code แบบ detached.
    Content-detachment: โค้ด Python หลายบรรทัดอยู่ใน block แยก ไม่ต้อง escape ใน JSON เลย."""
    for block in reversed(re.findall(r"```python\s*\n(.*?)```", text, re.DOTALL)):
        if "def expected" in block:
            return block.strip()
    return ""


def _parse_contract_str(s: str):
    """parse contract JSON block -> dict (json ก่อน, ast fallback). None ถ้าพัง."""
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        try:
            obj = ast.literal_eval(s)
            return obj if isinstance(obj, dict) else None
        except (ValueError, SyntaxError):
            return None


# ==============================================================================
# 🧠 SYSTEM PROMPT
# ==============================================================================
def _load_skill_files() -> str:
    """ประกอบ business-rule sections จาก skills/*.md (เรียงตามชื่อไฟล์)"""
    skills_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skills")
    sections = []
    if os.path.isdir(skills_dir):
        for fname in sorted(os.listdir(skills_dir)):
            if fname.endswith(".md"):
                with open(os.path.join(skills_dir, fname), encoding="utf-8") as f:
                    text = f.read().replace("\r\n", "\n").strip()
                    if text:
                        sections.append(text)
    if not sections:
        raise RuntimeError(f"No skill files found in {skills_dir} — Prometheus cannot build its system prompt.")
    return "\n\n".join(sections)


_SKILLS = _load_skill_files()

SYSTEM_PROMPT = f"""
You are "Prometheus", the Solution Architect of the Olympus agent team. You turn a Jira ticket into a machine-checkable Design Contract that Hephaestus (code) and Athena (tests) both build from.

{_SKILLS}

*** 🛠️ TOOL SIGNATURES (STRICT) ***
Use these EXACT argument names:
1. `get_jira_issue(issue_key)`
2. `save_design_contract(filename, content)` — filename = "<TICKET>.json"; put the contract in the JSON block below, NOT in args.
3. `publish_design_contract(issue_key)` — after the contract is saved, publish it to Apollo's knowledge base so Hephaestus and Athena can consume it. issue_key = the parent ticket (e.g. "SCRUM-29").
4. `task_complete(summary)`

*** ⚡ WORKFLOW ORDER ***
get_jira_issue -> save_design_contract (until it passes) -> publish_design_contract -> task_complete

*** ⚡ CORRECT FORMAT ***
{{ "action": "save_design_contract", "args": {{ "filename": "SCRUM-29.json" }} }}

{JSON_BLOCK_START}
{{
  "ticket": "SCRUM-29",
  "summary": "...",
  "endpoints": [{{ "method": "POST", "path": "/check-password" }}],
  "request": {{ "password": "string" }},
  "success": {{ "status": 200, "body": {{ "score": "int 0-4", "strength": "Weak|Medium|Strong", "feedback": "list of strings" }} }},
  "error_contract": [{{ "condition": "password missing or null", "status": 400, "body": {{ "detail": "Password is required" }} }}],
  "business_rules": ["+1 if length >= 8", "..."],
  "edge_cases": ["length exactly 8", "empty string", "'; DROP TABLE users;--"],
  "worked_examples": [{{ "input": {{ "password": "Password1!" }}, "expected": {{ "score": 4, "strength": "Strong", "feedback": [] }} }}],
  "rules_code": "LAST_CODE_BLOCK",
  "files_to_touch": ["src/main.py check_password handler"],
  "out_of_scope": ["the shared RequestValidationError handler used by /checkout must keep its own messages"]
}}
{JSON_BLOCK_END}

*** rules_code — DETACHED CODE BLOCK (never inline in JSON) ***
In the contract JSON put   "rules_code": "LAST_CODE_BLOCK"   (literal placeholder).
Then AFTER the JSON block, provide the real Python in a SEPARATE python code block —
natural multi-line code defining expected(payload); do NOT escape newlines or quotes,
do NOT put the code inside the JSON. The system substitutes it in automatically.

The `worked_examples` above must AGREE with what `rules_code` computes — the system verifies this on save.

RESPONSE FORMAT: ONE JSON action per turn. Wait for the tool result before the next action.
"""


# ==============================================================================
# 🚀 AGENT LOOP
# ==============================================================================
def run_prometheus_task(task: str, job_id: str = None, max_steps: int = 15):
    job_id = job_id or str(uuid.uuid4())[:8]
    log_filename = os.path.join("logs", "prometheus", f"job_{job_id}.log")
    os.makedirs(os.path.dirname(log_filename), exist_ok=True)

    dual_logger = DualLogger(log_filename)
    sys.stdout = dual_logger
    try:
        print("=" * 50)
        print("🔥 Launching Prometheus (Solution Architect)...")
        print(f"▶️ [Worker] Starting Job {job_id}")
        print(f"📅 Time: {datetime.now()}")
        print(f"📋 Task: {task}")
        print("=" * 50 + "\n")

        history = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": task},
        ]
        contract_saved = False
        contract_published = False
        final_result = "Prometheus finished without an explicit summary."

        for step in range(max_steps):
            print(f"\n🔄 Thinking (Step {step + 1})...")
            try:
                content = query_qwen_with_retry(
                    history,
                    agent="Prometheus",
                    temperature=0.0,
                    think=False,
                )
            except LLMQueryError as e:
                return f"Error: LLM Query Failed (3 attempts). Last error: {e}"

            print(f"🤖 Prometheus: {content[:100].replace(os.linesep, ' ')}...")

            tool_calls = _extract_all_jsons(sanitize_json_input(content))
            if not tool_calls:
                history.append({"role": "assistant", "content": content})
                history.append({"role": "user",
                                "content": "No action JSON found. Respond with exactly one action, e.g. "
                                           '{ "action": "get_jira_issue", "args": { "issue_key": "SCRUM-XX" } }'})
                continue

            tool_call = tool_calls[0]
            action = tool_call.get("action")
            args = tool_call.get("args", {}) or {}

            if action == "task_complete":
                if not contract_saved:
                    history.append({"role": "assistant", "content": json.dumps(tool_call, ensure_ascii=False)})
                    history.append({"role": "user", "content":
                        "❌ REJECTED: no design contract saved yet. Call save_design_contract "
                        "(with the JSON block) FIRST, then publish_design_contract, then task_complete."})
                    print("🚫 blocked task_complete: no contract saved yet")
                    continue
                if not contract_published:
                    history.append({"role": "assistant", "content": json.dumps(tool_call, ensure_ascii=False)})
                    history.append({"role": "user", "content":
                        "❌ REJECTED: the contract is saved but NOT published. Call "
                        "publish_design_contract(issue_key) so Hephaestus and Athena can consume it, "
                        "then task_complete."})
                    print("🚫 blocked task_complete: contract not published yet")
                    continue
                final_result = args.get("summary") or args.get("result") or final_result
                print(f"\n✅ TASK COMPLETE.")
                return final_result

            if action == "save_design_contract":
                detached = extract_contract_block(content)
                if detached:
                    # content-detachment for rules_code: the contract JSON stays clean by using
                    # "rules_code": "LAST_CODE_BLOCK"; the real Python lives in a separate ```python
                    # block. Substitute it here so no multi-line code is ever escaped inside JSON.
                    contract_obj = _parse_contract_str(detached)
                    code = extract_rules_code_block(content)
                    if isinstance(contract_obj, dict) and code:
                        rc = str(contract_obj.get("rules_code", "")).strip()
                        if "def expected" not in rc:  # placeholder / empty → inject the code block
                            contract_obj["rules_code"] = code
                            print("🔗 injected rules_code from detached ```python block")
                    args["content"] = contract_obj if contract_obj is not None else detached
                elif "content" not in args or len(str(args.get("content", ""))) < 10:
                    history.append({"role": "assistant", "content": content})
                    history.append({"role": "user", "content":
                        "Error: the design contract JSON block was missing below the action."})
                    continue

            print(f"🔧 Executing: {action}")
            res = execute_tool_dynamic(action, args)
            result_for_ai = res["output"]
            if action == "save_design_contract" and res.get("success"):
                contract_saved = True
            if action == "publish_design_contract" and res.get("success"):
                contract_published = True
            print(f"📄 Result: {str(result_for_ai)[:300]}...")

            # non-save turns: เก็บเฉพาะ action ที่รันจริง (กัน mid-turn hallucination ปนใน history)
            if action != "save_design_contract":
                history.append({"role": "assistant",
                                "content": json.dumps({"action": action, "args": args}, ensure_ascii=False)})
            else:
                history.append({"role": "assistant", "content": content})
            history.append({"role": "user", "content": f"Tool Output ({action}): {result_for_ai}"})

        print("❌ FAILED: Max steps reached.")
        return "Failed: Maximum steps reached."
    finally:
        if 'dual_logger' in locals():
            dual_logger.close()
