r"""No-LLM gate: ไฟล์ในรีโปห้ามอ้างถึง "รากของรีโป" ด้วย path ตายตัว

**ทำไม (29 ต.ค. 2026)** `evals/` 30 ไฟล์เขียน `sys.path.insert(0, r"D:...Olympus-Agents")`
และ 7 ไฟล์ในนั้นยัง `open()` ซอร์สของรีโปด้วย path เต็มอีกชั้น ผลคือเวลารันจาก **worktree**
มัน import และอ่านโค้ดของ main checkout ไม่ใช่โค้ดที่กำลังแก้ — ด่านเขียวโดยไม่เคยเห็นของจริง
ซึ่งแย่กว่าด่านแดง เพราะมันบอกว่า "ตรวจแล้ว" ดู [[feedback-green-is-not-evidence]]

ด่านนี้ไม่ได้เทียบกับสตริงที่เคยผิด (`D:\Project\Olympus-Agents`) แต่หา **รูปแบบ** ของ
path เต็มที่ชี้มาที่รีโปนี้ ไม่ว่าจะไดรฟ์อะไร สแลชทางไหน หรือเป็น path ของ worktree
— ด่านที่จำได้แค่หน้าตาของความผิดครั้งก่อนจะตาบอดครั้งต่อไป
ดู [[feedback-detector-must-outsee-parser]]

path ของ "ที่อื่น" (เช่น `D:/qa/tests/X.robot` ที่เป็นข้อมูลทดสอบ, `AGENT_WORKSPACE`,
`D:\WorkSpace\...`) ไม่เข้าข่าย — ด่านนี้ห่วงแค่การอ้างรากของตัวเอง

    python evals/test_no_absolute_repo_path.py
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_DIRNAME = "olympus-agents"

# path เต็มที่ลงท้ายด้วยชื่อโฟลเดอร์รีโป: <drive>:<sep>...<sep>Olympus-Agents
B = chr(92)   # แบ็กสแลช สร้างไม่พิมพ์ — ชั้น escape ของ shell/heredoc กินมันหายมาแล้วสองรอบ
ABS_REPO_RE = re.compile("[A-Za-z]:[" + B + B + "/][^" + chr(34) + chr(39) + "]*?"
                         + REPO_DIRNAME, re.IGNORECASE)

SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", ".claude", "logs"}
# ไฟล์นี้เองต้องพูดถึงรูปแบบที่มันห้าม จึงยกเว้นตัวเอง (ชื่อเดียว ไม่ใช่ allowlist ที่โตได้)
SELF = os.path.basename(os.path.abspath(__file__))

failures = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        failures.append(name)
        if detail:
            print("       " + detail)


def py_files():
    for base, dirs, names in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for n in names:
            if n.endswith(".py") and n != SELF:
                yield os.path.join(base, n)


print("== ไม่มีไฟล์ไหนอ้างรากของรีโปด้วย path ตายตัว ==")
hits = []
scanned = 0
for path in py_files():
    scanned += 1
    try:
        src = open(path, encoding="utf-8").read()
    except (OSError, UnicodeDecodeError) as e:
        hits.append("%s: อ่านไม่ได้ (%s)" % (os.path.relpath(path, ROOT), e))
        continue
    for i, line in enumerate(src.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        m = ABS_REPO_RE.search(line)
        if m:
            hits.append("%s:%d  %s" % (os.path.relpath(path, ROOT), i, m.group(0)))

check("ตัวจับยังเดินถึงไฟล์จริง (ไม่ได้กวาดความว่าง)", scanned >= 40,
      "สแกนได้ %d ไฟล์ — น่าจะเดินผิดราก ไม่ใช่รีโปว่าง" % scanned)
check("ไม่มี path ตายตัวชี้รากของรีโป", not hits,
      ("เจอ %d จุด — ใช้ os.path.dirname(os.path.dirname(os.path.abspath(__file__))) "
       "แทน:\n       " % len(hits)) + "\n       ".join(hits[:12]))

print("\n== ตัวจับต้องเห็นรูปแบบ ไม่ใช่จำสตริงที่เคยผิด ==")
for sample in (
    'sys.path.insert(0, r"D:' + B + 'Project' + B + 'Olympus-Agents")',
    'open("D:/Project/Olympus-Agents/core/config.py")',
    'ROOT = r"C:' + B + 'src' + B + 'olympus-agents"',
    'p = r"D:' + B + 'Project' + B + 'Olympus-Agents' + B + '.claude' + B + 'worktrees' + B + 'x"',
):
    check("จับได้: " + sample[:56], bool(ABS_REPO_RE.search(sample)))

print("\n== และต้องไม่ฟ้อง path ของที่อื่น ==")
for sample in (
    'open(r"D:' + B + 'qa' + B + 'tests' + B + 'ZZREF-9.robot")',
    'ws = r"D:' + B + 'WorkSpace' + B + 'PLRS-scaffold"',
    'url = "https://api.deepseek.com/v1"',
    'os.path.join(ROOT, "core", "config.py")',
):
    check("ปล่อยผ่าน: " + sample[:56], not ABS_REPO_RE.search(sample))

print()
if failures:
    print("%d ข้อไม่ผ่าน: %s" % (len(failures), failures))
    sys.exit(1)
print("all checks passed")
