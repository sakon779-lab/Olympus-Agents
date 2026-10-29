# -*- coding: utf-8 -*-
"""SCRUM-60: agent card (/.well-known/agent.json) ต้องตรงกับ choreography จริง

หลัก: card คือสัญญาที่ agent ภายนอก (หรือคน) ใช้ตัดสินใจเรียก — card ที่ drift จากของจริง
แย่กว่าไม่มี card (เจอจริง: Themis ไม่มี gate 3 events, Hephaestus บอกว่า emit '(PR — human
merge)' ทั้งที่ code.ready มีมาตั้งแต่ ก.ค.). eval นี้เทียบ card กับ source โดยตรง
"""
import os
import re
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

os.environ["A2A_CHOREOGRAPHY"] = "off"  # import gateway โดยไม่ปลุก handler จริง

from core.config import settings

settings.CURRENT_AGENT_NAME = "Apollo"

from a2a.choreography import CHOREOGRAPHY
from a2a.gateway import AGENT_CARDS

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


SRC = open(os.path.join(ROOT, "a2a", "choreography.py"), encoding="utf-8").read()
# ทุก event literal ในโค้ด (รวมที่ประกอบผ่านตัวแปร เช่น "tests.passed")
EMITTED = set(re.findall(r'"((?:design|testcsv|code|deploy|tests)\.[a-z]+)"', SRC))
KEYS = set(CHOREOGRAPHY.keys())

print("== ทุก consumes บน card ต้องเป็น event ที่มี handler จริง ==")
for name, card in AGENT_CARDS.items():
    bogus = [e for e in card["consumes"] if e not in KEYS]
    check(f"{name}: consumes are real choreography keys", not bogus)
    if bogus:
        print(f"     bogus: {bogus}")

print("== ทุก emits บน card ต้องเป็น event ที่โค้ด emit จริง ==")
for name, card in AGENT_CARDS.items():
    bogus = [e for e in card["emits"] if e not in EMITTED]
    check(f"{name}: emits exist in the source", not bogus)
    if bogus:
        print(f"     bogus: {bogus}")

print("== pipeline หลักต้องต่อกันครบบน cards (consumer มีอยู่ทุกข้อต่อ) ==")
all_consumes = {e for c in AGENT_CARDS.values() for e in c["consumes"]}
all_emits = {e for c in AGENT_CARDS.values() for e in c["emits"]}
# ข้อต่อที่ chain วิ่งจริง: ของที่ agent หนึ่ง emit แล้วอีกตัวต้องรับ
for edge in ("design.ready", "design.approved", "testcsv.ready", "testcsv.approved",
             "code.ready", "code.merged", "deploy.done"):
    check(f"'{edge}' has a consumer card", edge in all_consumes)

print("== regression วันนี้: gate 3 ต้องอยู่บน card ของ Themis ==")
t = AGENT_CARDS["themis"]
check("themis consumes code.ready", "code.ready" in t["consumes"])
check("themis emits code.merged (auto mode merges the PR itself)", "code.merged" in t["emits"])
check("hephaestus emits code.ready (not '(PR — human merge)' prose)",
      t is not None and AGENT_CARDS["hephaestus"]["emits"] == ["code.ready"])
check("hephaestus consumes testcsv.approved (serialized after Athena, not design.approved)",
      AGENT_CARDS["hephaestus"]["consumes"] == ["testcsv.approved"])

print("== ทุก card เสิร์ฟได้ที่ /.well-known/agent.json (endpoint field ครบ) ==")
check("every card carries an endpoint", all("endpoint" in c for c in AGENT_CARDS.values()))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
