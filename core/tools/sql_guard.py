"""SQL ที่ LLM แต่งขึ้น อ่านได้เท่านั้น — ด่านเดียว ใช้ร่วมกันทุกเส้นที่รัน SQL

**ทำไมต้องรวมมาไว้ที่เดียว (29 ต.ค. 2026)**
ด่านนี้เคยมีอยู่แล้วแต่อยู่ใน `grafana_ops.py` ตัวเดียว ซึ่งคุมเฉพาะเส้นที่สร้าง dashboard ·
อีกเส้นหนึ่งคือ `ask_database_analyst()` (เบื้องหลัง MCP tool `consult_database_stats`)
เรียก `app_db.run(sql)` กับ SQL ที่โมเดลแต่งมาสดๆ **โดยไม่มีด่านอะไรเลย** ความจริงชนิดเดียวกัน
อยู่สองที่แล้วที่สองไม่ตาม — ดู [[feedback-second-list-drift]]

**และด่านเดิมกันผิดตัว** วัดกับคำถามจริง 4 ข้อ มันปฏิเสธ SELECT ที่ถูกต้อง 3 ข้อ เพราะเทียบแบบ
substring: `created_at` มีคำว่า "create" · `updated_at` มีคำว่า "update" · `deleted_at` มีคำว่า
"delete" ซึ่งเป็นชื่อคอลัมน์ที่พบมากที่สุดในสคีมานี้ ด่านที่ร้องใส่ของถูกสามในสี่ครั้งจะถูกเลิกใช้
ก่อนได้กันของจริง — บทเรียนเดียวกับ [[feedback-detector-must-outsee-parser]] จึงเปลี่ยนมาเทียบ
แบบ **คำ** (`\\b...\\b`) ซึ่ง `deleted_at` ไม่เข้าข่ายแต่ `DELETE FROM` เข้า

ด่านนี้ไม่ใช่ sandbox — มันลด blast radius ของ SQL ที่โมเดลแต่งเอง ไม่ใช่ป้อมกัน SQL injection
ถ้าจะเปิด `consult_database_stats` ให้โลกภายนอกเรียกได้ (connector/tunnel) ชั้นที่ต้องพึ่งคือ
**สิทธิ์ของ DB user** (ให้เป็น read-only role) ไม่ใช่ regex ตัวนี้
"""
import re

# คำที่ขึ้นต้นคำสั่งเปลี่ยนข้อมูล/โครงสร้าง — เทียบแบบคำ ไม่ใช่ substring
_WRITE_KEYWORDS = (
    "insert", "update", "delete", "drop", "alter", "truncate", "grant", "revoke",
    "create", "replace", "merge", "upsert", "copy", "vacuum", "analyze", "reindex",
    "call", "do", "set", "comment", "lock", "refresh", "cluster", "listen", "notify",
)
_WRITE_RE = re.compile(r"\b(" + "|".join(_WRITE_KEYWORDS) + r")\b", re.IGNORECASE)

# คอมเมนต์ใช้ซ่อนคำสั่งต่อท้ายได้ จึงไม่ให้มีเลย
_COMMENT_RE = re.compile(r"--|/\*")

# ค่าใน string literal ไม่ใช่คำสั่ง — `WHERE event_type = 'create'` ต้องผ่าน (ตาราง event/audit
# ของทั้ง PLRS และ SOB2 เก็บคำว่า create/update/delete เป็น "ข้อมูล") จึงลบ literal ออกก่อนหาคำสั่ง
# ปลอดภัยเพราะด่านหลายคำสั่งกับด่านคอมเมนต์ทำงานบนสตริงดิบไปแล้วก่อนถึงขั้นนี้
_LITERAL_RE = re.compile(r"'(?:''|[^'])*'")


def is_readonly_sql(sql: str) -> bool:
    """True เมื่อ sql เป็นคำสั่งอ่านเดี่ยวๆ — ต้องขึ้นต้น SELECT/WITH, ไม่มีคำสั่งเขียน,
    ไม่มีคอมเมนต์ และต้องเป็นคำสั่งเดียว (`;` ปิดท้ายได้ แต่ห้ามมีอะไรตามหลัง)"""
    s = (sql or "").strip()
    if not s:
        return False
    if _COMMENT_RE.search(s):
        return False
    # ตัด ; ปิดท้ายได้ตัวเดียว ถ้ามี ; แล้วยังมีคำสั่งตามหลัง = หลายคำสั่ง ไม่รับ
    body, sep, tail = s.partition(";")
    if sep and tail.strip():
        return False
    low = body.strip().lower()
    if not (low.startswith("select") or low.startswith("with")):
        return False
    return not _WRITE_RE.search(_LITERAL_RE.sub("''", body))


def reject_reason(sql: str) -> str:
    """ข้อความบอกเหตุที่ไม่ผ่าน เขียนให้ LLM อ่านแล้วแก้เองได้ ('' = ผ่าน)"""
    s = (sql or "").strip()
    if not s:
        return "SQL ว่าง"
    if _COMMENT_RE.search(s):
        return "ห้ามมีคอมเมนต์ (-- หรือ /*) ในคำสั่ง"
    body, sep, tail = s.partition(";")
    if sep and tail.strip():
        return "ส่งได้ครั้งละหนึ่งคำสั่งเท่านั้น"
    low = body.strip().lower()
    if not (low.startswith("select") or low.startswith("with")):
        return "รับเฉพาะคำสั่งที่ขึ้นต้นด้วย SELECT หรือ WITH"
    m = _WRITE_RE.search(_LITERAL_RE.sub("''", body))
    if m:
        return f"พบคำสั่งที่เปลี่ยนข้อมูล ({m.group(0).upper()}) — เครื่องมือนี้อ่านได้เท่านั้น"
    return ""
