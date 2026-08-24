# Spike: Hermes Planner — role ผ่า card / ถือ backlog (SCRUM-63)

**คำถามของ spike:** ควรสร้าง agent ที่รับ requirement ดิบ → interrogate ตาม grill-me checklist →
ออก card ที่ Jira-ready เองหรือไม่?

**คำตอบ: ยังไม่สร้าง interviewer — สร้าง "card-readiness gate" แทน (เล็กกว่ามาก ได้ 80% ของประโยชน์)**

---

## 1. หลักฐานจาก pilot ที่ใช้ตัดสิน

| ข้อเท็จจริง | นัยต่อ planner |
|---|---|
| การผ่า card ผิด = แพงที่สุดในวง: card เดียวที่ scope เพี้ยนเผา 3 agent + Jenkins ทั้งรอบ (PLRS-73 ทุกด่านเขียวแต่ผิดคนละจุด) | งานนี้ผิดพลาดแล้วแพงเกินกว่าจะมอบให้ LLM เดี่ยวๆ โดยไม่มี gate |
| คำตอบของ grill-me **มาจากเจ้าของ requirement** (เพื่อน/user) — LLM ตอบแทนไม่ได้ ตอบแทน = แต่ง requirement | ตัว interview อัตโนมัติไม่ตัดคนออกจาก loop ได้จริง — คนยังต้องนั่งตอบเท่าเดิม สิ่งที่เปลี่ยนคือใครเป็นคนถาม ซึ่งเป็นส่วนที่ถูกที่สุดของงานนี้อยู่แล้ว |
| กติกาที่มีอยู่ล้วนเป็นภาระของคนผ่า card: split-the-card (แก้ Jira description ของใบเดิมด้วย), [WEB] ต้องแนบ mockup ก่อนปล่อย, contract-compat (ห้าม redefine endpoint เดิม), error detail ต้อง verbatim | กติกาพวกนี้ **machine-checkable เกือบทั้งหมด** — แต่วันนี้ไม่มีอะไรตรวจตอน "ก่อนการ์ดเข้า pipeline" ซึ่งเป็นด่านที่ถูกที่สุด |
| บทเรียน missing verbs: agent ล้มเพราะไม่มีเครื่องมือ ไม่ใช่ไม่ฉลาด | ถ้าจะมี planner จริง ต้องลงทุน verbs เยอะ (อ่าน KB, เขียน/แก้ Jira, แตก epic, แนบรูป) — investment ใหญ่สำหรับ role ที่คนยังทำได้ดี |
| บทเรียน Gates-Not-Claude-Reviews: review ที่ไม่ machine-check ไม่ทำให้ agent เก่งขึ้น | ถ้า planner ออก card เอง ต้องมี gate ตรวจ card อยู่ดี — **สร้าง gate ก่อนย่อมถูกลำดับกว่า** |

## 2. ข้อเสนอ: สโคปแรก = Card-Readiness Gate (ไม่ใช่ interviewer)

ตัวตรวจ "การ์ดใบนี้พร้อมเข้า pipeline หรือยัง" — รันก่อน `design.requested` (มือหรือ hook ก็ได้):

**ชั้น deterministic (ตัดสินได้เอง):**
1. โครงครบ: สิ่งที่ต้องทำ / acceptance / error cases / out-of-scope (แบบเดียวกับ REQUIRED_KEYS ของ Themis gate 1 แต่ตรวจที่ระดับ Jira description)
2. ทุก error case ปิดท้ายด้วย status code + detail string ตรงตัว (กติกา grill-me ข้อ 6 — วันนี้พึ่งวินัยคนล้วนๆ)
3. `[WEB]` ⇒ มีรูปแนบใน Jira (กฎถาวร 2026-08-03 — เช็คได้จาก attachment API ตรงๆ)
4. การ์ดที่แตะ endpoint/หน้าเดิม ⇒ ต้องระบุใบที่ถูกกระทบ (cross-check กับ `check_endpoint_compat` + `blast_radius` ที่มีอยู่แล้ว — ตัวบังคับกฎ split-the-card)
5. การ์ดที่แตะ schema ⇒ กล่าวถึง schema_changes (ritual SCRUM-55)

**ชั้น advisory (LLM):** อ่านการ์ดแล้วชี้ความกำกวมแบบ grill-me (คำถามที่ยังไม่ถูกตอบ) — เป็น note
ให้คนเอาไปถามเจ้าของ requirement ต่อ ไม่ block และ**ห้ามเดาคำตอบเอง** (ข้อที่ไม่มีคำตอบ = ต้อง
ติดป้าย ASSUMPTION ตามแบบ grill-me ไม่ใช่แต่งเติม)

ประมาณการ: ~1 การ์ด (ไฟล์เดียว `tools/card_lint.py` + eval) — เทียบ planner เต็มตัวที่เป็น epic

## 3. ความเสี่ยงถ้าวันหน้าจะสร้าง planner เต็มตัว (จดไว้ก่อน)

- **แต่ง requirement**: ความเสี่ยงอันดับหนึ่ง — คำถามที่เจ้าของงานยังไม่ตอบ ห้ามกลายเป็นคำตอบเงียบๆ
  ต้องมี gate แบบ machine-check ว่าทุก spec ใน card ย้อนกลับไปหาคำตอบของมนุษย์หรือ ASSUMPTION ที่ประกาศ
- **scope drift ตอนแตก epic**: card ลูกรวมกันไม่เท่า epic แม่ (ของหาย/ของแปลกปลอม — โจทย์เดียวกับ
  outsourced code audit) — ต้องมี reconciliation check
- **ชนกับกฎ Never-Edit-A-Running-Agent's-Workspace ภาค Jira**: planner แก้ description ระหว่าง
  agent อื่นกำลังอ่านการ์ดใบนั้น = race — ต้อง lock หรือแก้ได้เฉพาะการ์ดที่ยังไม่เข้า pipeline
- ชื่อ role ควรเลี่ยง "Hermes" (ชนกับ deploy agent ที่มีอยู่) — ถ้าสร้างจริงใช้ชื่อใหม่ เช่น Metis

## 4. สรุปการตัดสินใจ

- **ทำ**: card-readiness gate (deterministic 5 ข้อ + LLM advisory) เป็นสโคปแรก — เปิดเป็นการ์ดใหม่เมื่อ user เคาะ
- **ไม่ทำ (ตอนนี้)**: interviewer/planner เต็มตัว — คนถามยังถูกกว่าและปลอดภัยกว่า ตราบใดที่คำตอบต้องมาจากมนุษย์อยู่ดี
- **เงื่อนไขที่ควรกลับมาคิดใหม่**: เมื่อจำนวนการ์ด/สัปดาห์โตจนการ interview เป็นคอขวดจริง หรือเมื่อมี
  หลาย project พร้อมกัน (Atlas/DecoLens/PLRS) จน backlog ต้องมีเจ้าของถาวร
