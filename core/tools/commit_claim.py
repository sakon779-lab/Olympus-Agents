"""ข้อความ commit อ้างอะไรไว้ แล้ว diff ทำตามนั้นจริงมั้ย

ทำไมต้องมี (21 ต.ค. 2026): commit `eb84ff3` ชื่อว่า "allow the project venv python" แต่ diff จริง
คือ **ลบ permission เดิมทิ้ง 3 ข้อ และไม่ได้เพิ่มอะไรเลย** มันถูก push ขึ้น origin ไปแล้วโดยไม่มี
อะไรทักท้วง ด่านทั้งหมดที่ระบบนี้มีตรวจว่า "โค้ดถูกมั้ย" ไม่มีตัวไหนถามว่า
**"คำอธิบายตรงกับของที่ทำจริงมั้ย"**

และมันไม่ใช่เรื่องเล็ก เพราะ commit message คือสิ่งที่คนอ่าน**แทน**การอ่าน diff — ข้อความที่โกหก
จึงไม่ได้แค่ไร้ประโยชน์ มันพาคนอ่านไปผิดทางอย่างมั่นใจ ตระกูลเดียวกับคอมเมนต์ในโค้ดที่อ้างว่า
กันปัญหาไว้แล้วทั้งที่ไม่ได้กัน

ด่านเดียว ไม่ใช้ LLM:

**อ้างว่าเพิ่ม แต่ diff ติดลบ** — ข้อความมีคำกริยาเชิงเพิ่ม (add/allow/enable/restore/เพิ่ม/เปิด)
แต่จำนวนบรรทัดสุทธิติดลบ · จับ eb84ff3 ได้ (+1/-4 = สุทธิ -3)

**ทำไมมีด่านเดียว** — ตอนแรกทำสองด่าน อีกตัวคือ "ข้อความเอ่ยชื่อไฟล์ที่ไม่ได้แตะเลย"
วัดกับ 60 commit จริงของรีโปนี้แล้วได้ผลชัดเจนว่าต้องถอดทิ้ง ไม่ใช่ปรับจูน:

    ด่านที่เก็บไว้   จับ  1 ตัว / 60  และเป็นตัวจริง (eb84ff3)   false positive 0
    ด่านที่ถอดทิ้ง   จับ 10 ตัว / 60  false positive ทั้ง 10 ตัว

เหตุผลที่มันพลาด: สไตล์ข้อความ commit ของรีโปนี้เล่า**อาการในรีโปปลายทาง** ("`main.gd` ของ SOB2
พัง", "`hub_main.py` อ่านตำแหน่งครั้งเดียว") ซึ่งเป็นการเขียนที่ดีและไม่เกี่ยวกับไฟล์ที่ commit แก้เลย
ด่านจึงลงโทษของที่ถูก · แถม `Next.js` ยังถูกนับเป็นไฟล์ `.js` ด้วย
ด่านที่ร้องใส่ของถูก 10 ครั้งต่อ 1 ครั้งที่ถูกต้อง จะถูกคนเลิกอ่านก่อนเจอของจริง — บทเรียนเดียวกับ
`hollow_snippet_reason` ที่เตือนผิดบน GDScript

**สถานะ 23 ต.ค. 2026: บล็อกแล้ว** — `repo_gates` ปล่อยผลเป็น `failed` (เดิม `warned`) เพราะของที่
ด่านนี้ห้ามคือ**ข้อความ ไม่ใช่โค้ด** ทางผ่านคือ `git commit --amend` ให้ข้อความตรงกับ diff
ไม่ใช่การทำงานรอบใหม่ · commit ที่ "เปิดทางให้ X ด้วยการลบตัวขวาง" ติดลบอย่างถูกต้องก็มี —
ผ่านด่านได้ด้วยการเขียนการลบนั้นลงในข้อความ ด่านนี้ไม่ได้ห้ามลบ มันห้ามข้อความที่ไม่เอ่ยถึงการลบ

**อ่านผลจาก CLI ให้ถูก** — มันพิมพ์ **ทุก** commit · ตัวที่โดนจับขึ้นต้นด้วย ⚠️ ตัวที่ผ่านขึ้นต้นด้วย
ช่องว่างสองตัว บรรทัดที่ผ่านจึงหน้าตาเหมือนบรรทัดที่โดนจับถ้าไม่ดูหัวบรรทัด ตัวเลขที่เชื่อได้คือ
บรรทัดสรุป "น่าสงสัย N" ท้ายผล

และ 23 ต.ค. 2026 มันหลอกคนอ่านได้จริงเพราะสองอย่างบวกกันพอดี: บน console cp1252 `print()` ตาย
**ที่ตัว ⚠️ เอง** (position 0-1) คือบรรทัดที่โดนจับไม่เคยถูกพิมพ์ แล้ว interpreter ก็ออกด้วย
**exit 1 เหมือนกับตอนเจอของจริง** — ซาก stdout ที่เหลือให้อ่านจึงเป็นบรรทัดของ commit ที่ผ่าน
พร้อม exit code ที่บอกว่า "เจอแล้ว" ผลคือเกือบไปรื้อด่านที่ไม่ได้พัง · นี่คือเหตุผลที่ `main()`
บังคับ stdout เป็น utf-8 เอง ไม่ฝากไว้กับ env ของคนเรียก

    python -m core.tools.commit_claim <repo> [rev]      # ดีฟอลต์ HEAD
    python -m core.tools.commit_claim <repo> origin/main..HEAD
"""
import re
import subprocess
import sys

# คำกริยาเชิง "เพิ่มของ" — ไทยและอังกฤษ ขึ้นต้นคำเท่านั้น กัน "readd" ไปชน "add"
_ADD_VERBS = re.compile(
    r"(?<![a-z])(add|adds|added|adding|allow|allows|allowed|enable|enables|enabled"
    r"|introduce|introduces|restore|restores|restored|bring back|re-add|readd)(?![a-z])"
    r"|เพิ่ม|เปิดใช้|กู้คืน|ใส่เพิ่ม",
    re.IGNORECASE)


def _git(repo, *args):
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "git failed").strip()[:300])
    return r.stdout


def _revs(repo, rev):
    out = _git(repo, "rev-list", "--no-merges", rev if ".." in rev else f"{rev}~1..{rev}")
    return [x for x in out.split() if x]


def check_commit(repo: str, sha: str) -> dict:
    """คืน {'sha','subject','insertions','deletions','files','findings':[...]}"""
    subject = _git(repo, "log", "-1", "--format=%s%n%n%b", sha).strip()
    files = [f for f in _git(repo, "show", "--name-only", "--format=", sha).split("\n") if f.strip()]
    ins = dels = 0
    for line in _git(repo, "show", "--numstat", "--format=", sha).splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit():
            ins += int(parts[0])
            dels += int(parts[1])

    findings = []
    if _ADD_VERBS.search(subject) and (ins - dels) < 0:
        verb = _ADD_VERBS.search(subject).group(0)
        findings.append(
            f"ข้อความบอกว่าเพิ่มของ ({verb!r}) แต่ diff สุทธิติดลบ "
            f"(+{ins}/-{dels} = {ins - dels}) — ถ้าตั้งใจเพิ่มโดยการลบตัวขวาง ให้เขียนไว้ในข้อความ "
            f"ถ้าไม่ได้ตั้งใจ แปลว่า diff ไม่ได้ทำสิ่งที่ข้อความสัญญาไว้")

    return {"sha": sha[:9], "subject": subject.splitlines()[0][:90],
            "insertions": ins, "deletions": dels, "files": files, "findings": findings}


def check_range(repo: str, rev: str = "HEAD") -> list:
    return [check_commit(repo, s) for s in _revs(repo, rev)]


def main() -> int:
    # import ในนี้ ไม่ใช่หัวไฟล์ เพราะ repo_gates เรียก check_range() ตรงๆ ในกระบวนการของมันเอง
    # และไลบรารีไม่ควรไปแก้ stdout ของคนเรียก — เหตุผลเต็มอยู่ใน force_utf8_output()
    from core.utils import force_utf8_output
    force_utf8_output()

    if len(sys.argv) < 2:
        print(__doc__.strip().splitlines()[-2].strip())
        return 2
    repo, rev = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "HEAD")
    try:
        results = check_range(repo, rev)
    except RuntimeError as e:
        print(f"❌ {e}")
        return 2
    flagged = [r for r in results if r["findings"]]
    for r in results:
        mark = "⚠️" if r["findings"] else "  "
        print(f"{mark} {r['sha']} +{r['insertions']}/-{r['deletions']}  {r['subject']}")
        for f in r["findings"]:
            print(f"      → {f}")
    print()
    print(f"ตรวจ {len(results)} commit · น่าสงสัย {len(flagged)}")
    return 1 if flagged else 0


if __name__ == "__main__":
    sys.exit(main())
