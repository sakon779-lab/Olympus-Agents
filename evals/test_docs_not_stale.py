# -*- coding: utf-8 -*-
"""No-LLM eval: constitution.md / AGENTS.md ต้องไม่อ้างของที่ไม่มีอยู่ และต้องนับถูก

เอกสารสองใบนี้อ้างชื่อด่าน ชื่อไฟล์ และ **จำนวน** ⇒ มันคือรายการใบที่สองของความจริงที่อยู่ในรีโป
ซึ่งเป็นสิ่งที่ constitution ข้อ 1 ห้ามไว้เอง · ถ้าไม่มีด่าน มันจะเก่าเงียบๆ แล้วกลายเป็นเอกสารที่
ผิดเรื่องของที่มันอธิบาย ซึ่งแย่กว่าไม่มีเอกสาร (CLAUDE.md เคยเขียนว่า token ไม่เคยอยู่ใน URL
ซึ่งตรงข้ามกับความจริง คนอ่านจึงไปป้องกันผิดที่)

ด่านนี้ไม่ตรวจว่าเขียนดีมั้ย — ตรวจแค่สามอย่างที่พิสูจน์ได้ด้วยเครื่อง:
  1. ไฟล์/ด่านทุกตัวที่ถูกอ้างถึงมีอยู่จริง
  2. ตัวเลขที่อ้าง (จำนวน eval, จำนวน agent) ตรงกับของจริง
  3. ทุกข้อใน constitution มีช่อง "บังคับด้วย" — ข้อที่ไม่มีคือข้อที่ยังไม่เสร็จ

    python evals/test_docs_not_stale.py
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
failures = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name)
    if not ok:
        failures.append(name)
        if detail:
            print("        " + str(detail)[:400])


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return f.read()


CONST = read("constitution.md")
AGENTS = read("AGENTS.md")

print("== ไฟล์ที่ถูกอ้างถึงต้องมีอยู่จริง ==")
# เอาเฉพาะ path ที่มีโฟลเดอร์ (เช่น evals/test_x.py) — ชื่อเปล่าในร้อยแก้วอย่าง "agent.py"
# ไม่ใช่ path และไม่ควรถูกตรวจ
PATH_RE = re.compile(r"[\w.]+(?:/[\w.-]+)+\.(?:py|md|json)")
# `.olympus/*` เป็นไฟล์ที่ **รีโปปลายทาง** ประกาศ ไม่ใช่ของรีโปนี้ — Olympus ไม่ใช่ target repo
# ของตัวเอง เอกสารจึงอ้างถึงมันได้โดยที่ไฟล์ไม่มีอยู่ที่นี่
EXTERNAL_PREFIXES = (".olympus/",)
for doc, src in (("constitution.md", CONST), ("AGENTS.md", AGENTS)):
    refs = sorted(set(PATH_RE.findall(src)))
    own = [r for r in refs if not r.startswith(EXTERNAL_PREFIXES)]
    missing = [r for r in own if not os.path.exists(os.path.join(ROOT, r))]
    check("%s: อ้าง %d path ของรีโปนี้ · มีครบ" % (doc, len(own)), not missing,
          "ไม่มี: %s" % missing)
    check("%s: regex ยังหา path เจอ (>= 3)" % doc, len(own) >= 3,
          "เจอ %d — regex อาจพัง ไม่ใช่เอกสารว่าง" % len(own))
# ยืนยันด้วยชื่อที่รู้ว่าต้องมี แรงกว่าการนับ เพราะการนับผ่านได้ด้วย path อะไรก็ได้
for must in ("core/history_recorder.py", "evals/test_prompt_assembly.py",
             "agents/hephaestus/agent.py"):
    check("AGENTS.md ชี้ไปที่ %s" % must, must in AGENTS)

print("\n== ด่านทุกตัวที่ถูกอ้างชื่อ ต้องมีไฟล์อยู่ ==")
named_evals = sorted(set(re.findall(r"evals/(test_\w+\.py)", CONST + AGENTS)))
missing_evals = [e for e in named_evals
                 if not os.path.exists(os.path.join(ROOT, "evals", e))]
check("อ้างชื่อด่าน %d ตัว · มีครบ" % len(named_evals), not missing_evals, missing_evals)
check("อ้างด่านจริงหลายตัว (>= 5)", len(named_evals) >= 5, named_evals)

print("\n== ตัวเลขที่อ้าง ต้องตรงกับของจริง ==")
real_evals = len([f for f in os.listdir(os.path.join(ROOT, "evals"))
                  if f.startswith("test_") and f.endswith(".py")])
# จับทุกทรงที่เขียนจำนวนด่าน ไม่ผูกกับการวาง ** ของ markdown — รอบแรกด่านนี้แดงเพราะ regex
# ของมันเองคาดว่า `ด่าน **57** ตัว` แต่เอกสารเขียน `ด่าน **57 ตัว**` ซึ่งสื่อเหมือนกันทุกอย่าง
claimed = [int(n) for n in re.findall(r"ด่าน\s*\**\s*(\d+)\s*ตัว", AGENTS)]
check("AGENTS.md อ้างจำนวนด่านไว้", bool(claimed), "ไม่เจอตัวเลขที่อ้าง — regex หรือเอกสารเปลี่ยน")
if claimed:
    check("...และตรงกับของจริง (%d)" % real_evals, all(c == real_evals for c in claimed),
          "อ้าง %s · จริง %d" % (claimed, real_evals))

# ตารางทีม agent ต้องครอบ agent ที่มี runner จริง
runners = {f[len("run_"):-len(".py")].lower()
           for f in os.listdir(ROOT) if f.startswith("run_") and f.endswith(".py")}
agent_names = {"apollo", "prometheus", "themis", "hephaestus", "athena", "artemis", "hermes"}
for a in sorted(agent_names & runners):
    check("AGENTS.md พูดถึง %s (มี runner จริง)" % a, a in AGENTS.lower())

print("\n== ทุกข้อใน constitution ต้องมีช่อง 'บังคับด้วย' ==")
# ข้อที่ไม่มีเครื่องบังคับคือความตั้งใจ ไม่ใช่กฎ — เอกสารเองเขียนไว้อย่างนั้น
sections = re.split(r"^## (\d+)\. ", CONST, flags=re.M)[1:]
# ⚠️ ต้องตัดเนื้อข้อสุดท้ายที่เส้น `---` ไม่งั้นท้ายเอกสาร (หมวด "กฎปฏิบัติ" + footer ที่เขียนว่า
# "ข้อที่ไม่มีช่องบังคับด้วย คือข้อที่ยังไม่เสร็จ") จะถูกนับเป็นเนื้อของข้อสุดท้าย แล้วด่านนี้
# รายงานว่าข้อ 10 ไม่มีเครื่องบังคับ ทั้งที่มี — รอบแรกแดงด้วยเหตุนี้
pairs = [(n, body.split("\n---", 1)[0]) for n, body in zip(sections[::2], sections[1::2])]
check("แยกข้อได้ (>= 8 ข้อ)", len(pairs) >= 8, "เจอ %d ข้อ" % len(pairs))
no_enforcement = [n for n, body in pairs if "บังคับด้วย" not in body]
check("ทุกข้อมีช่อง 'บังคับด้วย'", not no_enforcement,
      "ข้อที่ไม่มีช่องเลย: %s — เขียนว่ายังไม่มีก็ได้ แต่ต้องพูดออกมา" % no_enforcement)

# ข้อที่ยอมรับตรงๆ ว่ายังไม่มีเครื่องบังคับ = หนี้ที่มองเห็น ซึ่งดีกว่าซ่อน · ด่านไม่ห้าม
# แต่ **ตรึงจำนวนไว้** ไม่ให้โตเงียบๆ ลดได้ (แก้ตัวเลขลง) เพิ่มไม่ได้โดยไม่มีใครเห็น
UNENFORCED_BUDGET = 1
unenforced = [n for n, body in pairs
              if "ยังไม่มีเครื่องบังคับ" in body or "ยังไม่เสร็จ" in body]
check("ข้อที่ยังไม่มีเครื่องบังคับ ไม่เกินงบ (%d)" % UNENFORCED_BUDGET,
      len(unenforced) <= UNENFORCED_BUDGET,
      "ตอนนี้ %d ข้อ: %s — ปิดให้ได้ก่อน หรือแก้ UNENFORCED_BUDGET พร้อมเหตุผล"
      % (len(unenforced), unenforced))
check("ข้อที่ยังไม่มีเครื่องบังคับ ต้องบอกว่าจะบังคับด้วยอะไร",
      all("ออกแบบไว้" in dict(pairs)[n] or "[[" in dict(pairs)[n] for n in unenforced),
      unenforced)
enforced = [n for n, body in pairs if n not in unenforced]
# เครื่องบังคับไม่ได้เป็นไฟล์ .py ทุกตัว — บางข้อบังคับด้วย env (`RUN_TOKEN_CAP`), ด้วย daemon
# (`run_kb_sync.py`), ด้วยโครงสร้างที่เก็บของดิบ (`experiments/*/raw/`) · เกณฑ์ที่ถูกคือ
# **ต้องชี้ชื่อของที่จับต้องได้** ซึ่งในเอกสารนี้เขียนใน backtick เสมอ
# (รอบแรกเกณฑ์แคบเป็น ".py เท่านั้น" แล้วตีข้อ 5 กับ 7 ว่าไม่มีเครื่องบังคับ ทั้งที่มี)


def enforcement_block(body):
    m = re.search(r"\*\*บังคับด้วย\*\*(.*?)(?=\n\n|\Z)", body, re.DOTALL)
    return m.group(1) if m else ""


no_concrete = [n for n in enforced if "`" not in enforcement_block(dict(pairs)[n])]
check("ข้อที่บอกว่าบังคับแล้ว ต้องชี้ชื่อของที่จับต้องได้", not no_concrete,
      "ข้อที่พูดลอยๆ: %s" % no_concrete)
no_evidence = [n for n, body in pairs if "เกิดอะไรขึ้น" not in body and "กฎ" not in body]
check("ทุกข้อมีหลักฐานหรือกฎ ไม่ใช่หัวข้อเปล่า", not no_evidence, no_evidence)

print("\n== ห้ามอ้างของที่เคยผิดมาแล้ว ==")
# CLAUDE.md เคยเขียนว่า token ไม่เคยอยู่ใน URL ซึ่งตรงข้ามกับความจริง
for doc, src in (("constitution.md", CONST), ("AGENTS.md", AGENTS)):
    check("%s: ไม่อ้างว่า token ไม่อยู่ใน URL" % doc,
          "http.extraheader" not in src and "token never" not in src.lower())
check("AGENTS.md บอกว่า .env ห้าม commit", ".env" in AGENTS and "gitignored" in AGENTS)
check("AGENTS.md ชี้ไปที่ ENV_FILE ไม่ใช่ให้คำนวณเอง", "ENV_FILE" in AGENTS)

print()
if failures:
    print("❌ %d ข้อไม่ผ่าน: %s" % (len(failures), failures))
    sys.exit(1)
print("✅ all checks passed")
