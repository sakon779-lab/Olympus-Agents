import csv
import logging
import os
import re
from core.ticket_key import TICKET_KEY
from neo4j import GraphDatabase
from robot.api import get_model
from robot.api.parsing import ModelVisitor
from core.config import settings
from core.llm_client import get_text_embedding

logger = logging.getLogger("SyncTestPipeline")

# This pipeline IS Apollo's work — see the same note in tools/sync_jira_pipeline.py. Claiming the
# identity here means a direct call cannot land its LLM usage in the anonymous "Common" bucket,
# and cannot pick the wrong model. A caller that already chose an identity keeps it.
from core.config import settings  # noqa: E402

# "Common" is the DEFAULT the thread-local returns when nobody set a name — it is truthy, so a
# plain falsy check never fires. Claim Apollo unless a caller genuinely chose something else.
if getattr(settings, "CURRENT_AGENT_NAME", None) in (None, "", "Common"):
    settings.CURRENT_AGENT_NAME = "Apollo"


def get_neo4j_driver():
    return GraphDatabase.driver(
        settings.NEO4J_URI,
        auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD)
    )


# =====================================================================
# 1. 📊 Pipeline สำหรับไฟล์ CSV (Test Design)
# =====================================================================
def sync_test_pipeline(issue_key: str, csv_file_path: str) -> dict:
    # the upsert MERGEs the Ticket: a key that is no card would create one (SCRUM-DEMO-1, 11 Nov 2026)
    from core.card_keys import is_card_key, jira_status
    if not is_card_key(issue_key):
        return {"success": False, "error": f"'{issue_key}' is not an issue key (PROJ-123) — nothing "
                                           f"written; a Ticket under it would match no Jira card"}
    # a well-formed key Jira answers 404 for is no card either (SCRUM-97/99, 15 Nov 2026); a Jira
    # that does not answer never blocks the write
    if jira_status(issue_key) == "gone":
        return {"success": False, "error": f"Jira has no card {issue_key} (404) — nothing written; "
                                           f"a Ticket under it would match no Jira card"}
    if not os.path.exists(csv_file_path):
        return {"success": False, "error": f"File not found: {csv_file_path}"}

    test_cases = []
    valid_tc_ids = []

    try:
        with open(csv_file_path, mode='r', encoding='utf-8-sig') as file:
            reader = csv.DictReader(file)
            has_header = "CaseID" in (reader.fieldnames or [])
            for row in reader:
                tc_id = row.get('CaseID')
                if not tc_id:
                    continue

                valid_tc_ids.append(tc_id)

                test_type = row.get('TestType', '')
                description = row.get('Description', '')
                prereq = row.get('PreRequisites', '')
                steps = row.get('Steps', '')
                expected = row.get('ExpectedResult', '')
                assertions = row.get('Post-Assertions', '')

                vector_ready_text = (
                    f"Test Case ID: {tc_id}\n"
                    f"Type: {test_type}\n"
                    f"Description: {description}\n"
                    f"Pre-Requisites: {prereq}\n"
                    f"Steps: {steps}\n"
                    f"Expected Result: {expected}\n"
                    f"Post-Assertions: {assertions}"
                )

                embedding = get_text_embedding(vector_ready_text)
                if not embedding:
                    # embedding ว่าง = Ollama embed ล้มเหลว — ห้ามเก็บ [] ลง graph (ทำ vector search พังทั้งระบบ)
                    return {"success": False,
                            "error": f"Embedding failed for {tc_id} (embedding service unavailable?). "
                                     f"Aborting sync — no partial data written."}

                test_cases.append({
                    # tc_id (เช่น TC-001) ซ้ำกันทุก ticket — ต้องมี tc_uid ผูก issue_key ไม่งั้น MERGE จะพ่วง node ข้าม ticket
                    "tc_uid": f"{issue_key}::{tc_id}",
                    "tc_id": tc_id,
                    "title": description,
                    "test_type": test_type,
                    "raw_text": vector_ready_text,
                    "embedding": embedding,
                    # SCRUM-51: reference ต้องถูก "บันทึก" ไม่ใช่ "ประกอบขึ้นใหม่" — เก็บ path
                    # CSV จริงที่ sync มา จะได้ตอบเสมอว่าเทสเคสนี้มาจากไฟล์ design ใบไหน
                    "source_csv": str(os.path.abspath(csv_file_path)),
                })
    except Exception as e:
        logger.error(f"❌ Failed to process CSV: {e}")
        return {"success": False, "error": str(e)}

    # a file with its header and no row is a design whose every row was retired (ONODE-80, 19 Dec
    # 2026): the card's TestCases leave the graph — returning here kept the retired one forever
    if not test_cases and not has_header:
        return {"success": False, "error": "No valid test cases found in CSV."}

    # 📌 สร้าง TestCase ครั้งแรกให้ is_automated = false ไว้ก่อน
    upsert_query = """
    MERGE (ticket:Ticket {id: $issue_key})
    WITH ticket

    UNWIND $test_cases AS tc_data
    MERGE (tc:TestCase {tc_uid: tc_data.tc_uid})
    SET tc.tc_id = tc_data.tc_id,
        tc.title = tc_data.title,
        tc.test_type = tc_data.test_type,
        tc.raw_text = tc_data.raw_text,
        tc.embedding = tc_data.embedding,
        tc.is_automated = coalesce(tc.is_automated, false),
        tc.source_csv = tc_data.source_csv,
        tc.updated_at = timestamp()

    MERGE (tc)-[:VALIDATES]->(ticket)
    """

    cleanup_query = """
    MATCH (tc:TestCase)-[:VALIDATES]->(ticket:Ticket {id: $issue_key})
    WHERE tc.tc_uid IS NULL OR NOT tc.tc_id IN $valid_tc_ids
    DETACH DELETE tc
    """

    driver = get_neo4j_driver()
    try:
        with driver.session() as session:
            session.run(upsert_query, issue_key=issue_key, test_cases=test_cases)
            result = session.run(cleanup_query, issue_key=issue_key, valid_tc_ids=valid_tc_ids)
            deleted_count = result.consume().counters.nodes_deleted

        logger.info(f"✅ Synced {len(test_cases)} Test Cases for {issue_key}.")
        return {"success": True,
                "message": f"Successfully synced {len(test_cases)} cases. Deleted {deleted_count} stale."}
    except Exception as e:
        logger.error(f"❌ Neo4j Sync Error: {e}")
        return {"success": False, "error": str(e)}
    finally:
        driver.close()



_REPO_MARKERS = ("tests/", "test_designs/", "resources/")


def repo_path(file_path: str) -> str:
    """A test file's identity in the graph: its path from the root of the repo it lives in,
    forward slashes (`tests/payment_service/SCRUM-29.robot`). 10 Nov 2026: the same suite sat in
    the graph under five spellings — Jenkins' `../qa-content/…`, Artemis's and Athena's workspace
    clones, D:\\Project\\qa-automation-repo, a bare relative path — 320 duplicate TestScripts,
    because the node was keyed by wherever the writer's clone happened to be."""
    p = os.path.abspath(file_path)
    try:
        import subprocess
        top = subprocess.run(["git", "-C", os.path.dirname(p), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=15).stdout.strip()
        if top:
            rel = os.path.relpath(p, os.path.abspath(top)).replace("\\", "/")
            if not rel.startswith("../"):
                return rel
    except Exception:                                          # noqa: BLE001 — fall back below
        pass
    s = file_path.replace("\\", "/")
    for m in _REPO_MARKERS:
        i = s.find("/" + m)
        if i >= 0:
            return s[i + 1:]
        if s.startswith(m):
            return s
    return s


def _write_scripts(issue_key: str, file_path: str, scripts: list, valid_tc_ids: list) -> dict:
    """Upsert TestScript nodes (IMPLEMENTS → TestCase, is_automated) and drop the ones this file
    no longer has — the same graph shape for every e2e stack (Robot, Playwright, …).
    The node is keyed by (tc_uid, repo_path(file)) — never by the writer's local path."""
    file_path = repo_path(file_path)
    scripts = [dict(s, file_path=file_path) for s in scripts]
    # 🕸️ Cypher: อัปเดตข้อมูล สร้าง property Tags และปรับ is_automated เป็น true
    upsert_query = """
    UNWIND $robot_scripts AS script

    MATCH (tc:TestCase {tc_uid: script.tc_uid})-[:VALIDATES]->(ticket:Ticket {id: $issue_key})

    MERGE (ts:TestScript {tc_uid: script.tc_uid, file_path: script.file_path})
    SET ts.tc_id = script.tc_id
    SET ts.name = script.name,
        ts.raw_text = script.chunk_text,
        ts.embedding = script.embedding,
        ts.tags = script.tags,         // 🏷️ เซฟ Tags ลง Graph
        ts.is_automated = true,        // 🚩 ชูธงว่าสคริปต์นี้คือ Automation
        tc.is_automated = true,        // 🚩 อัปเดตให้ TestCase ฝั่ง Design รู้ตัวว่าโดน Automate แล้ว
        ts.updated_at = timestamp()

    MERGE (ts)-[:IMPLEMENTS]->(tc)
    """

    # Cleanup: ถ้าโดนลบสคริปต์ทิ้ง ต้องปรับให้ TestCase กลับไปเป็น is_automated = false
    # Matched by the script's OWN key (file + card), not through its TestCase: when a row is retired
    # the TestCase is pruned first, and a script reached only through `-[:IMPLEMENTS]->(tc)` could
    # then never be found again — ONODE-58 TC-009 and ONODE-60 TC-016 (retired by ONODE-64, 16 Nov
    # 2026) stayed in the graph as scripts of tests no suite runs, and every round's coverage check
    # said so until a person ran a cleanup tool.
    cleanup_query = """
    MATCH (ts:TestScript {file_path: $file_path})
    WHERE ts.tc_uid STARTS WITH $uid_prefix AND NOT ts.tc_id IN $valid_tc_ids
    OPTIONAL MATCH (ts)-[:IMPLEMENTS]->(tc:TestCase)
    SET tc.is_automated = false
    DETACH DELETE ts
    """

    driver = get_neo4j_driver()
    try:
        with driver.session() as session:
            session.run(upsert_query, issue_key=issue_key, robot_scripts=scripts)
            result = session.run(cleanup_query, uid_prefix=f"{issue_key}::", file_path=file_path,
                                 valid_tc_ids=valid_tc_ids)
            deleted_count = result.consume().counters.nodes_deleted

        logger.info(f"✅ Synced {len(scripts)} script chunks for {issue_key}.")
        return {"success": True,
                "message": f"Successfully synced {len(scripts)} scripts. Deleted {deleted_count} stale."}
    except Exception as e:
        logger.error(f"❌ Neo4j Sync Error: {e}")
        return {"success": False, "error": str(e)}
    finally:
        driver.close()


_SPEC_TEST = re.compile(r"""\btest(?:\.only)?\(\s*([`'"])(.*?)\1""")


def sync_spec_pipeline(issue_key: str, spec_file_path: str) -> dict:
    """A Playwright (or any `test("TC-001 …")`-style) spec → TestScript nodes, exactly like
    sync_robot_pipeline does for a .robot suite. Without it every ONODE case read as NOT automated
    in the KB although its spec was green on main (found 3 Nov 2026)."""
    if not os.path.exists(spec_file_path):
        return {"success": False, "error": f"File not found: {spec_file_path}"}
    try:
        with open(spec_file_path, encoding="utf-8") as f:
            text = f.read()
    except Exception as e:  # noqa: BLE001
        return {"success": False, "error": str(e)}
    hits = list(_SPEC_TEST.finditer(text))
    scripts, valid = [], []
    for n, m in enumerate(hits):
        title = m.group(2)
        tc = re.match(r"\s*(TC-\d+)", title, re.I)
        if not tc:
            continue
        tc_id = tc.group(1).upper()
        chunk = text[m.start(): hits[n + 1].start() if n + 1 < len(hits) else len(text)].strip()
        embedding = get_text_embedding(chunk)
        if not embedding:
            return {"success": False, "error": f"Embedding failed for {tc_id} (embedding service "
                                               f"unavailable?). Aborting sync — no partial data written."}
        valid.append(tc_id)
        scripts.append({"tc_uid": f"{issue_key}::{tc_id}", "tc_id": tc_id, "name": title,
                        "file_path": spec_file_path, "chunk_text": chunk, "embedding": embedding,
                        "tags": []})
    if not scripts:
        return {"success": False, "error": "No test titled 'TC-XXX …' found in the spec."}
    return _write_scripts(issue_key, spec_file_path, scripts, valid)


def sync_flow_pipeline(flow_file_path: str) -> dict:
    """A Maestro flow (`tests/<svc>/<KEY>/<CaseID>.yaml`, ONE file per case) → its TestScript node.
    The card and the case come from the path itself (core/suite_files); the node's text is the
    whole flow. Without it ONODE-14's 11 delivered flows never reached the graph (11 Nov 2026)."""
    from core.suite_files import flow_case
    case = flow_case(flow_file_path)
    if not case:
        return {"success": False, "error": f"Not a Maestro flow path (<KEY>/<CaseID>.yaml): {flow_file_path}"}
    if not os.path.exists(flow_file_path):
        return {"success": False, "error": f"File not found: {flow_file_path}"}
    issue_key, tc_id = case
    try:
        with open(flow_file_path, encoding="utf-8") as f:
            text = f.read()
    except Exception as e:  # noqa: BLE001
        return {"success": False, "error": str(e)}
    name = re.search(r"^name:\s*['\"]?(.+?)['\"]?\s*$", text, re.M)
    embedding = get_text_embedding(text)
    if not embedding:
        return {"success": False, "error": f"Embedding failed for {tc_id} (embedding service "
                                           f"unavailable?). Aborting sync — no partial data written."}
    script = {"tc_uid": f"{issue_key}::{tc_id}", "tc_id": tc_id,
              "name": name.group(1) if name else tc_id, "file_path": flow_file_path,
              "chunk_text": text.strip(), "embedding": embedding, "tags": []}
    return _write_scripts(issue_key, flow_file_path, [script], [tc_id])

# =====================================================================
# 2. 🤖 Pipeline สำหรับไฟล์ Robot Framework (.robot)
# =====================================================================

class TestCaseExtractor(ModelVisitor):
    def __init__(self, file_lines):
        self.test_cases = []
        self.file_lines = file_lines

    def visit_TestCase(self, node):
        start_line = node.lineno - 1
        end_line = node.end_lineno
        chunk_text = "".join(self.file_lines[start_line:end_line]).strip()

        self.test_cases.append({
            "name": node.name,
            "chunk_text": chunk_text
        })
        self.generic_visit(node)


def sync_robot_pipeline(issue_key: str, robot_file_path: str) -> dict:
    if not os.path.exists(robot_file_path):
        return {"success": False, "error": f"File not found: {robot_file_path}"}

    robot_scripts = []
    valid_tc_ids = []

    try:
        with open(robot_file_path, 'r', encoding='utf-8') as f:
            file_lines = f.readlines()

        model = get_model(robot_file_path)
        extractor = TestCaseExtractor(file_lines)
        extractor.visit(model)

        for tc_data in extractor.test_cases:
            tc_name = tc_data["name"]
            chunk_text = tc_data["chunk_text"]

            # 🕵️ 1. หารหัส TC-XXX จากชื่อ หรือ Tags
            tc_id = None
            match_name = re.search(r'(TC-\d+)', tc_name)
            if match_name:
                tc_id = match_name.group(1)
            else:
                match_tags = re.search(r'\[Tags\]\s+.*?(TC-\d+)', chunk_text, re.IGNORECASE)
                if match_tags:
                    tc_id = match_tags.group(1)

            # 🏷️ 2. กวาด Tags ทั้งหมดเก็บเข้าเป็น List
            tags_list = []
            tags_match = re.search(r'\[Tags\](.*)', chunk_text, re.IGNORECASE)
            if tags_match:
                # Robot ใช้ Space 2 เคาะขึ้นไป หรือ Tab ในการแบ่งคำ
                raw_tags = re.split(r'\s{2,}|\t', tags_match.group(1).strip())
                tags_list = [t.strip() for t in raw_tags if t.strip()]

            if tc_id:
                valid_tc_ids.append(tc_id)
                embedding = get_text_embedding(chunk_text)
                if not embedding:
                    return {"success": False,
                            "error": f"Embedding failed for {tc_id} (embedding service unavailable?). "
                                     f"Aborting sync — no partial data written."}

                robot_scripts.append({
                    "tc_uid": f"{issue_key}::{tc_id}",
                    "tc_id": tc_id,
                    "name": tc_name,
                    "file_path": robot_file_path,
                    "chunk_text": chunk_text,
                    "embedding": embedding,
                    "tags": tags_list  # 📌 ส่ง Array ของ Tags เข้าไปด้วย
                })

    except Exception as e:
        logger.error(f"❌ Failed to parse Robot file: {e}")
        return {"success": False, "error": str(e)}

    if not robot_scripts:
        return {"success": False, "error": "No valid TC-XXX found in Robot file."}

    return _write_scripts(issue_key, robot_file_path, robot_scripts, valid_tc_ids)


# if __name__ == "__main__":
#     # Test Run
#     test_csv_path = r"D:\Project\qa-automation-repo\test_designs\SCRUM-30.csv"

#     print("Testing CSV Sync...")
#     result_csv = sync_test_pipeline("SCRUM-30", test_csv_path)
#     print(result_csv)

#     # ถ้ามีไฟล์ .robot เอา Path มาใส่ทดสอบตรงนี้ได้เลยครับ
#     test_robot_path = r"D:\Project\qa-automation-repo\tests\SCRUM-30.robot"
#     print("Testing Robot Sync...")
#     result_robot = sync_robot_pipeline("SCRUM-30", test_robot_path)
#     print(result_robot)

if __name__ == "__main__":
    import sys
    import os

    from core.utils import force_utf8_output
    force_utf8_output()

    # เช็คว่ามีการส่ง Path ของไฟล์มาให้หรือไม่
    if len(sys.argv) < 2:
        print("⚠️ Usage: python -m core.tools.sync_test_pipeline <file_path>")
        print("Example: python -m core.tools.sync_test_pipeline D:\\QA\\SCRUM-30_checkout.robot")
        sys.exit(1)

    file_path = sys.argv[1]
    
    # 1. แกะชื่อไฟล์ออกมาจาก Path (เช่น D:\QA\SCRUM-30_checkout.robot -> SCRUM-30_checkout.robot)
    base_name = os.path.basename(file_path)
    
    # 2. ใช้ Regex นักสืบ ดึง Key ออกมา (ค้นหาตัวอักษรพิมพ์ใหญ่ ตามด้วยขีดและตัวเลข)
    match = re.search(rf"({TICKET_KEY})", base_name)
    
    if not match:
        print(f"❌ Error: ไม่พบ Jira Ticket Key ในชื่อไฟล์ '{base_name}'")
        print("กรุณาตั้งชื่อไฟล์ให้มีรหัสตั๋ว เช่น SCRUM-30_filename.robot")
        sys.exit(1)
        
    issue_key = match.group(1) # จะได้คำว่า 'SCRUM-30'
    print(f"🎯 Extracted Issue Key: {issue_key}")
    
    # 3. ตรวจสอบนามสกุลไฟล์ แล้วเรียกฟังก์ชันให้ถูกตัว
    if file_path.lower().endswith('.csv'):
        print(f"📊 Starting CSV Sync for {issue_key}...")
        result = sync_test_pipeline(issue_key, file_path)
        print(result)
        
    elif file_path.lower().endswith('.robot'):
        print(f"🤖 Starting Robot Sync for {issue_key}...")
        result = sync_robot_pipeline(issue_key, file_path)
        print(result)
        
    else:
        print(f"❌ Error: ไม่รองรับไฟล์นามสกุลนี้ ({file_path}) รองรับแค่ .csv และ .robot")