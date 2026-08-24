# Olympus Agents — Architecture Plan

## Target Pipeline Flow

```
[Jira Ticket]
      │
      ▼
  [Apollo]  ← sync & digest requirements → Neo4j / Vector DB
      │
      ├─────────────────────────┐
      ▼                         ▼
[Hephaestus]               [Athena]
 code implementation        test case design (CSV)
      │                         │
      │  (สงสัยอะไร)            │  (สงสัยอะไร)
      └──► Apollo / DB / Neo4j ◄┘
      │                         │
      ▼                         ▼
 commit + push + PR        test_design.csv ready
      │
      ▼
 [User Reviews PR]
      │
      ▼
   merge PR
      │
      ▼
 [Deploy Agent]  ← (อนาคต)
  build + deploy to QA env
      │
      │  signal: deploy done
      ▼
  [Artemis]  ← รอทั้งสอง: (1) test_design.csv + (2) deploy signal
  run Robot Framework tests
```

**หมายเหตุ Hephaestus + Athena รัน parallel กันได้** เพราะไม่ขึ้นต่อกัน  
**Artemis รอ gate สองตัว** ก่อนเริ่ม

---

## Apollo — Knowledge Middleware

Apollo ทำหน้าที่เป็นตัวกลางความรู้ในระบบ:

- **Sync**: ดึง Jira requirements → ย่อย → เก็บลง Neo4j + Vector DB
- **Query**: ตอบคำถาม agent อื่น (หรือ user) ผ่าน GraphRAG + Vector Search + SQL
- Agent อื่นที่สงสัยอะไร → ถาม Apollo แทนอ่าน Jira โดยตรง

อนาคต: อาจแยก ingestion agent ออกมาต่างหาก Apollo ก็จะเป็น query-only

---

## Agent Responsibilities

| Agent | หน้าที่ | รอใคร | รัน parallel กับ |
|---|---|---|---|
| Apollo | Sync + Query knowledge | — | — |
| Hephaestus | Code implementation → commit → push → PR | Apollo sync เสร็จ | Athena |
| Athena | Test case design (CSV) | Apollo sync เสร็จ | Hephaestus |
| Artemis | Run Robot Framework tests | Athena CSV + Deploy signal | — |
| Deploy Agent | Build + deploy to QA env | PR merged | — |

---

## Model Configuration

Per-agent model override ผ่าน `.env` — ถ้าไม่ set จะใช้ `MODEL_NAME` เป็น fallback

```env
MODEL_NAME=qwen3-coder:30b          # default fallback

HEPHAESTUS_MODEL=                   # ใช้ default (30b, long context 75 steps)
ARTEMIS_MODEL=qwen2.5-coder:14b     # coding แต่สั้นกว่า — ลองก่อน ถ้า RF syntax พัง → upgrade 30b
ATHENA_MODEL=qwen2.5:14b            # reasoning + CSV, ไม่ต้องการ coding model
APOLLO_MODEL=qwen2.5:14b            # query + routing, general reasoning
```

ปรับได้เลยใน `.env` โดยไม่ต้องแก้โค้ด

---

## Roadmap

### ✅ Done
- [x] Per-agent model config (`settings.get_model_for(agent)`)
- [x] Thread-safe JOBS dict (Lock ทุก MCP server)
- [x] Job cancellation tool (ทุก MCP server)
- [x] GitHub token ไม่ embed ใน URL (http.extraheader)
- [x] SSL verify opt-in ผ่าน `DISABLE_SSL_VERIFY`
- [x] Chrome headers เฉพาะ external requests
- [x] Shared DualLogger / extract_all_jsons / sanitize_json_input (core/utils, core/parser)
- [x] Thread-safe CURRENT_AGENT_NAME (threading.local)
- [x] JOBS TTL + prune expired jobs

### ✅ DONE — Deploy Agent (ปิดวง SCRUM-59, 2026-08-24)
ทริกเกอร์หลัง PR merge → build + deploy QA env → ส่ง signal ให้ Artemis — ครบทุกทาง:

- [x] Hermes = deploy agent เต็มตัว (QA stack + schema ritual + ORM gate + smoke + sandbox + signal)
- [x] chain: `code.merged` → Hermes → `deploy.done` → Artemis (สอง gate: CSV fidelity + deploy_gate_status)
- [x] ทางเข้า `code.merged` ครบสามทาง: gate 3 auto (Themis merge เอง) · webhook `/webhooks/github`
      (ต้องมี tunnel) · **`run_merge_watcher.py`** — poll ฝั่ง host เจอ merge ใหม่ที่ QA ยังไม่มีโค้ด
      (เช็คผ่าน deploy_gate_status กัน deploy ซ้ำ) แล้วเข้า chain เองทีละใบ; state กัน replay ประวัติ

### ✅ DONE (แกนหลัก) — Agent-to-Agent Communication (SCRUM-60, 2026-08-24)
agents trigger กันเองครบทั้งวงโดยไม่มี Claude คั่น:

- [x] Event-driven choreography (a2a/choreography.py + Redis bus) — ทุกข้อต่อ design→…→tests วิ่งเอง
- [x] agent card ที่ `/agents/{name}/.well-known/agent.json` (A2A standard) บน gateway —
      อัปเดตให้ตรง choreography จริง (gate 3 events เคย drift) + eval กัน drift ถาวร
      (`evals/test_agent_cards.py`: consumes/emits ทุก card เทียบ source โดยตรง)
- [x] ทางเข้า HTTP: gateway `POST /events` (บันทึก+dead-letter) · engine `POST /run` (spawn chain) ·
      merge watcher (GitHub → code.merged)
- [ ] per-handler timeout (agent ค้างกลาง chain = engine ค้าง) — รวมกับ token cap ใน monitor card (SCRUM-61)

```
# ตัวอย่าง Agent Card (A2A)
GET /olympus/artemis/.well-known/agent.json
{
  "name": "Artemis",
  "capabilities": ["run_robot_tests"],
  "endpoint": "http://olympus-internal/artemis/tasks"
}
```

### 🔲 Future — Artemis Gate Logic
Artemis ต้องรอ gate สองตัวก่อนเริ่ม:
1. `test_design.csv` จาก Athena พร้อม
2. Deploy signal จาก Deploy Agent

ทำได้โดย shared state เล็กๆ (Redis หรือแค่ file flag) ที่ทั้ง Athena และ Deploy Agent เขียน  
Artemis poll หรือรับ webhook แล้วตรวจว่าครบทั้งสองหรือยัง

---

## Open Questions

- Hephaestus สงสัย → ถาม Apollo (HTTP) หรืออ่าน Neo4j/DB โดยตรง?
  - ✅ DONE (SCRUM-58, 2026-08-24): `ask_apollo(question)` อยู่ใน TOOLS ของทั้ง Hephaestus/Athena —
    ticket key → requirement+DESIGN+DEPLOY, ไม่มี key → semantic search ผ่าน reranker;
    skill สอน "ASK, DON'T GUESS" (ถามเมื่อกำกวม ไม่ใช่เดา, budget จำกัด); eval `evals/test_ask_apollo.py`
  - transport ยังเป็น in-process call — ย้ายเป็น HTTP เมื่อทำ A2A protocol (SCRUM-60)
