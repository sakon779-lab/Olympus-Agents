import os
import re
import time
import logging
from core.config import settings

# Setup Logger
logger = logging.getLogger("FileOps")


def _get_safe_path(file_path: str) -> str:
    """
    Ensure path is within AGENT_WORKSPACE
    """
    # 1. ดึงค่า Workspace ปัจจุบัน (ซึ่งเปลี่ยนไปตาม Agent Identity)
    base_dir = settings.AGENT_WORKSPACE

    # 2. แปลงเป็น Absolute Path เพื่อความชัวร์
    safe_base = os.path.abspath(base_dir)
    full_path = os.path.abspath(os.path.join(base_dir, file_path))

    # 3. Debug Print (จะโชว์ใน Console)
    # print(f"[DEBUG] FileOps Target: {full_path} (Base: {safe_base})")

    # 4. Security Check: ป้องกันการเขียนไฟล์นอก Workspace
    if not full_path.startswith(safe_base):
        raise ValueError(f"❌ Access Denied: Path '{file_path}' attempts to escape sandbox ({safe_base}).")

    return full_path


def read_file(file_path: str) -> str:
    try:
        full_path = _get_safe_path(file_path)
    except Exception as e:
        return f"❌ Error reading file: {e}"
    # ⏳ POST-CHECKOUT VISIBILITY RETRY (Windows): a file just materialized by a `git checkout`
    # in a CHILD process (git_setup_workspace) can intermittently stat as MISSING in the parent
    # (agent) process for a brief window — directory-metadata sync / AV scan of freshly-written
    # files. A separate process sees it fine, but the agent reading right after setup got a false
    # "not found" — which repeatedly tripped Artemis's NO-CSV guard and blocked it on a CSV that
    # was actually present. Retry the existence+open probe briefly before declaring it absent.
    # A genuinely-missing file simply exhausts the (short) retries and still reports not-found.
    last_err = None
    for _ in range(10):
        try:
            if os.path.exists(full_path):
                with open(full_path, "r", encoding="utf-8") as f:
                    return f.read()
        except Exception as e:
            last_err = e
        time.sleep(0.3)
    if last_err is not None:
        return f"❌ Error reading file: {last_err}"
    return f"❌ Error: File not found at {full_path}"


def _python_write_guard(full_path: str, new_content: str, old_content) -> str:
    """Deterministic pre-write gate for .py files. Returns an error string (write must be refused)
    or None (write may proceed).

    (A) SYNTAX: reject content that doesn't parse — a broken file otherwise sits on disk until
        pytest fails 2-3 steps later (exit 4 collection error), burning a whole diagnose loop per
        mistake (PLRS-5 main.py, PLRS-13 integrations.py). Rejecting at write time turns that into
        immediate, precise feedback.
    (B) PRESERVATION: when overwriting a previously-VALID file, reject a write that silently DROPS
        existing top-level defs/classes/assignments or include_router lines — whole-file rewrites
        are how a new feature deletes an old one (the additive rule, machine-enforced). If the old
        file no longer parses, a full rewrite IS the fix — only check (A).
    """
    if not full_path.lower().endswith(".py"):
        return None
    import ast
    name = os.path.basename(full_path)
    try:
        new_tree = ast.parse(new_content)
    except SyntaxError as e:
        bad_line = ""
        if e.lineno and new_content:
            lines = new_content.splitlines()
            if 0 < e.lineno <= len(lines):
                bad_line = f"\n    line {e.lineno}: {lines[e.lineno - 1].strip()[:120]}"
        return (f"❌ REJECTED — the new {name} does not parse: {e.msg} (line {e.lineno}).{bad_line}\n"
                f"The file was NOT changed. Fix the syntax and resend the FULL corrected file.")

    if old_content is None:
        return None
    try:
        old_tree = ast.parse(old_content)
    except SyntaxError:
        return None  # old file already broken → allow the full rewrite that fixes it

    def top_symbols(tree):
        names = set()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        names.add(t.id)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names.add(node.target.id)
        return names

    lost = top_symbols(old_tree) - top_symbols(new_tree)
    router_re = re.compile(r"include_router\(\s*([A-Za-z_][\w.]*)")
    lost_routers = set(router_re.findall(old_content)) - set(router_re.findall(new_content))
    if lost or lost_routers:
        parts = []
        if lost:
            parts.append(f"top-level defs/classes/assignments removed: {sorted(lost)}")
        if lost_routers:
            parts.append(f"include_router registrations removed: {sorted(lost_routers)}")
        return (f"❌ REJECTED — this write would DELETE existing code from {name}: "
                f"{'; '.join(parts)}.\nThe file was NOT changed. Changes must be ADDITIVE. "
                f"Do ONE of these instead:\n"
                f"  (a) EASIEST — call append_file with ONLY your NEW code (the new endpoint/function): "
                f"it adds at the end of the file and cannot delete anything.\n"
                f"  (b) call read_file first, then resend the FULL file = the existing code UNCHANGED "
                f"plus your addition.\n"
                f"Do NOT resend a partial file with write_file again — it will be rejected every time.")
    return None


def write_file(file_path: str, content: str) -> str:
    try:
        full_path = _get_safe_path(file_path)

        old_content = None
        if os.path.exists(full_path):
            with open(full_path, "r", encoding="utf-8") as f:
                old_content = f.read()
        guard_error = _python_write_guard(full_path, content, old_content)
        if guard_error:
            return guard_error

        # สร้าง Folder ถ้ายังไม่มี
        os.makedirs(os.path.dirname(full_path), exist_ok=True)

        with open(full_path, "w", encoding="utf-8") as f:
            f.write(content)

        logger.info(f"💾 File Written to: {full_path}")
        return f"✅ File Written: {full_path}"
    except Exception as e:
        return f"❌ Error writing file: {e}"


def append_file(file_path: str, content: str) -> str:
    try:
        full_path = _get_safe_path(file_path)
        if not os.path.exists(full_path):
            return f"❌ Error: File {file_path} does not exist. Use write_file to create it."

        # อ่านก่อนเพื่อให้แน่ใจว่ามี newline ตอนจบ
        with open(full_path, "r", encoding="utf-8") as f:
            existing_content = f.read()

        prefix = "\n" if not existing_content.endswith("\n") else ""

        combined = existing_content + prefix + content
        guard_error = _python_write_guard(full_path, combined, existing_content)
        if guard_error:
            return guard_error

        with open(full_path, "a", encoding="utf-8") as f:
            f.write(prefix + content)

        return f"✅ Appended to {file_path}"
    except Exception as e:
        return f"❌ Error appending: {e}"


def edit_file(file_path: str, target_text: str, replacement_text: str) -> str:
    """
    Replace specific text in a file with new text.
    Safe: Will fail if target_text is not found or is ambiguous.
    """
    try:
        full_path = _get_safe_path(file_path)  # ใช้ฟังก์ชันเดิมที่คุณมีเพื่อ validate path

        if not os.path.exists(full_path):
            return f"❌ Error: File not found: {file_path}"

        with open(full_path, "r", encoding="utf-8") as f:
            content = f.read()

        # 🛡️ SAFETY CHECKS
        if target_text not in content:
            return "❌ Error: 'target_text' not found in file. Please Read file first and ensure EXACT match."

        if content.count(target_text) > 1:
            return "❌ Error: 'target_text' is ambiguous (found multiple times). Include more context lines."

        # ✅ EXECUTE REPLACEMENT
        new_content = content.replace(target_text, replacement_text)

        guard_error = _python_write_guard(full_path, new_content, content)
        if guard_error:
            return guard_error

        with open(full_path, "w", encoding="utf-8") as f:
            f.write(new_content)

        logger.info(f"✏️ File Edited: {full_path}")
        return f"✅ File edited successfully: {file_path}"

    except Exception as e:
        return f"❌ Error editing file: {e}"

def list_files(directory: str = ".") -> str:
    try:
        target_dir = _get_safe_path(directory)
        files = []

        if not os.path.exists(target_dir):
            return "📂 Directory is empty or does not exist."

        for root, _, filenames in os.walk(target_dir):
            if ".git" in root or "__pycache__" in root: continue
            for filename in filenames:
                rel_path = os.path.relpath(os.path.join(root, filename), settings.AGENT_WORKSPACE)
                files.append(rel_path)

        if not files: return "📂 No files found in workspace."
        return "\n".join(files[:100])
    except Exception as e:
        return f"❌ Error listing files: {e}"