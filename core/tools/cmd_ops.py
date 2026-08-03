import re
import subprocess
import os
import logging
from core.config import settings

# Setup Logger
logger = logging.getLogger("CmdOps")

# 🛡️ SHELL FILE-WRITE BYPASS GUARD — file content must be authored through write_file /
# edit_file / append_file, where guards A-F and robot --dryrun run. gemma4 discovered the
# hole: after write_file rejections it switched to `echo ... > file` / sed and shipped
# unchecked code. Redirections to the null device stay allowed (harmless).
_NULL_TARGETS = {"/dev/null", "nul", "nul:"}
_REDIRECT_RE = re.compile(r"(?<![0-9<>&])\d?>>?\s*([^\s&|;]+)")
_WRITE_TOOL_RE = re.compile(
    r"\btee\b|\bsed\b[^|;&]*\s-[a-zA-Z]*i|\bperl\b[^|;&]*\s-[a-zA-Z]*i|<<\s*['\"]?\w+", re.I)


def _shell_write_guard(command: str):
    """Return a rejection string when the command writes files via the shell, else None."""
    for m in _REDIRECT_RE.finditer(command):
        target = m.group(1).strip("'\"").lower()
        if target not in _NULL_TARGETS:
            break
    else:
        m = _WRITE_TOOL_RE.search(command)
        if m is None:
            return None
    return ("❌ Command Rejected: writing files through the shell (>, >>, tee, sed -i, "
            "heredoc) is NOT allowed — it bypasses every code-quality gate. Use write_file / "
            "edit_file / append_file for file content; they validate your code and tell you "
            "exactly what to fix if it is rejected.")


def run_command(command: str, cwd: str = None, timeout: int = 300) -> str:
    """
    รันคำสั่ง Shell แบบปลอดภัย (Safe & Smart Execution)
    - Auto-load .venv
    - Prevent Hanging (Timeout + No Input)
    - Fix Encoding (UTF-8)
    """
    # 1. ถ้าไม่ส่ง cwd มา ให้ใช้ Workspace ของ Agent เป็นหลัก
    if not cwd:
        cwd = settings.AGENT_WORKSPACE

    # Security Check (Basic)
    forbidden = ["rm -rf /", "format c:"]
    if any(f in command.lower() for f in forbidden):
        return "❌ Error: Command not allowed."

    guard = _shell_write_guard(command)
    if guard:
        return guard

    # เช็คว่า Folder มีอยู่จริงไหม
    if not os.path.exists(cwd):
        return f"❌ Error: Directory not found: {cwd}"

    logger.info(f"⚡ Executing: {command} (in {cwd})")

    try:
        # 2. เตรียม Environment (สูตรแก้ค้าง + ภาษาไทย)
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"  # บังคับ UTF-8
        env["PIP_NO_INPUT"] = "1"  # ห้าม pip ถาม

        # เพิ่ม PYTHONPATH ให้ Python ใน Sandbox มองเห็น module
        env["PYTHONPATH"] = cwd + os.pathsep + env.get("PYTHONPATH", "")

        # =========================================================
        # 🛡️ VENV AUTO-LOADER (พระเอกขี่ม้าขาว)
        # =========================================================
        venv_path = os.path.join(cwd, ".venv")

        if os.path.exists(venv_path):
            if os.name == 'nt':  # Windows
                venv_scripts = os.path.join(venv_path, "Scripts")
            else:  # Linux/Mac
                venv_scripts = os.path.join(venv_path, "bin")

            # ยัดเข้า PATH เป็นลำดับแรก (บังคับใช้ venv)
            if os.path.exists(venv_scripts):
                env["PATH"] = venv_scripts + os.pathsep + env.get("PATH", "")
                env["VIRTUAL_ENV"] = venv_path
                # logger.info(f"🔌 Auto-activated venv: {venv_path}")
        # =========================================================

        # PYTHONIOENCODING must be a PLAIN encoding name: the Claude Code shell exports
        # "utf-8:surrogateescape", and Robot Framework's console_encode passes the whole
        # string to codecs.lookup → LookupError that replaces the REAL error message
        # (PLRS-83). Force the plain form for every child process, whoever launched us.
        env["PYTHONIOENCODING"] = "utf-8"

        # 3. รันคำสั่งจริง
        result = subprocess.run(
            command,
            shell=True,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding='utf-8',  # ✅ สำคัญมากสำหรับ Windows
            errors='replace',  # ✅ กันโปรแกรมพังเพราะ Emoji/ภาษาไทย
            env=env,  # ✅ ใช้ Env ที่ปรุงรสแล้ว
            input="",  # ✅ กันค้าง (Input Blocking)
            timeout=timeout  # ✅ กันค้าง (Timeout)
        )

        # ✅ รวม Output ทั้งหมด (stdout + stderr)
        full_output = f"{result.stdout}\n{result.stderr}".strip()

        # กรณีสำเร็จ (Exit Code 0)
        if result.returncode == 0:
            return full_output if full_output else "✅ Command executed successfully (No output)."

        # กรณี Test Failed (Exit Code 1) -> เรายังต้องการดู Output!
        # กรณี Error อื่นๆ -> เราก็ยังต้องการดู Output อยู่ดี!
        error_msg = (
            f"⚠️ Command finished with Exit Code {result.returncode}:\n"
            f"----------------------------------------\n"
            f"{full_output}\n"  # <--- ไฮไลท์: ส่ง Output กลับไปให้ Agent อ่านด้วย
            f"----------------------------------------"
        )
        logger.warning(f"Cmd Failed: {command}")
        return error_msg

    except subprocess.TimeoutExpired:
        return f"❌ Error: Command timed out after {timeout} seconds."
    except Exception as e:
        return f"❌ Execution Error: {str(e)}"