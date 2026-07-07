# 🎬 Demo Script — Apollo: The Knowledge Hub of Olympus

> เป้าหมาย: โชว์ว่า Apollo เป็น **ตัวกลางข้อมูลครบวงจรของ SDLC** — requirement, code,
> test design, test script, test result, stat, effort — ถามเป็นภาษาคนได้ ตอบจากข้อมูลจริง
> ใช้เวลา demo หลัก ~10 นาที + Q&A

---

## 0) Pre-flight Checklist (ทำก่อน demo 30 นาที)

| # | เช็ค | คำสั่ง/วิธี |
|---|---|---|
| 1 | เปิด RunPod pod + อัปเดต `OLLAMA_BASE_URL` ใน `.env` | RunPod console → copy URL ใหม่ |
| 2 | Restart Claude Desktop (MCP โหลด .env ใหม่ + auto warm-up) | ปิด-เปิดแอป |
| 3 | Warm-up สำเร็จ? (pod ใหม่โหลดโมเดล ~2-5 นาที) | ดู stderr log MCP หรือ `curl <pod>/api/chat` สั้นๆ |
| 4 | Docker ครบ: Neo4j, poc_payment_db, payment stack, Jenkins, Grafana | `docker ps` — 6 containers Up |
| 5 | ยิงคำถามอุ่นเครื่อง 1 ข้อผ่าน MCP (เช็ค end-to-end) | "SCRUM-26 คืออะไร" |
| 6 | เปิดแท็บเตรียมไว้: Grafana dashboard, Neo4j Browser (login แล้ว), Jenkins | ดูตาราง URL ท้ายไฟล์ |

**แผนสำรอง:**
- RunPod ล่มกลางงาน → `.env` สลับ `OLLAMA_BASE_URL=http://localhost:11434` (มี qwen3-coder:30b ในเครื่อง ช้ากว่าแต่รอด) + restart Claude
- MCP งอแง → รันผ่าน terminal: `python run_apollo.py "<คำถาม>"` — เนื้อหาเดียวกัน
- คำถามไหนตอบเพี้ยน → มี Grafana/Neo4j Browser เป็นหลักฐาน raw data ยืนยันได้เสมอ

---

## 1) เปิดเรื่อง (~1 นาที)

> "ปัญหาคลาสสิกของทีม software: ความรู้กระจัดกระจาย — requirement อยู่ Jira,
> code อยู่ Git, test อยู่อีก repo, ผลรันอยู่ใน CI, ตัวเลขอยู่ใน dashboard
> คนที่ต้องตอบคำถาม 'แก้ตรงนี้กระทบอะไร' ต้องเปิด 5 ระบบ
> ผมเลยสร้าง Apollo — AI agent ที่กิน**ทุกแหล่ง**เข้า knowledge graph เดียว
> แล้วตอบคำถามข้ามระบบได้ในประโยคเดียว"

โชว์สถาปัตยกรรมสั้นๆ: Jira + Git + Robot/Jenkins → (sync pipelines) → **Postgres + Neo4j (GraphRAG)** → Apollo (LLM agent + 10 tools) → Claude/MCP + Grafana

---

## 2) ลำดับคำถาม Demo (~7 นาที) — เล่าเรื่องเดียวต่อเนื่อง: SCRUM-30

> ทุกข้อถามผ่าน Claude (MCP tools ของ olympus-apollo) — ซ้อมให้จำ tool ที่มันควรเลือกได้

| # | ถาม | Tool ที่คาด | คำตอบที่คาด / จุดขายที่พูดตาม |
|---|---|---|---|
| 1 | "SCRUM-30 คืออะไร มี requirement อะไรบ้าง" | `consult_knowledge_base` | Checkout API + payment gateway → *"นี่มาจาก Jira ที่ sync อัตโนมัติทุกคืนผ่าน Jenkins"* |
| 2 | "โค้ดส่วนไหน implement SCRUM-30 บ้าง" | `trace_code_impact_analysis("SCRUM-30")` | `checkout()`, validators, models + ไฟล์ test → *"เส้นเชื่อมมาจาก AST parsing + AI auto-mapper"* |
| 3 | **"ถ้าผมแก้ function validate_amount จะกระทบอะไร มี test อะไรคุ้ม แล้วผลรันล่าสุดผ่านมั้ย"** | `trace_code_impact_analysis` | CheckoutRequest เรียกใช้ → SCRUM-30 → TC-009 คุ้มอยู่ + last_status จากการรันจริง → **คำถามเด็ด: ข้อมูล 4 ชั้นในคำตอบเดียว** |
| 4 | "test ของ SCRUM-30 รอบล่าสุดผ่านกี่เคส build ไหน ตัวไหน fail เพราะอะไร" | `check_test_execution_results` | build number + ราย TC + error → *"ผลจริงจาก Jenkins CI, push เข้าระบบทุก build"* |
| 5 | "มี test case เกี่ยวกับ payment declined มั้ย" | `consult_qa_test_cases(issue_key=SCRUM-30)` | TC-002 → *"semantic search + filter ตาม ticket"* |
| 6 | "ตอนนี้งานเสร็จไปกี่เปอร์เซ็นต์ แล้ว cycle time เฉลี่ยเท่าไหร่" | `consult_database_stats` | Done ~78%, cycle 4.5 วัน → *"agent เขียน SQL เอง เดินหลายขั้นจนได้คำตอบ (ReAct)"* |
| 7 | "ticket ไหนใช้เวลาทำนานสุด" | `consult_database_stats` | SCRUM-25 (45 วัน) → *"ข้อมูล effort จาก Jira changelog — ใช้ทำ retro ได้"* |
| 8 | (โบนัส โชว์ความต่าง) "หา function ที่ logic คล้ายโค้ดนี้" + วางโค้ด validator เขียนใหม่ | `consult_technical_architecture` | เจอ `validate_amount` (score ~0.85) → *"vector หาความคล้าย / Cypher หาความจริง — ใช้คู่กัน"* |

**จังหวะโชว์จอเสริม (แทรกหลังข้อ 4):**
- **Grafana** "Olympus QA Overview": effort แถวบน → pass rate 0%→86% → *"คน non-technical ดู dashboard, engineer ถาม Apollo — data ชุดเดียวกัน"*
- **Neo4j Browser** วาง Cypher (เตรียมใน favorites):
  ```cypher
  MATCH (t:Ticket {id:'SCRUM-30'}) OPTIONAL MATCH p = (t)-[*1..2]-() RETURN p LIMIT 150
  ```
  → กราฟ requirement–code–test–result บนจอ = ภาพจำปิดท้าย

---

## 3) War Stories สำหรับ Q&A (~ตอบ "เจอปัญหาอะไรแล้วแก้ยังไง")

1. **LLM คืน error เป็น string ไม่ throw** → agent เผาทุก step ไปกับ error string → สร้าง
   `query_qwen_with_retry` รวมศูนย์ (retry + backoff + typed exception)
2. **TestCase identity ชนข้าม ticket** (ทุก ticket เริ่ม TC-001) → MERGE พันกันมั่ว →
   composite key `issue_key::tc_id` + ล้างข้อมูล + re-sync — บทเรียน: graph identity ต้องคิดก่อนเขียน
3. **Refactor prompt เป็น skill files โดยพิสูจน์ byte-identical** → เปลี่ยนสถาปัตยกรรมโดย
   การันตีพฤติกรรมไม่เปลี่ยน ไม่ต้องพึ่ง eval LLM แพงๆ
4. **Cold start ของ RunPod** ทำทุกอย่างดูพังยกแผง → auto warm-up ตอน start ทุก runner/MCP
5. **Port 5434 โดน native PostgreSQL แย่ง** → connection ไปตกผิดตัว auth fail ทั้งที่รหัสถูก →
   ย้าย 5435 — บทเรียน: "Connection refused ไม่ได้แปลว่า service ตาย อาจแปลว่าคุยผิดคน"
6. **Data quality ใน GraphRAG** = ทุกอย่าง: venv ขยะ 1,007 nodes / embedding ว่าง / epic ผิด —
   retrieval ฉลาดแค่ไหนก็แพ้ข้อมูลสกปรก

## 4) คำถามที่กรรมการน่าจะถาม + แนวตอบสั้น

- *"ทำไมไม่ใช้ RAG ธรรมดา?"* → คำถาม impact ต้องการ**ความสัมพันธ์แน่นอน** ไม่ใช่ความคล้าย —
  เลยใช้ hybrid: vector (discovery) + graph traversal (truth) + SQL (ตัวเลข)
- *"ข้อมูลเก่าแล้วทำไง?"* → Jenkins sync ทุกคืน (Jira/QA/regression) + sync on-demand ผ่าน Apollo เอง
- *"LLM ตอบมั่วทำไง?"* → tool แบบ deterministic (Cypher/SQL) เป็นแหล่งความจริง, LLM แค่ route +
  เรียบเรียง; ตอบไม่ได้ให้บอกตรงๆ (เคยเห็นมัน admit ว่า trace ไม่ได้ตอน data ยังไม่พร้อม)
- *"scale ยังไง?"* → per-agent model config, MCP async jobs + cancel, A2A protocol ใน roadmap

---

## 5) URLs (เตรียมแท็บก่อน demo)

| อะไร | URL |
|---|---|
| Grafana QA Overview | http://localhost:3000/d/acfa5b5c-3fae-43e9-80a8-849365a41c6f/olympus-qa-overview |
| Neo4j Browser | http://localhost:7474 (ต่อ `bolt://127.0.0.1:7687` — **ห้ามใช้ localhost** ใน connect form) |
| Jenkins | http://localhost:8080 (jobs: Jira-Sync / QA-Sync / QA-Regression) |
| Jira board | https://sakon779.atlassian.net |
