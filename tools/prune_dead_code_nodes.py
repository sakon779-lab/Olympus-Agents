"""ลบโหนดของไฟล์ที่ถูกลบออกจากรีโปจริงแล้ว — ถามรีโป ไม่ใช่ถามดิสก์

ทำไมต้องมี (23 ต.ค. 2026): Apollo ตอบคำถามเรื่อง Hephaestus แล้วดึง
`agents/hephaestus/agent_backup.py` ขึ้นมาเป็นอันดับหนึ่ง เหนือ `agent.py` ตัวจริง
ไฟล์นั้นถูกลบจากรีโปตั้งแต่ 20 พ.ค. แต่โหนดของมันยังอยู่ในกราฟและแข่งกับของจริงมา 5 เดือน
ไม่มีขั้นตอนไหนในระบบที่เก็บกวาดโหนดของไฟล์ที่หายไป — sync เพิ่มของใหม่ได้ แต่ไม่เคยลบของเก่า

⚠️ **เกณฑ์ต้องเป็น "รีโปไม่มีไฟล์นี้แล้ว" ไม่ใช่ `os.path.exists`**
ครั้งแรกที่ไล่ด้วย os.path.exists ได้ผลว่า 75 ไฟล์ "หาย" — 73 ในนั้นเป็นโค้ด PLRS ที่ยังใช้งานอยู่
มันไม่อยู่บนดิสก์เพราะ workspace ถูก checkout ไป branch ของโปรเจกต์อื่นค้างไว้ ถ้าลบตามนั้น
จะทำลายโค้ดทั้งโปรเจกต์ · os.path.exists ตอบว่า "ไฟล์อยู่ใน checkout ปัจจุบันมั้ย"
ซึ่งคนละคำถามกับ "ไฟล์นี้ตายแล้วมั้ย" (บทเรียนเดียวกับ feedback-evidence-of-what-not-who)

ดีฟอลต์คือ dry-run — ต้องใส่ --delete ถึงจะลบจริง และสำรองลงไฟล์ก่อนเสมอ

    python -m tools.prune_dead_code_nodes                 # ดูอย่างเดียว
    python -m tools.prune_dead_code_nodes --delete        # ลบจริง (สำรองก่อน)
"""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.getcwd())
from core.tools.neo4j_ops import get_neo4j_driver  # noqa: E402

BACKUP_DIR = os.environ.get("TEMP") or "."


def _repo_root(path: str):
    """รากของรีโปที่ไฟล์นี้อยู่ — None ถ้าไม่ได้อยู่ในรีโป git ใดเลย"""
    d = os.path.dirname(path)
    while d and os.path.basename(d):
        if os.path.isdir(os.path.join(d, ".git")) or os.path.isfile(os.path.join(d, ".git")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def _base_ref(repo: str) -> str:
    """origin/<default branch> ของรีโปนั้น — ถอยมาที่ origin/main เมื่ออ่านไม่ได้"""
    r = subprocess.run(["git", "-C", repo, "symbolic-ref", "refs/remotes/origin/HEAD"],
                       capture_output=True, text=True)
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip().split("refs/remotes/")[-1]
    for cand in ("origin/main", "origin/master"):
        if subprocess.run(["git", "-C", repo, "rev-parse", "--verify", cand],
                          capture_output=True).returncode == 0:
            return cand
    return ""


def dead_paths():
    """คืน (dead, unknown) — unknown คือไฟล์ที่ตัดสินไม่ได้ ต้องไม่ถูกลบ"""
    d = get_neo4j_driver()
    try:
        with d.session() as s:
            paths = [r["p"] for r in s.run(
                "MATCH (c:CodeNode) RETURN DISTINCT c.file_path AS p") if r["p"]]
    finally:
        d.close()

    dead, unknown, refs = [], [], {}
    for p in paths:
        if os.path.exists(p):
            continue                                   # ยังอยู่บนดิสก์ = ไม่ต้องถามต่อ
        repo = _repo_root(p)
        if not repo:
            unknown.append((p, "ไม่รู้ว่าอยู่รีโปไหน"))
            continue
        if repo not in refs:
            refs[repo] = _base_ref(repo)
        ref = refs[repo]
        if not ref:
            unknown.append((p, f"อ่าน default branch ของ {os.path.basename(repo)} ไม่ได้"))
            continue
        rel = os.path.relpath(p, repo).replace("\\", "/")
        exists_in_repo = subprocess.run(
            ["git", "-C", repo, "cat-file", "-e", f"{ref}:{rel}"],
            capture_output=True).returncode == 0
        if exists_in_repo:
            continue                                   # อยู่บน branch หลัก = ยังมีชีวิต
        dead.append(p)
    return dead, unknown


def main() -> int:
    do_delete = "--delete" in sys.argv
    dead, unknown = dead_paths()

    print(f"ไฟล์ที่รีโปไม่มีแล้ว: {len(dead)}")
    for p in sorted(dead):
        print("   ", p)
    if unknown:
        print(f"\nตัดสินไม่ได้ (จะไม่ลบ): {len(unknown)}")
        for p, why in unknown[:10]:
            print(f"    {why}: {p}")
    if not dead:
        print("\n✅ ไม่มีอะไรต้องเก็บกวาด")
        return 0
    if not do_delete:
        print("\n(dry-run — ใส่ --delete เพื่อลบจริง)")
        return 0

    d = get_neo4j_driver()
    try:
        with d.session() as s:
            rows = [dict(r) for r in s.run(
                "MATCH (c:CodeNode) WHERE c.file_path IN $p "
                "RETURN c.file_path AS file, c.node_id AS id, c.name AS name, c.type AS type",
                p=dead)]
            path = os.path.join(BACKUP_DIR, f"pruned_nodes_{int(time.time())}.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(rows, f, ensure_ascii=False, indent=1)
            print(f"\nสำรอง {len(rows)} โหนดไว้ที่ {path}")
            res = s.run(
                "MATCH (c:CodeNode) WHERE c.file_path IN $p "
                "OPTIONAL MATCH (c)-[:HAS_CHUNK]->(ch:CodeChunk) "
                "WITH collect(DISTINCT c) AS cs, collect(DISTINCT ch) AS chs "
                "FOREACH (x IN chs | DETACH DELETE x) "
                "FOREACH (x IN cs  | DETACH DELETE x) "
                "RETURN size(cs) AS nodes, size(chs) AS chunks", p=dead).single()
            print(f"ลบแล้ว: {res['nodes']} CodeNode + {res['chunks']} CodeChunk")
    finally:
        d.close()
    return 0


if __name__ == "__main__":
    from core.utils import force_utf8_output
    force_utf8_output()
    sys.exit(main())
