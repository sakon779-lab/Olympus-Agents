"""No-LLM eval: Apollo ตัวที่ปล่อยออกนอกเครื่อง ต้องไม่มี tool เขียนหลุด และ SQL ต้องอ่านได้เท่านั้น

ด่านนี้คุมสองอย่างที่พังมาแล้วจริงทั้งคู่ (29 ต.ค. 2026):

1. **รายการ read-only ไม่ตาม server** `run_apollo_readonly_sse.py` เขียนไว้ 27 ก.ค. ด้วย 8 tool
   แล้ว `server_apollo.py` โตเป็น 17 tool โดยรายการนั้นไม่ตาม — `consult_agent_effort` กับ
   `consult_ticket_comments` หายไปสองตัว ด่านนี้บังคับว่า **ทุก tool ของ server ต้องถูกจัดประเภท**
   ไม่ใช่แค่ "ตัวที่อยู่ในรายการต้องเป็นตัวอ่าน" เพราะ tool ใหม่ที่ไม่มีใครจัดประเภทคือตัวที่ยัง
   ไม่มีใครตัดสินว่าปล่อยออกนอกเครื่องได้มั้ย

2. **ด่าน SQL อยู่เส้นเดียว** เส้น dashboard มีด่าน แต่ `ask_database_analyst()` (เบื้องหลัง
   `consult_database_stats`) เรียก `app_db.run()` กับ SQL ที่โมเดลแต่งสดโดยไม่มีด่าน และด่านเดิม
   เทียบแบบ substring จึงปฏิเสธ `created_at`/`updated_at`/`deleted_at` ทิ้ง 3 ใน 4 ของคำถามจริง

    python evals/test_apollo_readonly.py
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.tools.sql_guard import is_readonly_sql, reject_reason  # noqa: E402
from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
failures = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'} {name}")
    if not ok:
        failures.append(name)
        if detail:
            print(f"       {detail}")


print("== ทุก tool ของ server_apollo ต้องถูกจัดประเภท (อ่าน หรือ ตั้งใจไม่ปล่อย) ==")
# อ่านจากซอร์ส ไม่ import — import server_apollo จะลาก Neo4j/Postgres มาด้วย ด่านนี้ต้องรันได้แห้งๆ
server_src = open(os.path.join(ROOT, "mcp_servers", "server_apollo.py"), encoding="utf-8").read()
declared = re.findall(r"@mcp\.tool\(\)\s*\n\s*(?:async\s+)?def\s+(\w+)", server_src)

runner_src = open(os.path.join(ROOT, "run_apollo_readonly_sse.py"), encoding="utf-8").read()
ro_block = re.search(r"READ_ONLY_TOOLS\s*=\s*\[(.*?)\]", runner_src, re.DOTALL).group(1)
read_only = re.findall(r"(\w+),", ro_block)
withheld_block = re.search(r"WITHHELD_TOOLS\s*=\s*\[(.*?)\]", runner_src, re.DOTALL).group(1)
withheld = re.findall(r'"(\w+)"', withheld_block)

check("หา tool ของ server เจอจริง (ตัวจับไม่พัง)", len(declared) >= 15,
      f"เจอ {len(declared)} ตัว — regex น่าจะพัง ไม่ใช่ server ว่าง")

unclassified = [t for t in declared if t not in read_only and t not in withheld]
check("ไม่มี tool ตัวไหนไม่ถูกจัดประเภท", not unclassified,
      "ยังไม่จัด: " + ", ".join(unclassified) + " — ถ้าเป็นตัวอ่าน ใส่ READ_ONLY_TOOLS "
      "ถ้าเขียนหรือมีผลข้างเคียง ใส่ WITHHELD_TOOLS")

ghost = [t for t in read_only + withheld if t not in declared]
check("ไม่มีชื่อผีในรายการ (tool ที่ server ไม่มีแล้ว)", not ghost, "ผี: " + ", ".join(ghost))

# ชื่อที่ขึ้นต้นด้วยกริยาเขียน ห้ามอยู่ในฝั่งที่ปล่อย — กันพลาดตอนก๊อปวาง
leaked = [t for t in read_only if re.match(r"^(sync|create|cancel|delete|update|run|start)_", t)]
check("ไม่มี tool ชื่อเชิงเขียนอยู่ในฝั่งที่ปล่อยออก", not leaked, "หลุด: " + ", ".join(leaked))

print("\n== ด่าน SQL: ของจริงต้องผ่าน ==")
# สี่ข้อนี้คือคำถามทรงที่ Apollo เจอจริง และสามข้อแรกถูกด่านเดิมปฏิเสธทิ้งทั้งที่ถูกต้อง
for sql in [
    "SELECT created_at FROM jira_knowledge",
    "SELECT count(*) FROM test_runs WHERE updated_at > now() - interval '7 day'",
    "SELECT * FROM bookings WHERE deleted_at IS NULL",
    "SELECT agent, SUM(output_tokens) FROM llm_calls GROUP BY agent",
    "WITH t AS (SELECT 1 AS n) SELECT n FROM t",
    "SELECT count(*) FROM item_event WHERE event_type = 'create'",
    "select 1;",
]:
    check(f"ผ่าน: {sql[:58]}", is_readonly_sql(sql), reject_reason(sql))

print("\n== ด่าน SQL: ของที่ต้องกัน ==")
for sql, why in [
    ("DELETE FROM drivers", "คำสั่งลบ"),
    ("UPDATE bookings SET status = 'paid'", "คำสั่งแก้"),
    ("DROP TABLE users", "คำสั่งลบตาราง"),
    ("SELECT 1; DROP TABLE users", "หลายคำสั่ง"),
    ("SELECT 1 -- ; DROP TABLE users", "คอมเมนต์"),
    ("SELECT 1 /* x */", "คอมเมนต์"),
    ("INSERT INTO t VALUES (1)", "คำสั่งเพิ่ม"),
    ("TRUNCATE t", "ล้างตาราง"),
    ("GRANT ALL ON t TO public", "ให้สิทธิ์"),
    ("CREATE TABLE t (a int)", "สร้างตาราง"),
    ("", "ว่าง"),
    ("  ", "ว่าง"),
]:
    ok = not is_readonly_sql(sql)
    check(f"กัน ({why}): {sql[:48]!r}", ok, "หลุด!" if not ok else "")

check("เหตุผลที่ปฏิเสธ บอกทางแก้ (ชี้ว่าต้องขึ้นต้น SELECT)",
      "SELECT" in reject_reason("DELETE FROM drivers"),
      reject_reason("DELETE FROM drivers"))
check("คำสั่งเขียนที่ซ่อนกลาง SELECT ถูกเรียกชื่อออกมาตรงๆ",
      "DELETE" in reject_reason("SELECT * FROM (DELETE FROM t RETURNING *) x").upper(),
      reject_reason("SELECT * FROM (DELETE FROM t RETURNING *) x"))
check("ของที่ผ่าน ไม่มีเหตุผลติดมา", reject_reason("SELECT 1") == "")

print("\n== เส้นที่รัน SQL จริง ต้องเรียกด่าน ==")
apollo_lines = open(os.path.join(ROOT, "agents", "apollo", "agent.py"),
                    encoding="utf-8").read().splitlines()
# ต้องข้ามบรรทัดคอมเมนต์ ไม่งั้นตัวจับไปเจอคำว่า app_db.run() ที่เขียนอยู่ใน**คอมเมนต์อธิบาย**
# เหนือจุดรันจริง แล้วรายงานว่าด่านอยู่หลังจุดรัน (เจอ 29 ต.ค. 2026 ตอนเขียนด่านนี้เอง)
code = [(i, ln) for i, ln in enumerate(apollo_lines) if not ln.strip().startswith("#")]
run_lines = [i for i, ln in code if "app_db.run(" in ln]
guard_lines = [i for i, ln in code if "sql_guard.reject_reason(" in ln]
check("ยังหาจุดรัน SQL เจอ", len(run_lines) == 1,
      f"เจอ {len(run_lines)} จุด — ถ้ามากกว่าหนึ่ง ทุกจุดต้องมีด่านของตัวเอง")
check("ด่านถูกเรียกจริง", len(guard_lines) == 1, f"เจอ {len(guard_lines)} จุด")
# ด่านต้องอยู่ "ก่อน" จุดรัน ไม่ใช่แค่มีอยู่ในไฟล์ — ดู [[feedback-guard-evaluated-too-late]]
check("ด่านอยู่ก่อนบรรทัดที่รัน SQL",
      bool(run_lines) and bool(guard_lines) and guard_lines[0] < run_lines[0],
      f"guard บรรทัด {guard_lines} · run บรรทัด {run_lines}")

print("\n== runner ต้องปิดเป็นค่าตั้งต้น ==")
# ไฟล์นี้มีอยู่เพื่อเอาไปต่อ tunnel ค่าตั้งต้นจึงต้องไม่ใช่ "เปิดโล่ง" · ยิง subprocess จริง
# เพราะการอ่านซอร์สบอกได้แค่ว่ามีเงื่อนไขเขียนไว้ ไม่ได้บอกว่ามันทำงาน
import subprocess  # noqa: E402

env = {k: v for k, v in os.environ.items()
       if k not in ("APOLLO_REMOTE_PATH_SECRET", "APOLLO_REMOTE_BEARER")}
env["PYTHONIOENCODING"] = "utf-8"
p = subprocess.run([sys.executable, os.path.join(ROOT, "run_apollo_readonly_sse.py")],
                   capture_output=True, text=True, encoding="utf-8", errors="replace",
                   cwd=ROOT, env=env, timeout=300)
check("ไม่ตั้งด่าน = ไม่ยอมสตาร์ต", p.returncode == 2, f"rc={p.returncode}")
check("และบอกวิธีตั้งด่านมาด้วย",
      "APOLLO_REMOTE_PATH_SECRET" in (p.stdout + p.stderr), (p.stdout + p.stderr)[-300:])

print("\n== grafana_ops ใช้ด่านตัวเดียวกัน ไม่ถือสำเนาของตัวเอง ==")
graf_src = open(os.path.join(ROOT, "core", "tools", "grafana_ops.py"), encoding="utf-8").read()
check("ไม่มีรายการคำต้องห้ามสำเนาที่สองในไฟล์นั้น", "_SQL_FORBIDDEN" not in graf_src)
check("import มาจาก core.tools.sql_guard", "from core.tools.sql_guard import" in graf_src)

print()
if failures:
    print(f"❌ {len(failures)} ข้อไม่ผ่าน: {failures}")
    sys.exit(1)
print("✅ all checks passed")
