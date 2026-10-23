"""ด่าน "ข้อความ commit ตรงกับ diff มั้ย" — สร้างรีโปจริงเล็กๆ แล้ว commit ของจริงลงไป

ไม่ใช้ LLM ไม่แตะรีโปของจริง:  python evals/test_commit_claim.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.getcwd())

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

_fail = []


def check(name, ok):
    print(f"  {'PASS' if ok else 'FAIL'} {name}")
    if not ok:
        _fail.append(name)


def git(repo, *a):
    return subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def commit(repo, msg, lines):
    """เขียนไฟล์ให้เหลือ `lines` บรรทัดแล้ว commit ด้วยข้อความ msg"""
    with open(os.path.join(repo, "f.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))
    git(repo, "add", "f.txt")
    git(repo, "commit", "-m", msg)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


from core.tools.commit_claim import check_commit  # noqa: E402

repo = tempfile.mkdtemp()
try:
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    commit(repo, "seed", ["a", "b", "c", "d", "e"])

    print("== เคสจริงที่ทำให้ด่านนี้เกิด ==")
    sha = commit(repo, "Chore(permissions): allow the venv python", ["a", "b"])
    r = check_commit(repo, sha)
    check("อ้างว่า allow แต่ลบสุทธิ -> เตือน",
          any("ติดลบ" in f for f in r["findings"]))

    print("\n== ของที่ถูก ต้องเงียบ ==")
    sha = commit(repo, "Feat: add two more lines", ["a", "b", "x", "y"])
    check("อ้างว่า add แล้วเพิ่มจริง -> เงียบ", not check_commit(repo, sha)["findings"])

    sha = commit(repo, "Refactor: drop the dead branch", ["a"])
    check("ลบของ และข้อความก็บอกว่าลบ -> เงียบ", not check_commit(repo, sha)["findings"])

    sha = commit(repo, "Fix: correct the ordering", ["b", "a"])
    check("แก้เฉยๆ ไม่เพิ่มไม่ลดสุทธิ -> เงียบ", not check_commit(repo, sha)["findings"])

    print("\n== ขอบของการจับคำ ==")
    sha = commit(repo, "Chore: readdress the padding", ["b"])
    check("'readdress' ไม่ใช่ 'add' -> เงียบ", not check_commit(repo, sha)["findings"])

    sha = commit(repo, "เพิ่มกติกาใหม่ให้ด่าน", [])
    check("คำไทย 'เพิ่ม' ก็จับได้", any("ติดลบ" in f for f in check_commit(repo, sha)["findings"]))

    print("\n== รายงานบอกตัวเลขจริง ==")
    sha = commit(repo, "Feat: enable the thing", ["a", "b", "c"])
    r = check_commit(repo, sha)
    check("นับ insertions/deletions ได้", r["insertions"] >= 3 and isinstance(r["deletions"], int))
    check("บอกไฟล์ที่แตะ", r["files"] == ["f.txt"])

    print("\n== CLI ต้องพิมพ์ออกได้บน console ที่เขียนไทยไม่ได้ ==")
    # จำลอง console ของ Windows: PYTHONIOENCODING=cp1252 เขียน ⚠️ และตัวไทยไม่ได้
    # ถ้า main() ไม่ reconfigure stdout คำสั่งจะตายด้วย UnicodeEncodeError ตั้งแต่บรรทัดสรุป
    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
    bad = commit(repo, "Feat: allow the new path", ["a"])
    p = subprocess.run([sys.executable, "-m", "core.tools.commit_claim", repo, bad],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       cwd=os.getcwd(), env=env)
    check("ไม่ตายด้วย UnicodeEncodeError", "UnicodeEncodeError" not in (p.stdout + p.stderr))
    check("ตัวที่โดนจับ ขึ้นต้นบรรทัดด้วย ⚠️", any(ln.startswith("⚠️") for ln in p.stdout.splitlines()))
    check("exit code บอกว่าเจอ", p.returncode == 1)

    print("\n== บรรทัดที่ผ่าน ต้องไม่หน้าตาเหมือนบรรทัดที่โดนจับ ==")
    # 23 ต.ค. 2026 อ่านผลผิดมาแล้ว: นึกว่าบรรทัดที่พิมพ์คือตัวที่โดนจับ ทั้งที่ CLI พิมพ์ทุก commit
    ok_sha = commit(repo, "Feat: add one line back", ["a", "z"])
    p = subprocess.run([sys.executable, "-m", "core.tools.commit_claim", repo, ok_sha],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       cwd=os.getcwd(), env=env)
    body = [ln for ln in p.stdout.splitlines() if ok_sha[:9] in ln]
    check("commit ที่ผ่านก็ยังถูกพิมพ์", len(body) == 1)
    check("แต่ไม่มี ⚠️ นำหน้า", bool(body) and not body[0].startswith("⚠️"))
    check("exit code บอกว่าไม่เจอ", p.returncode == 0)
    check("สรุปท้ายผลบอกจำนวนจริง", "น่าสงสัย 0" in p.stdout)
finally:
    shutil.rmtree(repo, ignore_errors=True)

print()
if _fail:
    print(f"❌ {len(_fail)} ข้อไม่ผ่าน: {_fail}")
    sys.exit(1)
print("✅ all checks passed")
