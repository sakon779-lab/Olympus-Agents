"""No-LLM eval: CLI ที่พิมพ์ไทย/emoji ออก stdout ต้องบังคับ utf-8 ก่อน ไม่งั้นมันตายเงียบๆ

ที่มา (23 ต.ค. 2026): `commit_claim` ตายบน console cp1252 **ที่ตัว ⚠️ เอง** — บรรทัดของ commit ที่
โดนจับจึงไม่เคยถูกพิมพ์ แล้ว interpreter ออกด้วย exit 1 ซึ่งหน้าตาเหมือน "ตรวจแล้วเจอของผิด"
เป๊ะๆ ผลคืออ่านผลผิดไปหนึ่งรอบเต็ม และเกือบไปรื้อด่านที่ไม่ได้พัง

จุดสำคัญคือ **stdout เท่านั้นที่ร้าย** — stderr ของ CPython ใช้ errors="backslashreplace" อยู่แล้ว
จึงได้แค่ตัวอักษรเพี้ยน (นั่นคือเหตุผลที่ `[Network] Ready —` ของ network_fix รอดมาตลอด)
ส่วน `logging` จับ UnicodeEncodeError เองแล้วพิมพ์ "--- Logging error ---" ไม่ถึงตาย
เครื่องมือที่ใช้ `print()` ล้วนๆ จึงเป็นกลุ่มเดียวที่ตายจริง และด่านนี้ตรวจกลุ่มนั้น

**ทำไมของเดิมส่วนใหญ่ไม่เคยพัง และทำไมนั่นไม่ใช่เหตุผลที่จะไม่ต้องมีด่านนี้**
`core/llm_client.py` เรียก `sys.stdout.reconfigure(encoding='utf-8')` ตอน import (เว้นเมื่อมี
env `OLYMPUS_MCP_SERVER`) — คอมเมนต์ของมันเขียนไว้เองว่า "สคริปต์ครึ่ง repo พึ่ง side effect นี้อยู่"
สคริปต์ที่ import agent หรือ llm_client จึงได้ utf-8 แถมมาฟรี **โดยไม่รู้ตัว** วัดแล้วจริง:
`run_hephaestus.py` บน cp1252 ก่อนแก้ก็ออก exit 0 พิมพ์ emoji ได้ปกติ

แต่เส้นนั้นเชื่อถือไม่ได้สองทาง — มันหายไปเมื่อ `OLYMPUS_MCP_SERVER` ถูกตั้ง (ซึ่งตั้งใจให้หาย
เพราะ MCP ต้องการ stdio สะอาด) และมันไม่เคยไปถึงเครื่องมือที่ตั้งใจ import น้อยๆ อย่าง
`commit_claim` ที่มีแค่ re/subprocess/sys — นั่นคือตัวที่ตายจริง การเรียก helper ตรงๆ
จึงเป็นการเลิกฝากความถูกต้องของ console ไว้กับผลข้างเคียงของการ import ไลบรารี LLM

ด่านนี้เป็น **ด่านโครงสร้าง** ไม่ใช่ตัวอย่างรายไฟล์ เพราะ CLI ตัวถัดไปที่ใครเขียนเพิ่มเดือนหน้า
จะพลาดข้อเดียวกันถ้าไม่มีอะไรคอยถาม — ตระกูลเดียวกับ "รายการที่สองที่ไม่ตามรายการแรก"

    python evals/test_cli_utf8.py
"""
import os
import pathlib
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

ROOT = pathlib.Path(__file__).resolve().parent.parent

# ไม่เขียนช่วงตัวอักษรเอง — ถาม cp1252 ตรงๆ ว่าเขียนได้มั้ย
# (ร่างแรกเขียนช่วงเองแล้วใส่ em dash ลงไปด้วย ซึ่ง cp1252 เขียนได้สบาย (0x97) จึงไปจับไฟล์ที่ไม่ได้ผิด
#  6 ไฟล์ — ตระกูลเดียวกับ [[feedback-detector-must-outsee-parser]] คือตัวตรวจถือรายการของตัวเอง
#  ที่ไม่ตรงกับของจริงที่มันอ้างว่าตรวจ)
def unencodable(text):
    try:
        text.encode("cp1252")
        return False
    except UnicodeEncodeError:
        return True
# ยอมรับทั้งสองสำนวน: helper กลาง หรือ idiom เดิมที่ eval 30 ตัวใช้อยู่
GUARDED = re.compile(r"force_utf8_output\(\)|reconfigure\(encoding")

failures = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'} {name}")
    if not ok:
        failures.append(name)
        if detail:
            print(f"       {detail}")


def stdout_prints(text):
    """บรรทัดที่ขึ้นต้น print() ซึ่งมีตัวอักษรนอก cp1252 และไม่ได้ส่งออก stderr

    อ่านเป็น **คำสั่ง** ไม่ใช่บรรทัด — เก็บต่อไปจนวงเล็บปิดครบ เพราะ `file=sys.stderr` มักอยู่
    บรรทัดท้ายของ print ที่ยาวหลายบรรทัด ของเดิมดูบรรทัดเดียวจึงชี้ผิดที่: มันฟ้อง print ที่ออก
    stderr (บรรทัดแรก) แทนตัวที่ออก stdout จริง (อีกบรรทัด) — ไฟล์นั้นขาดด่านจริงก็จริง แต่
    คนอ่านถูกส่งไปผิดบรรทัด ซึ่งเป็นตระกูลเดียวกับ [[feedback-detector-must-outsee-parser]]:
    ตัวตรวจที่อ่านโค้ดคนละหน่วยกับที่โค้ดเขียน จะตาบอดและชี้ผิดในจุดเดียวกัน
    """
    lines = text.splitlines()
    hits = []
    i = 0
    while i < len(lines):
        if not re.match(r"\s*print\(", lines[i]):
            i += 1
            continue
        start, depth, stmt = i, 0, []
        while i < len(lines):
            stmt.append(lines[i])
            depth += lines[i].count("(") - lines[i].count(")")
            i += 1
            if depth <= 0:
                break
        whole = "\n".join(stmt)
        if "stderr" not in whole and unencodable(whole):
            hits.append(start + 1)
    return hits


print("== ทุก CLI ที่พิมพ์ไทย/emoji ออก stdout ต้องมีด่านกัน ==")
scan = [p for d in ("tools", "core/tools", "evals") for p in sorted((ROOT / d).rglob("*.py"))]
scan += sorted(ROOT.glob("run_*.py"))

unguarded = []
checked = 0
for path in scan:
    text = path.read_text(encoding="utf-8", errors="replace")
    if "__main__" not in text:
        continue
    hits = stdout_prints(text)
    if not hits:
        continue
    checked += 1
    if not GUARDED.search(text):
        unguarded.append(f"{path.relative_to(ROOT)} (บรรทัด {hits[0]})")

check(f"สแกน {checked} CLI ที่มีความเสี่ยง — ไม่มีตัวไหนขาดด่าน", not unguarded,
      ("ขาด: " + ", ".join(unguarded) + "\n       แก้ด้วยการเรียก force_utf8_output() ที่บรรทัดแรกของ"
       " __main__ · ถ้ามันรอดอยู่ทุกวันนี้ก็เพราะ import llm_client มาเงียบๆ ซึ่งหายได้"
       " (ดูหัวไฟล์นี้)") if unguarded else "")
check("สแกนเจออะไรจริง ไม่ใช่เขียวเพราะไม่เจอไฟล์", checked >= 10,
      f"เจอแค่ {checked} ไฟล์ — ตัวจับน่าจะพัง ไม่ใช่รีโปสะอาด")

print("\n== helper ทำงานจริงบน stdout ที่เป็น cp1252 ==")
# พิสูจน์ทั้งสองทาง: ไม่เรียก = ตาย, เรียก = รอด — ไม่งั้นด่านบนเป็นแค่การนับตัวอักษร
probe = ROOT / "evals" / "_cli_utf8_probe.py"
body = (
    "import os, sys\n"
    f"sys.path.insert(0, r{str(ROOT)!r})\n"
    "if os.environ.get('GUARD') == '1':\n"
    "    from core.utils import force_utf8_output\n"
    "    force_utf8_output()\n"
    "print('⚠️ เจอของผิด')\n"
)
probe.write_text(body, encoding="utf-8")
try:
    def run(guard):
        env = {**os.environ, "PYTHONIOENCODING": "cp1252", "GUARD": guard}
        return subprocess.run([sys.executable, str(probe)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env)

    off = run("0")
    check("ไม่เรียก helper -> ตายด้วย UnicodeEncodeError",
          "UnicodeEncodeError" in (off.stdout + off.stderr),
          f"rc={off.returncode} out={off.stdout!r}")
    check("และ exit code ของการตายนั้นคือ 1 เหมือนตอนเจอของผิด", off.returncode == 1,
          f"rc={off.returncode}")

    on = run("1")
    check("เรียก helper -> รอด", on.returncode == 0, f"rc={on.returncode} err={on.stderr[-200:]!r}")
    check("และข้อความออกมาอ่านได้", "เจอของผิด" in on.stdout, f"out={on.stdout!r}")
finally:
    probe.unlink(missing_ok=True)

print()
if failures:
    print(f"❌ {len(failures)} ข้อไม่ผ่าน: {failures}")
    sys.exit(1)
print("✅ all checks passed")
