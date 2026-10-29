# -*- coding: utf-8 -*-
"""SCRUM-64: prompt ต้องบอกความจริงของ repo ที่กำลังทำ ไม่ใช่ของ repo ที่เขียน skill

หลัก: skill เขียนจากประสบการณ์ PLRS (conftest มี client/db) — payment มีแต่ setup
prompt ที่สั่งให้ใช้ fixture ที่ไม่มีอยู่ = เทสตกทุกครั้งโดย agent แก้ไม่ได้ (เสียไปหนึ่งรอบเต็ม)
"""
import os
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings

settings.CURRENT_AGENT_NAME = "Hephaestus"

from agents.hephaestus.agent import SYSTEM_PROMPT, conftest_facts

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


def ws_with(conftest_src):
    ws = tempfile.mkdtemp(prefix="conftest_facts_")
    if conftest_src is not None:
        os.makedirs(os.path.join(ws, "tests"))
        with open(os.path.join(ws, "tests", "conftest.py"), "w", encoding="utf-8") as f:
            f.write(conftest_src)
    return ws


print("== conftest ที่มี fixture จริง -> บอกชื่อ fixture ==")
facts = conftest_facts(ws_with('''
import pytest

@pytest.fixture
def client():
    ...

@pytest.fixture(scope="session")
def db():
    ...

def helper():
    ...
'''))
check("names the real fixtures", "'client'" in facts and "'db'" in facts)
check("plain function is not reported as a fixture", "helper" not in facts)
check("tells the model to take them as parameters", "PARAMETERS" in facts)
check("...and warns that a hand-built client is rejected there", "REJECTED here" in facts)

print("== conftest ที่มีแต่ setup (payment) -> บอกตรงๆ ว่าไม่มี fixture ==")
facts = conftest_facts(ws_with('import os\nos.environ["DATABASE_URL"] = "sqlite:///:memory:"\n'))
check("says there are NO fixtures", "NO fixtures" in facts)
check("warns that asking for one errors", "ERRORS" in facts)
check("points at the existing tests' pattern", "TestClient(" in facts)

print("== ไม่มี conftest เลย -> ยังตอบได้ ==")
facts = conftest_facts(ws_with(None))
check("handles a missing conftest", "does NOT exist" in facts)

print("== conftest พัง (syntax error) -> เงียบ ไม่ทำให้ prompt เพี้ยน ==")
check("unparsable conftest -> empty facts", conftest_facts(ws_with("def broken(:\n")) == "")

print("== guard ใช้ข้อเท็จจริงเดียวกัน: TestClient ถูกแบนเฉพาะ repo ที่มี client fixture ==")
import core.tools.file_ops as fo

TEST_SRC = ("from fastapi.testclient import TestClient\n"
            "from src.main import app\n"
            "c = TestClient(app)\n")
ws_fix = ws_with('import pytest\n\n@pytest.fixture\ndef client():\n    ...\n')
ws_nofix = ws_with('import os\nos.environ["DATABASE_URL"] = "x"\n')
for w in (ws_fix, ws_nofix):
    os.makedirs(os.path.join(w, "src"), exist_ok=True)
err_fix = fo._python_write_guard(os.path.join(ws_fix, "tests", "test_new.py"), TEST_SRC, "") or ""
err_nofix = fo._python_write_guard(os.path.join(ws_nofix, "tests", "test_new.py"), TEST_SRC, "") or ""
check("repo WITH a client fixture -> TestClient rejected", "TestClient(" in err_fix)
check("...message names the real fixtures", "'client'" in err_fix)
check("repo WITHOUT fixtures -> TestClient allowed (its own tests do this)",
      "TestClient(" not in err_nofix)
check("dependency_overrides stays banned everywhere",
      "dependency_overrides" in (fo._python_write_guard(
          os.path.join(ws_nofix, "tests", "test_x.py"),
          "app.dependency_overrides = {}\n", "") or ""))

print("== FACTS ชนะตัวอย่างใน skill (prompt ประกาศลำดับความสำคัญไว้) ==")
check("skill defers to the FACTS block", "FACTS block" in SYSTEM_PROMPT)
check("...and every facts block announces its authority",
      "override any example in the skills" in conftest_facts(ws_with("import os\n")))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
