"""No-LLM gate: `.env` อยู่ที่ไหน — มีที่เดียวที่รู้ (core.config.ENV_FILE)

**ทำไม (29 ต.ค. 2026)** มี **10 จุด** ในรีโปที่ต่างคนต่างคำนวณที่อยู่ของ `.env` เอง
(`core/config.py` 2 จุด · `knowledge_base/config.py` · MCP server 7 ตัว · `a2a/gateway.py`
· `run_engine.py` ที่ **เขียน** ไฟล์นี้ตอนสลับโหมด gate 3) ทุกจุดคิดว่า "ข้างๆ โค้ดที่ฉันอยู่"
ซึ่งผิดใน git worktree เพราะ `.env` เป็น gitignore จึงไม่ถูก track ตามไป

ที่เจอจริง: worktree นี้ถือ `.env` ของ **21 ก.ค.** (1.8KB — RunPod pod ที่ตายแล้ว,
`MODEL_NAME=qwen2.5:72b`, ไม่มี DeepSeek key) ขณะที่ checkout หลักเป็นของ 21 ต.ค. (18KB)
และมันเงียบอยู่ได้เพราะ eval 30 ไฟล์ hardcode path ของ checkout หลักไว้ — ด่านจึงไปอ่าน
config ตัวที่ถูก แล้วรายงานว่าปกติ ทั้งที่โค้ดที่กำลังแก้อ่านตัวที่ผิด
[[feedback-green-is-not-evidence]] · [[feedback-second-list-drift]]

ด่านนี้ไม่ถือ allowlist ของ path (นั่นก็คือลิสต์ที่สองอีกใบ) แต่บังคับ **invariant**:
ไฟล์ไหนแตะ `.env` ต้องอ้าง `ENV_FILE` ด้วย — จะอ่าน จะเขียน จะมี fallback ก็ได้
แต่ต้องผ่านตัวที่รู้คำตอบก่อน

    python evals/test_env_file_single_source.py
"""
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.config import ENV_FILE, _resolve_env_file  # noqa: E402
from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", ".claude", "logs"}
SELF = os.path.basename(os.path.abspath(__file__))

QUOTES = chr(34) + chr(39)
SEP = chr(92) + chr(92) + "/"        # ตัวคั่น path ในคลาสอักขระ: \ หรือ /
_ENV_LITERAL = re.compile("[" + QUOTES + "](?:[^" + QUOTES + "]*[" + SEP + "])?"
                          + "[.]env[" + QUOTES + "]")

def touches_env(line):
    """บรรทัดนี้แตะตัวไฟล์ .env จริงๆ มั้ย — ตัวที่เทสด้านล่างคือตัวนี้ตัวเดียวกับ
    ที่ใช้กวาดจริง ไม่ใช่สำเนาของเงื่อนไข"""
    if line.lstrip().startswith("#") or ".env.example" in line:
        return False
    return bool(_ENV_LITERAL.search(line))

failures = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        failures.append(name)
        if detail:
            print("       " + detail)


print("== ทุกไฟล์ที่แตะ .env ต้องผ่าน ENV_FILE ==")
offenders = []
scanned = 0
for base, dirs, names in os.walk(ROOT):
    dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
    for n in names:
        if not n.endswith(".py") or n == SELF:
            continue
        path = os.path.join(base, n)
        scanned += 1
        try:
            src = open(path, encoding="utf-8").read()
        except (OSError, UnicodeDecodeError):
            continue
        lines = [l for l in src.splitlines() if touches_env(l)]
        if lines and "ENV_FILE" not in src:
            offenders.append("%s: %s" % (os.path.relpath(path, ROOT), lines[0].strip()[:70]))

check("ตัวจับเดินถึงไฟล์จริง", scanned >= 40, "สแกน %d ไฟล์" % scanned)
check("ไม่มีไฟล์ไหนคำนวณที่อยู่ของ .env เอง", not offenders,
      ("เจอ %d ไฟล์ — import core.config.ENV_FILE แทน:\n       " % len(offenders))
      + "\n       ".join(offenders[:10]))

print("\n== ตัวจับต้องเห็นของจริงและไม่ฟ้องของผิดตัว ==")
for sample in ('os.path.join(ROOT, ".env")',
               'load_dotenv("/app/.env")',
               'env_file = os.path.join(BASE_DIR, ".env")'):
    check("จับ: " + sample[:48], touches_env(sample))

for sample in ('open(".env.example")',
               'os.getenv("OLYMPUS_ENV_FILE")',
               '# env_path = os.path.join(ROOT, ".env")',
               'env_file = ENV_FILE',
               # ข้อความให้คนอ่าน ไม่ใช่ path — false positive ที่ core/llm_client.py
               'raise RuntimeError("set LLM_API_KEY in .env")'):
    check("ปล่อย: " + sample[:48], not touches_env(sample))

print("\n== ตัวแก้ทำงานถูกจริง (ไม่ใช่แค่มีโค้ดอยู่) ==")
plain = tempfile.mkdtemp()
os.mkdir(os.path.join(plain, ".git"))                      # checkout ปกติ: .git เป็นโฟลเดอร์
open(os.path.join(plain, ".env"), "w").close()
check("checkout ปกติ -> .env ข้างตัวเอง (พฤติกรรมเดิมไม่เปลี่ยน)",
      _resolve_env_file(plain) == os.path.join(plain, ".env"))

main = tempfile.mkdtemp()
open(os.path.join(main, ".env"), "w", encoding="utf-8").write("MODEL_NAME=real")
wt = tempfile.mkdtemp()
open(os.path.join(wt, ".env"), "w", encoding="utf-8").write("MODEL_NAME=stale")
gitdir = os.path.join(main, ".git", "worktrees", "w1")
os.makedirs(gitdir)
open(os.path.join(wt, ".git"), "w", encoding="utf-8").write("gitdir: " + gitdir + "\n")
check("worktree -> .env ของ checkout หลัก (ไม่ใช่สำเนาเก่าข้างตัว)",
      _resolve_env_file(wt) == os.path.join(main, ".env"),
      _resolve_env_file(wt))

os.remove(os.path.join(main, ".env"))
check("checkout หลักไม่มี .env -> ถอยมาใช้ของตัวเอง ไม่ใช่ path ที่ไม่มีไฟล์",
      _resolve_env_file(wt) == os.path.join(wt, ".env"))

os.environ["OLYMPUS_ENV_FILE"] = os.path.join(wt, "custom.env")
try:
    check("OLYMPUS_ENV_FILE ทับได้ (เผื่อ worktree ที่ตั้งใจใช้ config ตัวเอง)",
          _resolve_env_file(wt) == os.path.join(wt, "custom.env"))
finally:
    del os.environ["OLYMPUS_ENV_FILE"]

print("\n== และของจริงที่กำลังรันอยู่ ==")
check("ENV_FILE ชี้ไฟล์ที่มีอยู่จริง", os.path.isfile(ENV_FILE), ENV_FILE)
print("       ENV_FILE = " + ENV_FILE)

print()
if failures:
    print("%d ข้อไม่ผ่าน: %s" % (len(failures), failures))
    sys.exit(1)
print("all checks passed")
