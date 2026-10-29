# -*- coding: utf-8 -*-
"""SCRUM-64: การเคลียร์ scratchpad tmp/ ต้องไม่ลบไฟล์ที่ repo track ไว้

เคสจริง (SCRUM-37 รอบ 11-12): git_setup_workspace ทำ rmtree ทั้ง tmp/ ทุกครั้ง — payment มี
tmp/specs.md ที่ SCRUM-29 commit ไว้ ทำให้ทุกรอบมี "deleted file" ติดมาใน diff โดยที่ agent
ไม่ได้แตะเลย แล้ว gate 3 ปฏิเสธงานที่ถูกต้องด้วยเหตุ "ลบไฟล์นอกขอบเขตการ์ด" สองรอบติด
"""
import os
import subprocess
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


def git(*args, cwd):
    return subprocess.run(["git"] + list(args), cwd=cwd, capture_output=True, text=True)


# repo ปลอมที่มี tmp/specs.md ถูก track ไว้ (เหมือน payment)
ws = tempfile.mkdtemp(prefix="tmp_scratch_")
git("init", "-q", cwd=ws)
git("config", "user.email", "e@x", cwd=ws)
git("config", "user.name", "n", cwd=ws)
os.makedirs(os.path.join(ws, "tmp"))
with open(os.path.join(ws, "tmp", "specs.md"), "w", encoding="utf-8") as f:
    f.write("# spec from an earlier card\n")
git("add", "-A", cwd=ws)
git("commit", "-qm", "seed", cwd=ws)

# ของที่ agent ทิ้งไว้รอบก่อน (untracked)
with open(os.path.join(ws, "tmp", "scratch.py"), "w", encoding="utf-8") as f:
    f.write("print('leftover')\n")
os.makedirs(os.path.join(ws, "tmp", "junk"))
with open(os.path.join(ws, "tmp", "junk", "a.txt"), "w", encoding="utf-8") as f:
    f.write("x")

# รันขั้นตอนเคลียร์แบบเดียวกับ git_setup_workspace
from core.tools.cmd_ops import run_command

run_command("git clean -fdx tmp", cwd=ws, timeout=60)

print("== ไฟล์ที่ track ไว้ต้องรอด ==")
check("tracked tmp/specs.md survives", os.path.isfile(os.path.join(ws, "tmp", "specs.md")))
status = git("status", "--porcelain", cwd=ws).stdout
check("no deletion shows up in git status", " D " not in status and "D " not in status)

print("== ของที่ agent ทิ้งไว้ต้องถูกเก็บกวาด ==")
check("untracked scratch file removed", not os.path.exists(os.path.join(ws, "tmp", "scratch.py")))
check("untracked scratch dir removed", not os.path.exists(os.path.join(ws, "tmp", "junk")))

print("== tmp/ ยังอยู่ให้ใช้งานต่อ ==")
check("tmp dir still exists", os.path.isdir(os.path.join(ws, "tmp")))

print("== โค้ดจริงเลิกใช้ rmtree กับ tmp แล้ว ==")
src = open(os.path.join(ROOT, "core", "tools", "git_ops.py"), encoding="utf-8").read()
check("git_setup_workspace no longer rmtree's tmp", "shutil.rmtree(tmp_dir)" not in src)
check("...it cleans untracked only", "git clean -fdx tmp" in src)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
