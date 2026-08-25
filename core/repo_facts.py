# -*- coding: utf-8 -*-
"""ข้อเท็จจริงของ repo ที่ agent กำลังทำงานอยู่ — อ่านจากดิสก์ ไม่ใช่จากสมมติฐานใน prompt/guard

ทำไมต้องมีไฟล์นี้ (SCRUM-64): กติกาการเขียนเทสถูกเขียนขึ้นจากประสบการณ์ repo PLRS ซึ่ง conftest
มี fixture `client`/`db` ให้ — แล้วถูกฝังเป็นความจริงสากลไว้สองที่: ข้อความใน skill และ write
guard ที่แบน `TestClient(`. บน repo payment ที่ conftest ตั้งแค่ DATABASE_URL และเทสเดิมทุกไฟล์
สร้าง TestClient เอง กติกานั้นกลายเป็นกำแพงที่เขียนเทสไม่ได้เลย — SCRUM-37 เสียไปสองรอบเต็ม
โดย agent ไม่มีทางชนะ (ทำตามกติกา = fixture ไม่มีจริง, ไม่ทำตาม = guard ปัด)

หลักที่ยึด: กฎที่พูดถึง "โปรเจกต์นี้" ต้องถามโปรเจกต์นั้นก่อนเสมอ — เหมือน deploy target และ
repo routing ที่ย้ายมาเป็น per-prefix map ไปแล้ว
"""
import ast
import os
import re


def _find_workspace_root(start_path: str) -> str:
    """ไต่ขึ้นจากไฟล์/โฟลเดอร์ที่ให้มา จนเจอรากที่มี src/ หรือ tests/ (โครงของ repo แอป)"""
    cur = os.path.abspath(start_path)
    if os.path.isfile(cur):
        cur = os.path.dirname(cur)
    while cur and cur != os.path.dirname(cur):
        if os.path.isdir(os.path.join(cur, "src")) or os.path.isdir(os.path.join(cur, "tests")):
            return cur
        cur = os.path.dirname(cur)
    return ""


def conftest_fixtures(path_inside_repo: str):
    """ชื่อ fixture ที่ tests/conftest.py ของ repo นี้ 'ให้จริง'

    - set()  = ตอบได้ว่าไม่มี fixture (ไม่มีไฟล์ หรือมีแต่ไม่ได้ประกาศ fixture)
    - None   = ไฟล์มีอยู่แต่อ่าน/parse ไม่ได้ ⇒ **ไม่รู้** — caller ต้องเงียบ ห้ามเดาไปทางไหน
      (เผลอตอบ "ไม่มี fixture" ทั้งที่แค่อ่านไม่ออก = โกหกใส่ prompt)
    รับ path อะไรก็ได้ที่อยู่ใน repo (ไฟล์ที่กำลังเขียน หรือ workspace root)
    """
    root = _find_workspace_root(path_inside_repo)
    if not root:
        return set()
    conftest = os.path.join(root, "tests", "conftest.py")
    if not os.path.isfile(conftest):
        return set()
    try:
        with open(conftest, encoding="utf-8") as f:
            tree = ast.parse(f.read())
    except Exception:
        return None
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                target = dec.func if isinstance(dec, ast.Call) else dec
                if (getattr(target, "attr", None) or getattr(target, "id", None)) == "fixture":
                    out.add(node.name)
    return out


def existing_test_client_pattern(path_inside_repo: str) -> str:
    """บรรทัดตัวอย่างจากเทสที่ merge แล้วใน repo นี้ ว่าเขาสร้าง client กันยังไง ('' ถ้าไม่เจอ)"""
    root = _find_workspace_root(path_inside_repo)
    tests_dir = os.path.join(root, "tests") if root else ""
    if not tests_dir or not os.path.isdir(tests_dir):
        return ""
    pattern = re.compile(r"^\s*(\w+)\s*=\s*TestClient\(", re.MULTILINE)
    for fname in sorted(os.listdir(tests_dir)):
        if not fname.startswith("test_") or not fname.endswith(".py"):
            continue
        try:
            with open(os.path.join(tests_dir, fname), encoding="utf-8") as f:
                text = f.read()
        except OSError:
            continue
        m = pattern.search(text)
        if m:
            return f"{m.group(0).strip()}app)  # as in tests/{fname}"
    return ""
