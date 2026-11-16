import core.network_fix
import os
import sys
import json
import logging
import subprocess
import ast
import re
from pathlib import Path
from neo4j import GraphDatabase
# langchain_text_splitters ย้ายไป import ในฟังก์ชันที่ใช้ (จุดเดียว) — ที่ระดับโมดูลมันลาก
# langchain_core→transformers เข้ามา ~7 วินาทีทุก process และทำ MCP tool call แรกค้างเมื่อ
# import เกิดใน worker thread ใต้ event loop (2026-08-22)

# Import internal modules

from core.config import settings
from core.llm_client import query_qwen_with_retry, get_text_embedding

# ตั้งค่า Logger
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s: %(message)s')
logger = logging.getLogger("SyncPipeline")

# This pipeline IS Apollo's work — see the same note in tools/sync_jira_pipeline.py. Claiming the
# identity here means a direct call cannot land its LLM usage in the anonymous "Common" bucket,
# and cannot pick the wrong model. A caller that already chose an identity keeps it.
from core.config import settings  # noqa: E402

# "Common" is the DEFAULT the thread-local returns when nobody set a name — it is truthy, so a
# plain falsy check never fires. Claim Apollo unless a caller genuinely chose something else.
if getattr(settings, "CURRENT_AGENT_NAME", None) in (None, "", "Common"):
    settings.CURRENT_AGENT_NAME = "Apollo"


# Ingestion binds every CodeNode to its epic with `MERGE (e:Ticket {id: $epic_key})`, which CREATES
# the ticket when it is not there. A caller who typed the project prefix — "PLRS" instead of
# "PLRS-1" — therefore got a brand-new Ticket node and a silent success. That happened: 64 CodeNodes
# from the app repo (bookings.py, pages.py, the overnight tests) ended up under a Ticket called
# "PLRS" that no Jira issue matches, so impact analysis from the real cards could never reach them.
# Nothing failed, nothing logged — the graph just quietly grew a second, unreachable home for code.
from core.card_keys import CARD_KEY as _EPIC_KEY_RE  # noqa: E402 — one definition for every writer


def validate_epic_key(epic_key: str) -> str:
    """Return epic_key, or raise ValueError if it cannot be a real ticket.

    Checked before any write: the shape must be PROJ-123, and the ticket must already exist in
    the graph. Existence is what catches the typo that shape alone cannot — "PLRS-999" is
    well-formed and still nobody's ticket.
    """
    key = (epic_key or "").strip()
    if not _EPIC_KEY_RE.match(key):
        raise ValueError(
            f"epic_key '{epic_key}' is not an issue key. Expected PROJ-123 (e.g. PLRS-1) — a bare "
            f"project prefix would create a Ticket node that no Jira issue matches.")
    driver = GraphDatabase.driver(settings.NEO4J_URI,
                                  auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))
    try:
        with driver.session() as session:
            rec = session.run("MATCH (t:Ticket {id: $k}) RETURN t.type AS type", k=key).single()
    finally:
        driver.close()
    if rec is None:
        raise ValueError(
            f"epic_key '{key}' is not in the knowledge graph. Sync the ticket first "
            f"(python -m tools.sync_jira_pipeline {key}) — otherwise this run would invent it.")
    # 12 Nov 2026: code is bound to the project's EPIC, never to a card. ONODE's code had been
    # bound to Story cards (up to 21 each), which the exact-match pass reads the CHILDREN of —
    # it found Design subtasks, never the cards. core.project_epic says which epic.
    if (rec["type"] or "") != "Epic":
        raise ValueError(
            f"epic_key '{key}' is a {rec['type'] or 'ticket of no type'}, not an Epic. A project's "
            f"code belongs to its epic (core.project_epic.code_epic); a card reaches code through "
            f"IMPLEMENTS, never BELONGS_TO.")
    return key


def epic_children_warning(epic_key: str) -> str:
    """SCRUM-41: syncing code into an epic with no child tickets yet deserves a heads-up.

    The correct order is epic → tickets → code: the auto-mapper can only link IMPLEMENTS to
    tickets that are already in the graph. Since SCRUM-43(b), ticket sync backfills the misses,
    so this is a warning, not a block — but silence here is what made the original hole
    invisible. Returns "" when the epic has children (or when the graph cannot answer).
    """
    try:
        driver = GraphDatabase.driver(settings.NEO4J_URI,
                                      auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))
        with driver:
            with driver.session() as session:
                n = session.run(
                    "MATCH (t:Ticket)-[:HAS_PARENT]->(:Ticket {id: $k}) RETURN count(t) AS n",
                    k=epic_key).single()["n"]
        if n == 0:
            return (f"⚠️ epic {epic_key} ยังไม่มีตั๋วลูกในกราฟ — เส้น IMPLEMENTS จะยังไม่เกิดตอนนี้ "
                    f"(ลำดับที่ถูกคือ epic → tickets → code; ตั๋วที่ sync ทีหลังจะ backfill ให้)")
        return ""
    except Exception:
        return ""  # ตอบไม่ได้ = ไม่เตือน — คำเตือนพลาดดีกว่า sync ล้มเพราะเช็คเสริม


# ========================= CODE INGESTOR FUNCTIONS =========================
class PythonCodeVisitor(ast.NodeVisitor):
    def __init__(self, file_path, source_code, epic_key):
        # resolve เป็น absolute เสมอ — path แบบ relative ทำให้ MERGE สร้าง node ซ้ำ (node_id คนละค่า ไฟล์เดียวกัน)
        self.file_path = str(Path(file_path).resolve())
        self.source_code = source_code
        self.epic_key = epic_key
        self.extracted_data = []
        # SCRUM-43: เทสใน class (unittest-style, method ไม่ได้ขึ้นต้น test_) ระบุความเป็นเทสได้จาก
        # ชื่อ class เท่านั้น — ไม่เก็บ parent ไว้ เส้น VALIDATES จะเกิดได้แค่ครึ่งเดียว
        self._class_stack = []

    def visit_FunctionDef(self, node):
        func_name = node.name
        docstring = ast.get_docstring(node)
        try:
            raw_code = ast.get_source_segment(self.source_code, node)
        except Exception:
            raw_code = ""

        calls = []
        for child in ast.walk(node):
            if isinstance(child, ast.Call):
                if isinstance(child.func, ast.Name):
                    call_name = child.func.id
                elif isinstance(child.func, ast.Attribute):
                    call_name = child.func.attr
                else:
                    continue
                # FastAPI Depends(get_db): การเรียกจริงคือ get_db — เก็บ 'Depends' อย่างเดียว
                # จะทำให้ dependency หายจาก call graph
                if call_name == "Depends" and child.args and isinstance(child.args[0], ast.Name):
                    calls.append(child.args[0].id)
                else:
                    calls.append(call_name)

        self.extracted_data.append({
            "type": "function",
            "name": func_name,
            "file_path": self.file_path,
            "epic_key": self.epic_key,
            "parent_class": self._class_stack[-1] if self._class_stack else "",
            "docstring": docstring.strip() if docstring else "",
            "code_snippet": raw_code,
            "calls": list(set(calls)),
            # SCRUM-51: reference ต้องพาไปถึงบรรทัด ไม่ใช่แค่ไฟล์ — ไฟล์ 800 บรรทัดที่รู้แค่ชื่อ
            # ฟังก์ชันยังต้องไล่หาเอง
            "lineno": node.lineno,
            "end_lineno": getattr(node, "end_lineno", None) or node.lineno,
        })
        self.generic_visit(node)

    # async def ใช้ node คนละชนิด (AsyncFunctionDef) — ไม่ผูกไว้จะทำให้ endpoint FastAPI หายจาก graph ทั้งหมด
    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        docstring = ast.get_docstring(node)
        # ผูก class -> method เป็นเส้น CALLS: method ที่ framework เรียกให้ (เช่น Pydantic
        # @field_validator) ไม่มีใครเรียกตรงๆ ใน AST — ถ้าไม่ผูกไว้ impact trace จะมองว่า orphan
        method_names = [child.name for child in node.body
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))]
        self.extracted_data.append({
            "type": "class",
            "name": node.name,
            "file_path": self.file_path,
            "epic_key": self.epic_key,
            "parent_class": "",
            "docstring": docstring.strip() if docstring else "",
            "code_snippet": f"class {node.name}: ...",
            "calls": method_names,
            "lineno": node.lineno,
            "end_lineno": getattr(node, "end_lineno", None) or node.lineno,
        })
        self._class_stack.append(node.name)
        self.generic_visit(node)
        self._class_stack.pop()


# ── SCRUM-40: ค่าคงที่ระดับโมดูล + คอมเมนต์เหตุผลเหนือมัน ───────────────────
# เลข MATCH_FLOOR = 0.42 ไร้ความหมายถ้ากราฟไม่รู้ว่า "วัดมาจาก sample 300 คู่" — คอมเมนต์
# ที่นั่งติดกับ assignment คือ rationale เพียงแหล่งเดียวของตัวเลขพวกนี้ เก็บเป็น node ชนิด
# constant พร้อมค่า แล้วผูกกับฟังก์ชันที่อ้างถึง เพื่อให้ถามจากพฤติกรรมเจอตัวเลข และกลับกัน

_CONST_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


def _comment_block_above(lines: list, lineno_0: int, marker: str) -> str:
    """คอมเมนต์บรรทัดติดกันที่จบชิดเหนือ assignment (ขึ้นบรรทัดใหม่ด้วย marker เดิมนับต่อเนื่อง)"""
    out = []
    i = lineno_0 - 1
    while i >= 0 and lines[i].strip().startswith(marker):
        out.append(lines[i].strip().lstrip(marker).strip())
        i -= 1
    return " ".join(reversed(out))


def _trailing_comment(line: str, marker: str) -> str:
    # ตัดหยาบๆ ที่ marker แรกนอกเหตุผลว่าอยู่ใน string — พอสำหรับ rationale (ผิดได้แค่กรณี
    # ค่าคงที่เป็น string ที่มี marker ข้างใน ซึ่งอ่านออกจาก code_snippet ได้อยู่ดี)
    if marker in line:
        return line.split(marker, 1)[1].strip()
    return ""


def extract_python_constants(source_code: str, tree, file_path: str, epic_key: str) -> list:
    lines = source_code.splitlines()
    resolved = str(Path(file_path).resolve())
    constants = []
    for node in tree.body:  # เฉพาะระดับโมดูล — ค่าคงที่ในคลาส/ฟังก์ชันไม่ใช่ contract ของระบบ
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) \
                and node.value is not None:
            name = node.target.id
        else:
            continue
        if not _CONST_NAME_RE.match(name):
            continue
        try:
            value_src = ast.get_source_segment(source_code, node.value) or ""
        except Exception:
            value_src = ""
        assign_line = lines[node.lineno - 1] if node.lineno - 1 < len(lines) else ""
        rationale = (_comment_block_above(lines, node.lineno - 1, "#")
                     or _trailing_comment(assign_line, "#"))
        constants.append({
            "type": "constant",
            "name": name,
            "file_path": resolved,
            "epic_key": epic_key,
            "parent_class": "",
            "docstring": rationale,
            "value": value_src[:500],
            # cap snippet ด้วย — ค่าคงที่บรรทัดยักษ์ (base64/JSON dump) เคยลาก 6.2MB เข้า
            # chunk+embedding ทั้งก้อน; 500 ตัวอักษรพอสำหรับอ่าน ตัวเต็มอยู่ในไฟล์เสมอ
            "code_snippet": assign_line.strip()[:500],
            "calls": [],
            "lineno": node.lineno,
            "end_lineno": getattr(node, "end_lineno", None) or node.lineno,
        })
    return constants


def _attach_constant_references(entries: list) -> list:
    """ฟังก์ชันที่เอ่ยชื่อค่าคงที่ (ในไฟล์เดียวกัน) ได้ references ไว้ให้ ingest สร้างเส้น"""
    const_names = [e["name"] for e in entries if e["type"] == "constant"]
    if not const_names:
        return entries
    for e in entries:
        if e["type"] not in ("function", "class"):
            continue
        snippet = e.get("code_snippet") or ""
        refs = [c for c in const_names
                if re.search(r"(?<![A-Za-z0-9_])" + re.escape(c) + r"(?![A-Za-z0-9_])", snippet)]
        if refs:
            e["references"] = refs
    return entries


# ── module header: ความรู้ระดับ "ทำไมไฟล์นี้ถึงมีอยู่" (เกิดจาก DecoLens 18 ส.ค.) ──
# catalog/sanitary.py อธิบายไว้ 12 บรรทัดแรกว่าทำไมตั้งใจไม่สต๊อกสุขภัณฑ์จนถึง v27 — แต่มันเป็น
# คอมเมนต์ลอยเหนือ import ไม่เกาะ class/function/constant ตัวไหน เลยหายจากกราฟทั้งก้อน
# (ต่างจาก rationale ของค่าคงที่ที่รอดเพราะนั่งติด assignment) — เก็บเป็น node ชนิด module ต่อไฟล์

def _module_header_text(source_code: str, tree=None) -> str:
    """docstring ของโมดูล + บล็อกคอมเมนต์หัวไฟล์ก่อนโค้ดบรรทัดแรก"""
    parts = []
    scan_from = 0
    if tree is not None:
        doc = ast.get_docstring(tree)
        if doc:
            parts.append(doc.strip())
            # คอมเมนต์หัวไฟล์อาจตามหลัง docstring — เริ่มสแกนต่อจากบรรทัดที่ docstring จบ
            scan_from = getattr(tree.body[0], "end_lineno", 0) if tree.body else 0
    header_lines = []
    for line in source_code.splitlines()[scan_from:]:
        s = line.strip()
        if s.startswith("#!") or (s.startswith("#") and "coding" in s[:24]):
            continue  # shebang / encoding ไม่ใช่ความรู้
        if s.startswith("#"):
            header_lines.append(s.lstrip("#").strip())
        elif s == "":
            if header_lines:
                break  # จบบล็อกหัวไฟล์ (บรรทัดว่างหลังคอมเมนต์ = ตัดจบ กันลากคอมเมนต์กลางไฟล์)
            continue
        else:
            break  # เจอโค้ด — คอมเมนต์หลังจากนี้เป็นของ statement ไม่ใช่ของไฟล์
    if header_lines:
        parts.append("\n".join(header_lines))
    return "\n\n".join(parts).strip()


def _module_node(header: str, file_path: str, epic_key: str) -> dict:
    return {
        "type": "module",
        # ใช้ชื่อไฟล์เต็ม (มีนามสกุล) — ชนกับชื่อฟังก์ชันใน node_id ไม่ได้ และคนถามมักพิมพ์ชื่อไฟล์
        "name": Path(file_path).name,
        "file_path": str(Path(file_path).resolve()),
        "epic_key": epic_key,
        "parent_class": "",
        "docstring": header,
        "code_snippet": header[:2000],
        "calls": [],
        "lineno": 1,  # หัวไฟล์เริ่มบรรทัดแรกเสมอ
        "end_lineno": header.count("\n") + 1,
    }


def parse_python_file(file_path, epic_key):
    try:
        with open(file_path, "r", encoding="utf-8") as file:
            source_code = file.read()
        tree = ast.parse(source_code)
        visitor = PythonCodeVisitor(file_path, source_code, epic_key)
        visitor.visit(tree)
        entries = visitor.extracted_data
        entries.extend(extract_python_constants(source_code, tree, file_path, epic_key))
        header = _module_header_text(source_code, tree)
        if header:
            entries.append(_module_node(header, file_path, epic_key))
        return _attach_constant_references(entries)
    except Exception as e:
        logger.warning(f"⚠️ ข้ามไฟล์ {file_path} เนื่องจาก Parse ไม่ผ่าน: {e}")
        return []


# ── SCRUM-39: JavaScript / Markdown ─────────────────────────────────────────
# DecoLens keeps its business rules in webapp/js (~2,000 บรรทัด) — an ingester that reads only
# Python answered "ไม่มีอะไรในไฟล์นี้" for all of it. Regex-level extraction is the deliberate
# floor the card asks for (declaration/arrow/export) — ไม่ใช่ parser เต็มรูป แต่พอให้กราฟเห็น.

_JS_FUNC_DECL = re.compile(
    # `function pick<T>(...)` — generic parameter list คั่นระหว่างชื่อกับวงเล็บได้ ถ้าไม่ยอมรับ
    # ฟังก์ชัน generic จะไม่กลายเป็นโหนดเลยแม้แต่ชื่อ (หายเงียบ ไม่ใช่แค่เนื้อขาด)
    r"^[ \t]*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)"
    r"\s*(?:<[^>\n]*>)?\s*\(",
    re.MULTILINE)
# MVPitch: TS เขียน `const Foo: React.FC<Props> = (...) => {}` และ `= (a: X): Y => {}` —
# annotation คั่นได้ทั้งหน้าและหลังวงเล็บ ถ้าไม่ยอมรับ component ทั้งแอปจะหายจากกราฟเงียบๆ
_JS_ARROW = re.compile(
    r"^[ \t]*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*"
    r"(?::\s*[^=\n]+?)?\s*=\s*"
    r"(?:async\s*)?(?:\([^)\n]*\)|[A-Za-z_$][\w$]*)\s*(?::\s*[^=\n]+?)?\s*=>",
    re.MULTILINE)
_JS_FUNC_EXPR = re.compile(
    r"^[ \t]*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?function\b",
    re.MULTILINE)
# `return function overallForIds(...) {` — factory ที่คืนฟังก์ชันมีชื่อ ตัวนี้ไม่ได้เริ่มบรรทัด
# ด้วยคำว่า function จึงหลุดจาก _JS_FUNC_DECL ที่ยึดหัวบรรทัด แล้ว "หายทั้งตัว" ไม่ใช่แค่เนื้อขาด
# (เจอตอน MVPitch รวบ overallForIds สองตัวเป็น factory ตัวเดียว — ของที่เพิ่งแก้ให้ดีขึ้น
#  กลับหายจากกราฟ เพราะเปลี่ยนรูปการประกาศ)
_JS_FUNC_RETURNED = re.compile(
    r"\breturn\s+(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*(?:<[^>\n]*>)?\s*\(")

# คำที่ตามด้วย ( แต่ไม่ใช่การเรียกฟังก์ชัน
_JS_KEYWORDS = {"if", "for", "while", "switch", "catch", "function", "return", "typeof",
                "new", "await", "async", "else", "do", "in", "of", "delete", "void", "throw"}


# หน้าเพจของ Next.js เขียนยาวเกิน 20,000 ตัวอักษรได้จริง (GroupDetailPage ของ MVPitch)
# เพดานเดิมตัดกลาง แล้วได้ snippet ที่ปีกกาไม่สมดุล — เข้ากราฟครบแต่โครงพัง
MAX_BODY_SCAN = 60000


def _body_brace(source: str, start: int, limit: int = 4000) -> int:
    """ตำแหน่ง { ที่เปิด body จริง — ไม่ใช่ปีกกาที่อยู่ในลายเซ็น

    ลายเซ็นสมัยใหม่มีปีกกาได้สองที่ และทั้งคู่ไม่ใช่ body:
      - destructured parameter — `function GroupPlanSelect({ groupId, currentPlan }: Props) {`
      - object literal ใน return type — `): Promise<{ error?: string }> {`
    ปีกกาแรกที่ find() เจอคือของลายเซ็นทั้งคู่ และมันปิดก่อนถึง body → snippet ที่ได้มีแต่
    ลายเซ็นเปล่า วัดจริงบน MVPitch: EditClubForm ไฟล์ 225 บรรทัด เก็บเข้ากราฟได้ 1 บรรทัด
    และ updateGroupPlan (ตัวที่ทำให้ downgrade พังใน MVPIT-2) ได้ 27-30 จากของจริง 27-44

    กติกา: body brace = { ตัวแรกที่ทุก depth เป็นศูนย์ทั้ง () <> [] และอยู่ *หลัง* วงเล็บ
    พารามิเตอร์ปิดครบแล้ว — ครอบทั้งสองเคสในกฎเดียว ส่วน arrow ที่ไม่มีวงเล็บเลย
    (`x => {`) ไม่ต้องรอวงเล็บปิด
    """
    paren = angle = square = 0
    opened_params = False
    closed_params = True                      # ไม่มีวงเล็บเลยก็ถือว่าผ่านแล้ว
    for i in range(start, min(len(source), start + limit)):
        ch = source[i]
        if ch == "(":
            if not opened_params:
                opened_params, closed_params = True, False
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
            if paren == 0:
                closed_params = True
        elif ch == "[":
            square += 1
        elif ch == "]":
            square = max(0, square - 1)
        elif ch == "<":
            angle += 1
        elif ch == ">":
            angle = max(0, angle - 1)         # `=>` ก็ลดลงมาที่ 0 เหมือนกัน ไม่กระทบ
        elif ch == "{" and closed_params and angle == 0 and square == 0:
            # ปล่อย depth ของ paren ตรงนี้โดยตั้งใจ: `=> ({` คือ arrow ที่คืน object literal
            # ปีกกานั้นคือเนื้อของมันจริงๆ ส่วนช่วงก่อนพารามิเตอร์ปิด paren ยังคุมอยู่
            return i
    return -1


# ── ด่านจับ snippet ที่ "เข้าครบแต่ว่างเปล่า" ────────────────────────────────
# บั๊กสองตัวข้างบนเป็นตระกูลเดียวกัน (brace matcher หยิบปีกกาผิดตัว) และไม่มีสัญญาณเตือนเลย:
# โหนดเข้าครบ มีชื่อ มี summary มี embedding — ตอบอะไรไม่ได้เท่านั้นเอง
# ด่านนี้จับที่ "อาการ" ไม่ใช่ที่สาเหตุ จึงจับตัวถัดไปในตระกูลนี้ได้โดยไม่ต้องรู้จักมันล่วงหน้า
_HOLLOW_MIN_LINES = 2

# ภาษาที่ตัดขอบเขตด้วย "การย่อหน้า" ไม่ใช่ปีกกา — ด่านนับปีกกาใน hollow_snippet_reason
# ใช้กับภาษาพวกนี้ไม่ได้เลย เพราะ body ที่ครบถ้วนก็ไม่มีปีกกาสักตัว
# ⚠️ เพิ่มภาษาใหม่เข้า SUPPORTED_EXTENSIONS เมื่อไหร่ ต้องถามก่อนว่ามันใช้ปีกกาหรือย่อหน้า
# แล้วต่อท้ายที่นี่ด้วย — GDScript เข้ามาตอน b7b5241 โดยไม่ได้แวะตรงนี้ ผลคือฟังก์ชัน
# บรรทัดเดียวของ Godot โดนเตือนว่า "เหลือแค่ลายเซ็น" ทั้งที่ body อยู่ครบ
# (วัด 20 ต.ค. 2026 บน secret_of_babylon_II: เตือน 10 ตัว เป็น false positive ทั้ง 10)
_INDENT_SCOPED_SUFFIXES = {".py", ".gd"}

# ของที่ "ไม่มีอยู่" ตรวจไม่เจอว่าหายไป — hollow_snippet_reason จับได้แต่โหนดที่เกิดแล้วเนื้อขาด
# ส่วนฟังก์ชัน generic ที่ regex ไม่รับ (`function pick<T>(`) ไม่เกิดโหนดเลยแม้แต่ชื่อ
# ด่านนี้จึงนับ "จำนวนประกาศที่ตาเปล่ามองเห็น" เทียบกับจำนวนโหนดที่ parser สร้างได้จริง
_DECL_COUNTERS = {
    ".py": re.compile(r"^[ \t]*(?:async\s+)?def\s+\w+|^[ \t]*class\s+\w+", re.MULTILINE),
    # จงใจนับเฉพาะคำว่า function: arrow นับไม่ได้เพราะ `arr.map((p) => p.id)` ก็เข้าข่าย
    # แล้วด่านจะเตือน 63 ไฟล์ทั้งที่ไม่มีอะไรผิด — ด่านที่เตือนลอยๆ คือด่านที่ไม่มีใครอ่าน
    # จงใจ "ไม่" ยึดหัวบรรทัดแบบ regex ของ parser: ตัวนับที่ใช้แพตเทิร์นเดียวกับ parser จะ
    # ตาบอดจุดเดียวกัน แล้วยืนยันความผิดของตัวเองว่าถูก — ด่านนับต้องมองกว้างกว่าของที่มันตรวจ
    ".ts": re.compile(r"\bfunction\s+\w+\s*[(<]", re.MULTILINE),
}
_DECL_COUNTERS[".gd"] = re.compile(r"\bfunc\s+\w+\s*\(", re.MULTILINE)
_DECL_COUNTERS[".tsx"] = _DECL_COUNTERS[".js"] = _DECL_COUNTERS[".jsx"] = _DECL_COUNTERS[".mjs"] = \
    _DECL_COUNTERS[".ts"]


def missing_symbol_gap(file_path, nodes: list) -> str:
    """ประกาศที่นับด้วยตาเปล่ามีกี่ตัว เทียบกับโหนดที่ parser สร้างได้ — ต่างกันมาก = มีของหาย"""
    counter = _DECL_COUNTERS.get(Path(file_path).suffix.lower())
    if not counter:
        return ""
    if data_file_reason(file_path):
        return ""       # ไฟล์ที่ด่านข้อมูลกันไว้ตั้งใจให้ได้ 0 โหนด ไม่ใช่ของหาย (og-font.ts)
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            declared = len(counter.findall(f.read()))
    except Exception:
        return ""
    built = sum(1 for n in nodes if n.get("type") in ("function", "class"))
    if declared and built < declared:
        return f"เห็นประกาศ {declared} ตัว แต่สร้างโหนดได้ {built} — น่าจะมีรูปแบบที่ parser ไม่รับ"
    return ""


def hollow_snippet_reason(node: dict) -> str:
    """บอกว่าโหนดฟังก์ชัน/คลาสนี้ได้ snippet ที่ว่างผิดปกติหรือไม่ (คืน "" ถ้าปกติ)"""
    if node.get("type") not in ("function", "class", "struct", "union", "enum", "interface"):
        return ""
    snippet = node.get("code_snippet") or ""
    if not snippet.strip():
        return "snippet ว่างเปล่า"

    # ด่านที่ไม่ผูกกับภาษา: โหนดประกาศช่วงบรรทัดของตัวเองไว้ ถ้าเนื้อที่เก็บได้สั้นกว่าช่วงนั้น
    # แปลว่ามันถูกตัด ไม่ว่าจะเพราะเหตุใด — ใช้ได้กับทุกภาษาเพราะไม่ได้อ่านไวยากรณ์เลย
    # เฉพาะ function: โหนด class/struct/interface เก็บแค่หัวโดยตั้งใจ (method เป็นโหนดแยกที่มี
    # parent_class ชี้กลับมา) ช่วงบรรทัดของมันยาวกว่าเนื้อที่เก็บจึงเป็นเรื่องปกติ ไม่ใช่ของขาด
    span = ((node.get("end_lineno") or 0) - (node.get("lineno") or 0) + 1
            if node.get("type") == "function" else 1)
    got = snippet.count("\n") + 1
    if span > 1 and got < span:
        return f"เก็บได้ {got} บรรทัดจากช่วงที่ประกาศไว้ {span} บรรทัด"

    # ด่านที่เหลืออ่าน "ความสมดุลของปีกกา" ซึ่งเป็นสัญญาณของภาษาที่ใช้ปีกกาเท่านั้น
    # ภาษาที่ย่อหน้าตัดขอบเขต (ดู _INDENT_SCOPED_SUFFIXES) ตกด่านนี้ทันทีทั้งที่ของครบ —
    # `def f(x):\n    return x` หรือ `func f() -> bool:\n\treturn x` สองบรรทัดคือของสมบูรณ์
    # และปีกกาที่โผล่มาคือ dict literal ไม่ใช่โครงสร้างของ body
    # ด่านภาษากลางข้างบน (span เทียบ got) ยังคุมภาษาพวกนี้อยู่ จึงไม่ได้ปล่อยผ่านฟรี
    if Path(node.get("file_path") or "").suffix.lower() in _INDENT_SCOPED_SUFFIXES:
        return ""
    if snippet.count("\n") + 1 <= _HOLLOW_MIN_LINES and snippet.count("{") == 0:
        # `const px = (i: number) => ML + (i / (N - 1)) * PW;` จบสมบูรณ์ในบรรทัดเดียว —
        # arrow แบบ expression ไม่มีปีกกา body ตั้งแต่ต้น ไม่ใช่ของที่ถูกตัด
        if "=>" in snippet and snippet.rstrip().endswith((";", ",")):
            return ""
        return f"snippet เหลือแค่ลายเซ็น ({snippet.count(chr(10)) + 1} บรรทัด ไม่มี body)"
    if snippet.count("{") != snippet.count("}"):
        return f"ปีกกาไม่สมดุล ({snippet.count('{')} เปิด {snippet.count('}')} ปิด)"
    return ""


def _expression_end(source: str, start: int, limit: int = 4000) -> int:
    """ท้าย statement ของ expression: ; ตัวแรกที่ทุกวงเล็บปิดครบ (ไม่เจอ = จบที่บรรทัด)"""
    depth = 0
    for i in range(start, min(len(source), start + limit)):
        ch = source[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth < 0:                     # ปีกกาของ scope ข้างนอก — เลยขอบเขตแล้ว
                break
        elif ch == ";" and depth == 0:
            return i + 1
    end = source.find("\n", start)
    return end if end != -1 else len(source)


def _js_snippet(source: str, start: int) -> str:
    """ตัด snippet จากจุดประกาศ: brace-match ถ้ามี body, จบ statement ถ้าเป็น arrow บรรทัดเดียว"""
    brace = _body_brace(source, start)
    newline = source.find("\n", start)
    # arrow แบบ expression ไม่มี { — จบที่ ; ของ statement ไม่ใช่จบที่บรรทัด
    # เพราะ expression กระจายหลายบรรทัดได้: `=> [\n  ox + ...,\n  oy + ...,\n];`
    # หรือ ternary ที่ขึ้นบรรทัดใหม่ ถ้าตัดที่บรรทัดแรกจะเหลือแต่ลายเซ็น
    if brace == -1 or (newline != -1 and brace > newline and "=>" in source[start:newline]):
        return source[start:_expression_end(source, start)]
    depth = 0
    for i in range(brace, min(len(source), brace + MAX_BODY_SCAN)):
        if source[i] == "{":
            depth += 1
        elif source[i] == "}":
            depth -= 1
            if depth == 0:
                return source[start:i + 1]
    return source[start:brace + 2000]  # brace ไม่ปิด (ไฟล์พัง) — เอาเท่าที่มี


def _js_docblock(source: str, start: int) -> str:
    """JSDoc /** ... */ ที่จบไม่เกิน 2 บรรทัดเหนือจุดประกาศ"""
    head = source[:start]
    m = re.search(r"/\*\*(.*?)\*/\s*$", head, re.DOTALL)
    if m and head[m.end():].count("\n") <= 2:
        return re.sub(r"^\s*\*\s?", "", m.group(1).strip(), flags=re.MULTILINE).strip()
    return ""


def parse_js_file(file_path, epic_key):
    try:
        with open(file_path, "r", encoding="utf-8") as file:
            source = file.read()
    except Exception as e:
        logger.warning(f"⚠️ ข้ามไฟล์ {file_path} อ่านไม่ได้: {e}")
        return []

    resolved = str(Path(file_path).resolve())
    # dedup ด้วย "ตำแหน่ง" ไม่ใช่ "ชื่อ": ชื่อซ้ำในไฟล์เดียวเกิดได้จริงกับ helper ในสโคปคนละอัน
    # (ratings.ts มี overallForIds สองตัว คนละฟังก์ชันแม่) การ dedup ด้วยชื่อทำให้ตัวหลังหายเงียบ
    # ส่วนตำแหน่งซ้ำคือฟังก์ชันเดียวที่เข้าเงื่อนไข pattern มากกว่าหนึ่งอัน — อันนั้นต้องกันจริง
    extracted, seen_pos, used_names = [], set(), {}
    for pattern in (_JS_FUNC_DECL, _JS_FUNC_EXPR, _JS_ARROW, _JS_FUNC_RETURNED):
        for m in pattern.finditer(source):
            if m.start() in seen_pos:
                continue
            seen_pos.add(m.start())
            name = m.group(1)
            n = used_names.get(name, 0)
            used_names[name] = n + 1
            name = name if n == 0 else f"{name} ({n + 1})"
            snippet = _js_snippet(source, m.start())
            calls = {c for c in re.findall(r"([A-Za-z_$][\w$]*)\s*\(", snippet)
                     if c not in _JS_KEYWORDS and c != name}
            lineno = source[:m.start()].count("\n") + 1
            extracted.append({
                "type": "function",
                "name": name,
                "file_path": resolved,
                "epic_key": epic_key,
                "parent_class": "",
                "docstring": _js_docblock(source, m.start()),
                "code_snippet": snippet,
                "calls": sorted(calls),
                "lineno": lineno,
                "end_lineno": lineno + snippet.count("\n"),
            })
    extracted.extend(extract_js_constants(source, file_path, epic_key))
    extracted.extend(extract_imports(source, file_path, epic_key))
    header = _js_module_header(source)
    if header:
        extracted.append(_module_node(header, file_path, epic_key))
    return _attach_constant_references(extracted)


def _js_module_header(source: str) -> str:
    """คอมเมนต์หัวไฟล์ JS: /* */ ก้อนแรกสุด หรือบล็อก // นำไฟล์ ก่อนโค้ดบรรทัดแรก

    ข้อยกเว้นสำคัญ: /** */ ที่นั่ง "ติด" ประกาศตัวแรก (ไม่มีบรรทัดว่างคั่น) คือ docblock ของ
    symbol นั้น ไม่ใช่ header ของไฟล์ — ไม่งั้นทุกไฟล์ที่เปิดด้วย JSDoc ของฟังก์ชันแรกจะได้
    module node ปลอมที่เนื้อหาซ้ำกับ docstring ของฟังก์ชัน
    """
    m = re.match(r"\s*/\*+(.*?)\*/[ \t]*\n?", source, re.DOTALL)
    if m:
        rest_lines = source[m.end():].splitlines()
        idx = next((i for i, ln in enumerate(rest_lines) if ln.strip()), None)
        glued_decl = (idx == 0 and re.match(
            r"(export\s+)?(async\s+)?(function|const|let|var|class)\b", rest_lines[0].strip()))
        if not glued_decl:
            return re.sub(r"^\s*\*\s?", "", m.group(1).strip(), flags=re.MULTILINE).strip()
        return ""
    lines = []
    for line in source.splitlines():
        s = line.strip()
        if s.startswith("//"):
            lines.append(s.lstrip("/").strip())
        elif s == "":
            if lines:
                break
            continue
        else:
            break
    return "\n".join(lines).strip()


_JS_CONST = re.compile(
    r"^[ \t]*(?:export\s+)?const\s+([A-Z][A-Z0-9_]*)\s*=\s*([^\n;]+)", re.MULTILINE)


def extract_js_constants(source: str, file_path: str, epic_key: str) -> list:
    """SCRUM-40 ฝั่ง JS: const UPPER_CASE ระดับโมดูล + คอมเมนต์ // หรือ /* */ เหนือมัน"""
    lines = source.splitlines()
    resolved = str(Path(file_path).resolve())
    constants = []
    for m in _JS_CONST.finditer(source):
        name, value = m.group(1), m.group(2).strip()
        # const UPPER ที่เป็นฟังก์ชันถูกเก็บเป็น function node ไปแล้ว — ไม่นับซ้ำเป็นค่าคงที่
        if "=>" in value or value.startswith("function"):
            continue
        lineno_0 = source[:m.start()].count("\n")
        rationale = (_comment_block_above(lines, lineno_0, "//")
                     or _js_docblock(source, m.start())
                     or _trailing_comment(lines[lineno_0], "//"))
        constants.append({
            "type": "constant",
            "name": name,
            "file_path": resolved,
            "epic_key": epic_key,
            "parent_class": "",
            "docstring": rationale,
            "value": value.rstrip(";")[:500],
            "code_snippet": lines[lineno_0].strip()[:500],  # กันบรรทัดยักษ์ — เหตุผลเดียวกับฝั่ง py
            "calls": [],
            "lineno": lineno_0 + 1,
            "end_lineno": lineno_0 + 1,
        })
    return constants


_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+)$", re.MULTILINE)


_TS_TYPE_DECL = re.compile(
    r"^[ \t]*(?:export\s+)?(?:declare\s+)?(interface|type|enum)\s+([A-Za-z_$][\w$]*)",
    re.MULTILINE)


def _ts_decl_snippet(source: str, start: int) -> str:
    """interface/enum จบด้วย brace-match; `type X = A | B` จบที่ ; หรือบรรทัดว่าง"""
    line_end = source.find("\n", start)
    line_end = len(source) if line_end == -1 else line_end
    brace = source.find("{", start)
    if brace != -1 and brace < line_end:
        return _js_snippet(source, start)
    semi = source.find(";", start)
    blank = source.find("\n\n", start)
    ends = [e for e in (semi + 1 if semi != -1 else -1, blank) if e > start]
    return source[start:min(ends)] if ends else source[start:line_end]


# "ไฟล์นี้ดึงอะไรมาจากไหน" ตอบไม่ได้เลยถ้า import ไม่เข้ากราฟ — และมันคือคำถามแรกของทุกคน
# ที่กำลังจะแก้ไฟล์ที่ไม่เคยเห็น เก็บเป็นโหนดเดียวต่อไฟล์ (ไม่ใช่โหนดต่อบรรทัด) เพราะบล็อก
# import คือข้อเท็จจริงก้อนเดียว การแตกเป็น 20 โหนดจะกลบผลค้นด้วยของที่ไม่มีใครถามทีละตัว
# ชื่อที่ import เข้ามาใส่ไว้ในช่อง calls ด้วย → กราฟลากเส้นไปหาโหนดจริงที่ชื่อตรงกันในไฟล์อื่น
_JS_IMPORT = re.compile(
    r"^[ \t]*import\s+(?:type\s+)?(?:([^;'\"]+?)\s+from\s+)?['\"]([^'\"]+)['\"]", re.MULTILINE)
_JS_IMPORT_NAME = re.compile(r"[A-Za-z_$][\w$]*")
_IMPORT_NOISE = {"type", "as", "from", "default"}


def extract_imports(source: str, file_path, epic_key) -> list:
    matches = list(_JS_IMPORT.finditer(source))
    if not matches:
        return []
    lines = source.splitlines()
    first, last = matches[0], matches[-1]
    start_line = source[:first.start()].count("\n")
    end_line = source[:last.end()].count("\n")
    symbols, modules = [], []
    for m in matches:
        modules.append(m.group(2))
        clause = (m.group(1) or "").strip()
        symbols += [s for s in _JS_IMPORT_NAME.findall(clause) if s not in _IMPORT_NOISE]
    return [{
        "type": "imports",
        "name": f"{Path(file_path).name} imports",
        "file_path": str(Path(file_path).resolve()),
        "epic_key": epic_key,
        "parent_class": "",
        "docstring": "ดึงมาจาก: " + ", ".join(dict.fromkeys(modules)),
        "code_snippet": "\n".join(lines[start_line:end_line + 1])[:4000],
        "calls": sorted(dict.fromkeys(symbols)),
        "lineno": start_line + 1,
        "end_lineno": end_line + 1,
    }]


def parse_ts_file(file_path, epic_key):
    """TS/TSX = JS parser (regex ครอบคลุม function/arrow/const แล้ว) + ประกาศชนิดข้อมูล

    interface/type/enum คือ "สัญญา" ของ TS — agent ที่จะแก้ route ต้องรู้รูปร่าง payload
    ไม่งั้นได้แต่ตัวฟังก์ชันโดยไม่รู้ว่ามันรับอะไร
    """
    extracted = parse_js_file(file_path, epic_key)
    try:
        with open(file_path, "r", encoding="utf-8") as file:
            source = file.read()
    except Exception:
        return extracted

    resolved = str(Path(file_path).resolve())
    lines = source.splitlines()
    seen = {n.get("name") for n in extracted}
    for m in _TS_TYPE_DECL.finditer(source):
        kind, name = m.group(1), m.group(2)
        if name in seen:
            continue
        seen.add(name)
        lineno_0 = source[:m.start()].count("\n")
        snippet = _ts_decl_snippet(source, m.start())
        extracted.append({
            "type": kind,                       # interface | type | enum
            "name": name,
            "file_path": resolved,
            "epic_key": epic_key,
            "parent_class": "",
            "docstring": (_js_docblock(source, m.start())
                          or _comment_block_above(lines, lineno_0, "//")),
            "code_snippet": snippet[:4000],
            "calls": [],
            "lineno": lineno_0 + 1,
            "end_lineno": lineno_0 + 1 + snippet.count("\n"),
        })
    return extracted


# ── SQL ───────────────────────────────────────────────────────────────────────
# "ตารางนี้มีคอลัมน์อะไร" คือคำถามที่ agent ถามบ่อยที่สุด — ปล่อยให้ schema เป็นไฟล์ที่
# กราฟมองไม่เห็น แปลว่าทุกคำตอบเรื่อง data model เดาเอาล้วนๆ
_SQL_OBJECT = re.compile(
    r"^[ \t]*CREATE\s+(?:OR\s+REPLACE\s+)?(?:GLOBAL\s+|LOCAL\s+|TEMP\s+|TEMPORARY\s+)?"
    r"(TABLE|MATERIALIZED\s+VIEW|VIEW|FUNCTION|PROCEDURE|TRIGGER|POLICY|TYPE)\s+"
    r'(?:IF\s+NOT\s+EXISTS\s+)?((?:"[^"]+"|[\w$]+)(?:\s*\.\s*(?:"[^"]+"|[\w$]+))*)',
    re.MULTILINE | re.IGNORECASE)


def _sql_name(raw: str) -> str:
    """`"public"."beacons"` -> `beacons`; schema อื่น (auth/storage) คงคำนำหน้าไว้เพราะมันคือข้อมูล"""
    parts = [p.strip().strip('"') for p in raw.split(".")]
    if len(parts) > 1 and parts[0].lower() == "public":
        parts = parts[1:]
    return ".".join(parts)

# MVPitch: schema.sql เป็น snapshot ที่หยุดอยู่ต้นมิถุนา ส่วนคอลัมน์จริงหลังจากนั้นเกิดจาก
# ALTER TABLE ใน migration — ถ้าเก็บแต่ CREATE กราฟจะตอบ data model เป็นภาพเมื่อสามเดือนก่อน
# RLS คือคำตอบของ "ตารางนี้ใครอ่านได้บ้าง" ซึ่งเป็นคำถามด้านความปลอดภัย ไม่ใช่ด้านสไตล์
# `ALTER TABLE x ENABLE ROW LEVEL SECURITY` เป็น ALTER คนละรูปกับ ADD COLUMN จึงไม่เคยเข้ากราฟ
# ผลคือกราฟมี policy ครบ 78 ตัว แต่ตอบไม่ได้ว่าตารางไหน "เปิด" RLS แล้วบ้าง — policy ที่นั่งอยู่
# บนตารางที่ยังไม่เปิด RLS ไม่มีผลบังคับใดๆ เลย ซึ่งเป็นคนละเรื่องกับ policy ที่เขียนผิด
_SQL_RLS = re.compile(
    r"^[ \t]*ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?"
    r"((?:\"[^\"]+\"|[\w$]+)(?:\s*\.\s*(?:\"[^\"]+\"|[\w$]+))*)"
    r"\s+(ENABLE|DISABLE|FORCE)\s+ROW\s+LEVEL\s+SECURITY",
    re.MULTILINE | re.IGNORECASE)

_SQL_ALTER_HEAD = re.compile(
    r"^[ \t]*ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?"
    r"((?:\"[^\"]+\"|[\w$]+)(?:\s*\.\s*(?:\"[^\"]+\"|[\w$]+))*)",
    re.MULTILINE | re.IGNORECASE)
# ALTER เดียวเติมได้หลายคอลัมน์ (add column a…, add column b…) — ต้องเก็บให้ครบทุกตัว
_SQL_ADD_COLUMN = re.compile(
    r"ADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?(\"[^\"]+\"|[\w$]+)", re.IGNORECASE)

MAX_SQL_SNIPPET = 8000


def _sql_statement(source: str, start: int) -> str:
    """จบ statement ที่ ; ตัวถัดไป — ข้าม body ที่ห่อด้วย $$ ... $$ (plpgsql) ก่อน"""
    semi = source.find(";", start)
    dollar = source.find("$$", start)
    if dollar != -1 and (semi == -1 or dollar < semi):
        close = source.find("$$", dollar + 2)
        semi = source.find(";", close + 2) if close != -1 else -1
    if semi == -1:
        return source[start:start + MAX_SQL_SNIPPET]
    return source[start:semi + 1][:MAX_SQL_SNIPPET]


def parse_sql_file(file_path, epic_key):
    """หนึ่ง CREATE = หนึ่ง node (ตาราง/วิว/ฟังก์ชัน/policy) พร้อมคอมเมนต์ -- ที่อยู่เหนือมัน"""
    try:
        with open(file_path, "r", encoding="utf-8") as file:
            source = file.read()
    except Exception as e:
        logger.warning(f"⚠️ ข้ามไฟล์ {file_path} อ่านไม่ได้: {e}")
        return []

    resolved = str(Path(file_path).resolve())
    lines = source.splitlines()
    found = []                                  # (offset, kind, name, snippet)
    for m in _SQL_OBJECT.finditer(source):
        kind = " ".join(m.group(1).split()).lower().replace(" ", "_")
        found.append((m.start(), kind, _sql_name(m.group(2)), _sql_statement(source, m.start())))
    for m in _SQL_ALTER_HEAD.finditer(source):
        stmt = _sql_statement(source, m.start())
        table = _sql_name(m.group(1))
        for c in _SQL_ADD_COLUMN.finditer(stmt):
            found.append((m.start() + c.start(), "column",
                          table + "." + _sql_name(c.group(1)), stmt))
    for m in _SQL_RLS.finditer(source):
        verb = m.group(2).upper()
        found.append((m.start(), "rls", f"{_sql_name(m.group(1))} RLS {verb}D",
                      _sql_statement(source, m.start())))
    found.sort()

    extracted, used = [], {}
    for offset, kind, name, snippet in found:
        # policy ชื่อซ้ำได้ข้ามตาราง — เติมลำดับกัน node_id ทับกันเงียบๆ (เหตุผลเดียวกับ .md)
        n = used.get(name, 0)
        used[name] = n + 1
        display = name if n == 0 else f"{name} ({n + 1})"
        lineno_0 = source[:offset].count("\n")
        extracted.append({
            "type": kind,                       # table | view | function | policy | column | ...
            "name": display[:120],
            "file_path": resolved,
            "epic_key": epic_key,
            "parent_class": "",
            "docstring": _comment_block_above(lines, lineno_0, "--"),
            "code_snippet": snippet,
            "calls": [],
            "lineno": lineno_0 + 1,
            # CREATE TABLE ยาว 40 บรรทัดก็ยังเป็นโหนดเดียว ถ้าประกาศช่วงเป็นบรรทัดเดียว
            # reference จะพาไปที่บรรทัดหัวเปล่าๆ ทั้งที่เนื้อที่เก็บไว้คือทั้งคำสั่ง
            # (ALTER ... ADD COLUMN หลายคอลัมน์ใช้ snippet ก้อนเดียวกัน จึงชี้ช่วงเดียวกันโดยตั้งใจ)
            "end_lineno": lineno_0 + 1 + snippet.count("\n"),
        })
    return extracted


# ── C / C++ (MVPitch firmware: ESP32 anchor + hub_receiver) ──────────────────
# protocol.h คือ "สัญญาสายไฟ" ระหว่าง firmware กับ hub — struct ของแพ็กเก็ตและ #define
# ที่มีคอมเมนต์อธิบายว่าทำไมค่านั้น (เช่น cmd เริ่มที่ 0x10 เพื่อไม่ชนกับ anchor_slot)
# เป็นความรู้ที่หาไม่ได้จากที่อื่นเลย
_CPP_DEFINE = re.compile(r"^[ \t]*#define\s+([A-Za-z_]\w*)\s+([^\n]*)", re.MULTILINE)
_CPP_TYPEDEF_STRUCT = re.compile(
    r"^[ \t]*typedef\s+(struct|union|enum)\s*(?:[A-Za-z_]\w*\s*)?\{", re.MULTILINE)
_CPP_TAGGED_TYPE = re.compile(
    r"^[ \t]*(?:typedef\s+)?(struct|union|class|enum)\s+(?:class\s+)?([A-Za-z_]\w*)"
    r"(?:\s*:\s*[\w:\s]+)?\s*\{", re.MULTILINE)
_CPP_FUNC = re.compile(
    r"^((?:static|inline|extern|virtual|constexpr|const|unsigned|signed)\s+)*"
    r"[A-Za-z_][\w:]*(?:\s*<[^>\n]*>)?[\s\*&]+([A-Za-z_]\w*)\s*\([^;{)]*\)"
    r"\s*(?:const\s*)?(?:override\s*)?\{",
    re.MULTILINE)
# คำที่หน้าตาเหมือนการประกาศฟังก์ชันแต่เป็น control flow
_CPP_NOT_FUNC = {"if", "for", "while", "switch", "catch", "return", "else", "do"}


def parse_cpp_file(file_path, epic_key):
    """#define ที่มีเหตุผลกำกับ + struct/enum ของแพ็กเก็ต + ฟังก์ชันระดับไฟล์"""
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as file:
            source = file.read()
    except Exception as e:
        logger.warning(f"⚠️ ข้ามไฟล์ {file_path} อ่านไม่ได้: {e}")
        return []

    resolved = str(Path(file_path).resolve())
    lines = source.splitlines()
    extracted, seen = [], set()

    def add(node_type, name, start, snippet, **extra):
        if not name or name in seen or name in _CPP_NOT_FUNC:
            return
        seen.add(name)
        # ตัดก่อนแล้วค่อยคิดช่วงบรรทัด — คิดจากของเต็มแล้วเก็บของสั้นกว่า แปลว่าโหนดประกาศ
        # ช่วงที่ตัวเองไม่มีเนื้อครบ (handleLoraPacket: บอก 119 บรรทัด เก็บจริง 103)
        snippet = snippet[:8000]
        lineno_0 = source[:start].count("\n")
        node = {
            "type": node_type,
            "name": name,
            "file_path": resolved,
            "epic_key": epic_key,
            "parent_class": "",
            "docstring": (_comment_block_above(lines, lineno_0, "//")
                          or _trailing_comment(lines[lineno_0], "//")),
            "code_snippet": snippet,            # ตัดไปแล้วข้างบน ช่วงบรรทัดจึงตรงกับเนื้อเสมอ
            "calls": [],
            "lineno": lineno_0 + 1,
            "end_lineno": lineno_0 + 1 + snippet.count("\n"),
        }
        node.update(extra)
        extracted.append(node)

    for m in _CPP_FUNC.finditer(source):
        snippet = _js_snippet(source, m.start())
        calls = {c for c in re.findall(r"([A-Za-z_]\w*)\s*\(", snippet)
                 if c not in _CPP_NOT_FUNC and c not in _JS_KEYWORDS and c != m.group(2)}
        add("function", m.group(2), m.start(), snippet, calls=sorted(calls))

    for m in _CPP_TAGGED_TYPE.finditer(source):
        add(m.group(1), m.group(2), m.start(), _js_snippet(source, m.start()))

    # `typedef struct { ... } PktAnchorPair;` — ชื่ออยู่ "ท้าย" คนละฝั่งกับปีกกาปิด
    # ที่ _js_snippet ตัดจบ จึงต้องเดินต่ออีกนิดถึงจะเจอชื่อ
    for m in _CPP_TYPEDEF_STRUCT.finditer(source):
        snippet = _js_snippet(source, m.start())
        after = source[m.start() + len(snippet):]
        tail = re.match(r"[ \t]*([A-Za-z_]\w*)\s*;", after)
        if tail:
            add(m.group(1), tail.group(1), m.start(), snippet + after[:tail.end()])

    for m in _CPP_DEFINE.finditer(source):
        name, rest = m.group(1), m.group(2).strip()
        if "(" in name or rest.startswith("("):     # function-like macro — ไม่ใช่ค่าคงที่
            continue
        value = rest.split("//", 1)[0].split("/*", 1)[0].strip()
        if not value:                               # #define GUARD_H (include guard)
            continue
        lineno_0 = source[:m.start()].count("\n")
        if name in seen:
            continue
        seen.add(name)
        extracted.append({
            "type": "constant",
            "name": name,
            "file_path": resolved,
            "epic_key": epic_key,
            "parent_class": "",
            "docstring": (_trailing_comment(lines[lineno_0], "//")
                          or _comment_block_above(lines, lineno_0, "//")),
            "value": value[:500],
            "code_snippet": lines[lineno_0].strip()[:500],
            "calls": [],
            "lineno": lineno_0 + 1,
            "end_lineno": lineno_0 + 1,
        })

    header = _js_module_header(source)               # // และ /* */ เหมือนกันทั้งสองภาษา
    if header:
        extracted.append(_module_node(header, file_path, epic_key))
    return _attach_constant_references(extracted)


# ── INI (platformio.ini: board target + lib_deps ของ firmware) ───────────────
# หนึ่ง section = หนึ่งโหนด ไม่แตกเป็นราย key — ไฟล์ config ทั้งไฟล์มีค่าเท่ากับย่อหน้าเดียว
# และการแตกละเอียดกว่านี้จะเอา pytest.ini/alembic.ini ของทุกรีโปมากลบผลค้นจริง
_INI_SECTION = re.compile(r"^[ \t]*\[([^\]\n]+)\]", re.MULTILINE)


def parse_ini_file(file_path, epic_key):
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as file:
            source = file.read()
    except Exception as e:
        logger.warning(f"⚠️ ข้ามไฟล์ {file_path} อ่านไม่ได้: {e}")
        return []

    resolved = str(Path(file_path).resolve())
    stem = Path(file_path).name
    heads = list(_INI_SECTION.finditer(source))
    extracted, used = [], {}
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(source)
        raw = f"{stem} [{m.group(1).strip()}]"
        n = used.get(raw, 0)
        used[raw] = n + 1
        extracted.append({
            "type": "config",
            "name": (raw if n == 0 else f"{raw} ({n + 1})")[:120],
            "file_path": resolved,
            "epic_key": epic_key,
            "parent_class": "",
            "docstring": "",
            "code_snippet": source[m.start():end].strip()[:4000],
            "calls": [],
            "lineno": source[:m.start()].count("\n") + 1,
            "end_lineno": source[:end].count("\n") + 1,
        })
    return extracted


def parse_markdown_file(file_path, epic_key):
    """หัวข้อ + ย่อหน้าใต้มัน = หนึ่ง node — พอให้ README และเอกสารตัดสินใจเข้ากราฟได้ (SCRUM-39)"""
    try:
        with open(file_path, "r", encoding="utf-8") as file:
            source = file.read()
    except Exception as e:
        logger.warning(f"⚠️ ข้ามไฟล์ {file_path} อ่านไม่ได้: {e}")
        return []

    resolved = str(Path(file_path).resolve())
    headings = list(_MD_HEADING.finditer(source))
    sections = []
    if headings and headings[0].start() > 0 and source[:headings[0].start()].strip():
        sections.append((f"{Path(file_path).stem} (intro)", source[:headings[0].start()].strip()))
    for i, h in enumerate(headings):
        end = headings[i + 1].start() if i + 1 < len(headings) else len(source)
        sections.append((h.group(2).strip(), source[h.start():end].strip()))
    if not headings and source.strip():
        sections.append((Path(file_path).stem, source.strip()))

    extracted, used_names = [], {}
    for name, body in sections:
        # หัวข้อซ้ำในไฟล์เดียว (เช่น "ตัวอย่าง" หลายรอบ) — เติมลำดับกัน node_id ชนแล้วทับกัน
        n = used_names.get(name, 0)
        used_names[name] = n + 1
        display = name if n == 0 else f"{name} ({n + 1})"
        # หา offset ของ section ใน source เพื่อได้เลขบรรทัด (body ถูก strip แล้ว จึงหาจากท่อนต้น)
        pos = source.find(body[:80]) if body else -1
        lineno = source[:pos].count("\n") + 1 if pos >= 0 else 1
        extracted.append({
            "type": "doc_section",
            "name": display[:120],
            "file_path": resolved,
            "epic_key": epic_key,
            "parent_class": "",
            "docstring": "",
            "code_snippet": body,
            "calls": [],
            "lineno": lineno,
            "end_lineno": lineno + body.count("\n"),
        })
    return extracted


# .cjs เพิ่ม 21 ต.ค. 2026: Hephaestus นับมันเป็นซอร์ส (_SOURCE_EXTS) มาตลอด แต่ ingester ไม่รองรับ
# ⇒ ไฟล์ CommonJS ที่ agent เขียนจะไม่เคยเข้ากราฟเลย และไม่มี error เพราะ scan_codebase กรองทิ้งเงียบๆ
SUPPORTED_EXTENSIONS = {".py", ".js", ".jsx", ".cjs", ".mjs", ".ts", ".tsx", ".md", ".sql",
                        ".c", ".cc", ".cpp", ".h", ".hpp", ".ino", ".ini", ".gd"}

# นามสกุลที่อ่านด้วย grammar จริง (tree-sitter) — Python ใช้ ast ของภาษาเองอยู่แล้ว
# SQL วัดแล้วว่า sqlglot แพ้ regex บนคอร์ปัสนี้ (192 statement ตกเป็น Command รวม CREATE POLICY)
_AST_SUFFIXES = {".js", ".jsx", ".cjs", ".mjs", ".ts", ".tsx", ".c", ".cc", ".cpp", ".h", ".hpp", ".ino", ".gd"}

# ── ด่านไฟล์ข้อมูล (เกิดจาก DecoLens 18 ส.ค.) ──────────────────────────────
# model_demo.js (6.2MB base64 หนึ่งบรรทัด) + data.js/rooms.js (JSON dump จากสคริปต์) หลุดเข้า
# กราฟผ่านตัวเก็บค่าคงที่ แล้วกลบผลค้นจริง — ไฟล์ที่สคริปต์เขียนคือ "ข้อมูล" ไม่ใช่ "ความรู้เรื่องโค้ด"
# กันด้วยลักษณะของไฟล์ ไม่ใช่รายชื่อ (รายชื่อเน่าทันทีที่มี dump ตัวใหม่)

_GENERATED_MARKER = "@generated"
MAX_SOURCE_BYTES = 512 * 1024   # source ที่คนเขียนจริงไม่ถึงครึ่ง MB ต่อไฟล์
MAX_AVG_LINE_LEN = 400          # minified/dump — บรรทัดเฉลี่ยยาวผิดวิสัยคนพิมพ์


def data_file_reason(file_path) -> str:
    """ตอบเหตุผลที่ไฟล์นี้เป็นไฟล์ข้อมูล/generated (ไม่ควรเข้ากราฟ) หรือ "" ถ้าเป็น source ปกติ

    เช็คจากลักษณะ ไม่ใช่ชื่อ: ประกาศ @generated, ขนาดเกินวิสัย source, บรรทัดยาวผิดมนุษย์
    (.md ไม่เข้าด่านความยาวบรรทัด — ร้อยแก้วบรรทัดยาวเป็นเรื่องปกติ แต่ marker/ขนาดยังเช็ค)
    """
    try:
        size = os.path.getsize(file_path)
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            head = f.read(4096)
        first_lines = head.splitlines()[:5]
        if any(_GENERATED_MARKER in ln for ln in first_lines):
            return f"ไฟล์ประกาศตัวว่า {_GENERATED_MARKER} (สคริปต์เขียน ไม่ใช่คน)"
        if size > MAX_SOURCE_BYTES:
            return f"ขนาด {size:,} bytes เกินเพดาน source ({MAX_SOURCE_BYTES:,}) — น่าจะเป็นไฟล์ข้อมูล"
        if Path(file_path).suffix.lower() != ".md" and head:
            lines = [ln for ln in head.splitlines() if ln.strip()]
            if lines and (len(head) / max(len(lines), 1)) > MAX_AVG_LINE_LEN:
                return (f"บรรทัดเฉลี่ยยาว ~{len(head) // max(len(lines), 1)} ตัวอักษร "
                        f"(เพดาน {MAX_AVG_LINE_LEN}) — minified หรือ data dump")
        return ""
    except Exception:
        return ""  # อ่านไม่ได้ = ปล่อยให้ parser ตัวจริงรายงานเอง


def parse_file(file_path, epic_key):
    reason = data_file_reason(file_path)
    if reason:
        logger.warning(f"🚧 ข้ามไฟล์ข้อมูล {file_path}: {reason}")
        return []
    suffix = Path(file_path).suffix.lower()
    if suffix == ".py":
        return parse_python_file(file_path, epic_key)
    # grammar จริงก่อนเสมอ — ตัวแยกแบบ regex ข้างล่างเก็บไว้เป็นทางถอยของเครื่องที่ยังไม่ได้
    # ลง tree-sitter เท่านั้น ไม่ใช่ทางหลัก (เหตุผลอยู่ใน tools/ast_extract.py)
    if suffix in _AST_SUFFIXES:
        from tools import ast_extract
        nodes = ast_extract.extract(file_path, epic_key)
        if nodes is not None:
            return _attach_constant_references(nodes)

    if suffix in (".js", ".jsx", ".cjs", ".mjs"):
        return parse_js_file(file_path, epic_key)
    if suffix in (".ts", ".tsx"):
        return parse_ts_file(file_path, epic_key)
    if suffix == ".sql":
        return parse_sql_file(file_path, epic_key)
    if suffix in (".c", ".cc", ".cpp", ".h", ".hpp", ".ino"):
        return parse_cpp_file(file_path, epic_key)
    if suffix == ".ini":
        return parse_ini_file(file_path, epic_key)
    if suffix == ".md":
        return parse_markdown_file(file_path, epic_key)

    # มาถึงบรรทัดนี้ = ไม่มีตัวแยกไหนรับไฟล์นี้ไว้ สองกรณีนี้ต่างกันคนละเรื่อง:
    #   • นามสกุลที่เราไม่ได้ประกาศว่ารองรับ — เงียบถูกแล้ว scan_codebase กรองออกตั้งแต่ต้นทาง
    #   • นามสกุลที่ประกาศว่ารองรับ แต่ไม่มีใครแยกได้จริง — **ต้องดัง**
    # เคสที่สองเกิดจริงกับ .gd (21 ต.ค. 2026): มันอยู่ใน _AST_SUFFIXES แต่ไม่มีสาขา regex รองรับ
    # ข้างล่างเหมือนภาษาอื่น ⇒ วันไหน tree-sitter ใช้ไม่ได้ (ยังไม่ได้ลง / grammar พัง / เครื่องใหม่)
    # ไฟล์ Godot ทุกไฟล์จะคืน [] เงียบๆ แล้ว sync รายงานว่าสำเร็จ
    # วัดแล้ว: skilltest.gd ได้ 10 โหนดตอนปกติ และ 0 โหนดตอน extract คืน None
    # ส่วน .mjs/.sql ได้ 18/2 เพราะมี regex รับช่วง
    #
    # ด่านนี้จับที่ "อาการ" ไม่ใช่ที่ .gd — ภาษาถัดไปที่ถูกเพิ่มเข้า SUPPORTED_EXTENSIONS
    # โดยลืมต่อตัวแยก จะโดนจับทันทีโดยไม่ต้องมีใครรู้จักมันล่วงหน้า
    if suffix in SUPPORTED_EXTENSIONS:
        why = ("tree-sitter อ่านไม่สำเร็จและไม่มีทางถอยแบบ regex"
               if suffix in _AST_SUFFIXES else "ไม่มีสาขารองรับใน parse_file")
        logger.error(f"❌ {file_path}: นามสกุล {suffix} อยู่ใน SUPPORTED_EXTENSIONS "
                     f"แต่ไม่มีตัวแยกไหนรับไว้ ({why}) — ไฟล์นี้จะเข้ากราฟเป็นศูนย์โหนดโดยไม่มีใครรู้")
    return []


def scan_codebase(target_path: str, epic_key: str, exclude_dirs=None, extra_excludes=None) -> list:
    if exclude_dirs is None:
        # .claude/.impeccable/build/dist ฯลฯ เพิ่มคืนพิธี SCRUM-44: rglob ที่ root ของ Roomatch
        # กวาดสคริปต์ของ skill กับ build output เข้ามา 4,991 nodes — tooling ในรีโปไม่ใช่โค้ดของระบบ
        exclude_dirs = {".venv", "venv", "__pycache__", ".git", "node_modules", ".idea",
                        "chroma_db", "logs", "pg_data", "Lib", "site-packages",
                        ".claude", ".impeccable", ".pytest_cache", ".github",
                        "build", "dist", "htmlcov", "coverage",
                        # MVPitch: ".next" คือ build ของ Next.js, ".pio"/"libdeps" คือ library
                        # ที่ PlatformIO ดึงมาให้ — โค้ดของคนอื่น ไม่ใช่ความรู้ของระบบนี้
                        ".next", ".pio", "libdeps", "vendor", "third_party"}

    # ขอบเขตเฉพาะรีโป (เช่น MVPitch ที่ mvpitch-docs/ ถูกติดป้าย ARCHIVED แล้ว) — เพิ่ม
    # ไม่ใช่แทนที่ ไม่งั้นการสั่งกันโฟลเดอร์เดียวจะปลด node_modules ออกไปด้วยโดยไม่ตั้งใจ
    if extra_excludes:
        exclude_dirs = set(exclude_dirs) | {e.strip().strip("/\\") for e in extra_excludes if e.strip()}

    files_to_parse = []

    if os.path.isfile(target_path):
        if any(excluded in Path(target_path).parts for excluded in exclude_dirs):
            logger.info(f"⏭️ Skipping excluded path: {target_path}")
            return []
        files_to_parse.append(Path(target_path))
    elif os.path.isdir(target_path):
        root_path = Path(target_path)
        for ext in sorted(SUPPORTED_EXTENSIONS):
            for file_path in root_path.rglob(f"*{ext}"):
                if any(excluded in file_path.parts for excluded in exclude_dirs):
                    continue
                files_to_parse.append(file_path)
    else:
        logger.error(f"❌ Path not found: {target_path}")
        return []

    logger.info(f"🔍 เริ่มสแกนโค้ดเป้าหมาย: {target_path} (Epic: {epic_key})")
    all_extracted_nodes = []

    for file_path in files_to_parse:
        logger.info(f"📄 กำลังอ่านไฟล์: {file_path}")
        extracted_nodes = parse_file(file_path, epic_key)
        all_extracted_nodes.extend(extracted_nodes)

    hollow = [(n, r) for n in all_extracted_nodes if (r := hollow_snippet_reason(n))]
    if hollow:
        logger.warning(f"⚠️ {len(hollow)} โหนดได้ snippet ที่ว่างผิดปกติ — โหนดจะเข้ากราฟครบ "
                       f"แต่ตอบคำถามเรื่องเนื้อในไม่ได้ (ตัวอย่าง 5 ตัวแรก):")
        for n, reason in hollow[:5]:
            logger.warning(f"   • {n['name']} ({Path(n['file_path']).name}:{n['lineno']}) — {reason}")

    logger.info(f"✅ สแกนเสร็จสิ้น! พบ Class และ Function ทั้งหมด {len(all_extracted_nodes)} โหนด")
    return all_extracted_nodes


# ========================= CODE SUMMARIZER FUNCTIONS =========================
def summarize_code_node(node: dict) -> str:
    name = node.get("name", "Unknown")
    node_type = node.get("type", "function")
    docstring = node.get("docstring", "")
    code_snippet = node.get("code_snippet", "")

    if len(code_snippet) > 1500:
        code_snippet = code_snippet[:1500] + "\n...[TRUNCATED]..."

    system_prompt = """
    You are an expert Software Architect. Your task is to briefly summarize the purpose of a source code snippet (Python, JavaScript/TypeScript, or SQL) or a documentation section.
    - Keep it SHORT and CONCISE (1-3 sentences maximum).
    - Explain WHAT it does and WHY it exists in the system.
    - Focus on the business logic or core utility.
    - Respond ONLY with the summary. No introductory text.
    """

    user_prompt = f"""
    Type: {node_type}
    Name: {name}
    Docstring: {docstring}

    Content:
    ```
    {code_snippet}
    ```
    """

    messages = [
        {"role": "system", "content": system_prompt.strip()},
        {"role": "user", "content": user_prompt.strip()}
    ]

    try:
        logger.info(f"🧠 กำลังให้ AI สรุป {node_type}: {name}...")
        # think=False: v4-flash has thinking on by default and its reasoning lands in `content`,
        # sharing the same output budget as the answer. Here that means a summary prefixed with
        # paragraphs of deliberation — which is what gets embedded and searched.
        summary = query_qwen_with_retry(messages, temperature=0.1, think=False)
        return summary.strip()

    except Exception as e:
        logger.error(f"❌ Error summarizing {name}: {e}")
        return "Failed to generate summary."


def process_extracted_nodes(nodes: list) -> list:
    logger.info(f"📂 พบข้อมูลทั้งหมด {len(nodes)} โหนด กำลังเริ่มกระบวนการสรุป...")
    processed_nodes = []

    for i, node in enumerate(nodes):
        logger.info(f"⏳ [{i + 1}/{len(nodes)}] Processing: {node.get('name')}")
        if node.get("ai_summary"):
            processed_nodes.append(node)
            continue

        # SCRUM-40: ค่าคงที่สรุปได้จากของที่มีอยู่แล้ว (ค่า + rationale) — ไม่ต้องจ่าย LLM
        # และไม่เปิดโอกาสให้ LLM แต่งเหตุผลใหม่ทับคอมเมนต์จริง
        if node.get("type") == "constant":
            rationale = node.get("docstring") or "no rationale comment"
            node["ai_summary"] = f"Constant {node['name']} = {node.get('value', '')}. {rationale}"
            processed_nodes.append(node)
            continue

        summary = summarize_code_node(node)
        node["ai_summary"] = summary
        processed_nodes.append(node)

    logger.info(f"🎉 เสร็จสิ้น! ประมวลผล {len(processed_nodes)} โหนดเรียบร้อย")
    return processed_nodes


# ========================= CODE TO GRAPH FUNCTIONS =========================
def _node_id_for(data: dict) -> str:
    """SCRUM-44: method ต้องมีชื่อ class ใน id — ไม่งั้น method X กับ function X ไฟล์เดียวกัน
    เขียนทับกันเงียบๆ. Top-level คง path::name เดิม (มิติ id ไม่เปลี่ยนสำหรับของส่วนใหญ่)"""
    parent = data.get("parent_class") or ""
    if parent:
        return f"{data['file_path']}::{parent}::{data['name']}"
    return f"{data['file_path']}::{data['name']}"


# a summary that is the summarizer's failure, not a summary — never carried forward
_NOT_A_SUMMARY = ("Failed to generate summary", "Error:")


def _same_source(a, b) -> bool:
    return (a or "").replace("\r\n", "\n") == (b or "").replace("\r\n", "\n")


def carry_unchanged(nodes: list) -> int:
    """A node whose source text the graph already holds keeps its summary and its vectors.

    A file sync summarised EVERY node of the file with an LLM call, re-embedded it and rewrote its
    chunks — whatever had changed in the file. One edited line in a 300-function agent.py was 300
    summaries; the daemon syncs every file touched inside its lookback on every round, so the same
    unchanged functions were summarised again every 30 minutes for as long as the file stayed in
    the window. On 16 Nov 2026 a day of commits to Olympus's largest files put the code step over
    the round's 1800 s limit: six rounds failed in a row (no Jira sync, no status sync, no drift
    check for three hours) and each failure lengthened the next round's lookback.

    The question "what does this code do" has the same answer while the code is the same, so it is
    asked once: same node id + same snippet + same docstring + same value = the stored summary,
    its embedding and its chunks stand. Only lineno/end_lineno are refreshed (code above it moved).
    Returns how many nodes were carried."""
    if not nodes:
        return 0
    by_id = {}
    driver = GraphDatabase.driver(settings.NEO4J_URI, auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))
    try:
        with driver.session() as session:
            ids = [_node_id_for(n) for n in nodes]
            for i in range(0, len(ids), 200):
                for r in session.run(
                        "MATCH (c:CodeNode) WHERE c.node_id IN $ids "
                        "RETURN c.node_id AS id, c.code_snippet AS code, c.docstring AS doc, "
                        "c.value AS value, c.type AS type, c.ai_summary AS summary, "
                        "c.embedding AS embedding, COUNT { (c)-[:HAS_CHUNK]->(:CodeChunk) } AS chunks",
                        ids=ids[i:i + 200]):
                    by_id[r["id"]] = r.data()
    except Exception as e:  # noqa: BLE001 — the graph not answering means "summarise as before"
        logger.warning(f"⚠️ could not read the stored nodes ({str(e)[:120]}) — nothing carried")
        return 0
    finally:
        driver.close()

    carried = 0
    for n in nodes:
        have = by_id.get(_node_id_for(n))
        if not have or n.get("ai_summary"):
            continue
        summary = (have.get("summary") or "").strip()
        if not summary or summary.startswith(_NOT_A_SUMMARY) or not have.get("embedding"):
            continue
        if (have.get("type") or "function") != (n.get("type") or "function"):
            continue
        if not _same_source(have.get("code"), n.get("code_snippet")):
            continue
        if not _same_source(have.get("doc"), n.get("docstring")):
            continue
        if (have.get("value") or None) != (n.get("value") or None):
            continue
        n["ai_summary"] = have["summary"]
        n["_embedding"] = have["embedding"]
        n["_chunks_kept"] = bool(have.get("chunks")) or not n.get("code_snippet")
        carried += 1
    if carried:
        logger.info(f"♻️ {carried}/{len(nodes)} โหนดไม่เปลี่ยน — ใช้สรุปและเวกเตอร์เดิม (ไม่เรียก LLM)")
    return carried


def _merge_scoped_edge(session, caller_id: str, called_name: str, rel_type: str,
                       callee_filter: str = "") -> None:
    """SCRUM-44: resolve ปลายทาง edge แบบมีขอบเขต — ไฟล์เดียวกันก่อน, ไม่เจอค่อย epic เดียวกัน,
    ห้ามข้าม epic เด็ดขาด (เทสของ PLRS เคยได้เส้น CALLS ไปหา _seed_lot ของ SCRUM-32 เพราะ
    resolve ด้วยชื่อเปล่าทั้งกราฟ). rel_type มาจากค่าคงที่ในโค้ดเท่านั้น ไม่รับจากข้างนอก"""
    extra = f" AND {callee_filter}" if callee_filter else ""
    same_file = session.run(f"""
        MATCH (caller:CodeNode {{node_id: $cid}})
        MATCH (callee:CodeNode {{name: $name}})
        WHERE callee.file_path = caller.file_path{extra}
        MERGE (caller)-[:{rel_type}]->(callee)
        RETURN count(callee) AS n
        """, cid=caller_id, name=called_name).single()["n"]
    if same_file == 0:
        session.run(f"""
            MATCH (caller:CodeNode {{node_id: $cid}})-[:BELONGS_TO]->(e:Ticket)
            MATCH (callee:CodeNode {{name: $name}})-[:BELONGS_TO]->(e)
            WHERE callee.node_id <> caller.node_id{extra}
            MERGE (caller)-[:{rel_type}]->(callee)
            """, cid=caller_id, name=called_name)


def _is_test_caller(data: dict) -> bool:
    """SCRUM-43(a): a call made from a test is a validation, not a dependency.

    pytest collects test_* functions and Test* classes — the same convention the card names.
    A Test* class node itself also counts, so its CALLS→method edges gain VALIDATES too
    (unittest-style methods that don't start with test_ are still reached via the class).
    """
    name = data.get("name", "")
    if data.get("type") == "class":
        return name.startswith("Test")
    return name.startswith("test_") or (data.get("parent_class") or "").startswith("Test")



def chunk_code_with_sliding_window(name: str, docstring: str, code_snippet: str, chunk_size=1000, overlap=200):
    if not code_snippet:
        return []

    lines = code_snippet.strip().splitlines()
    sig_lines = []
    for line in lines:
        sig_lines.append(line)
        if line.strip().endswith(':'):
            break
            
    signature = "\n".join(sig_lines)
    
    # 🌟 [FIX] ป้องกัน Signature บวมเกินไป (เผื่อโค้ดที่หาเครื่องหมาย : ไม่เจอ)
    if len(signature) > 300:
        signature = signature[:300] + " ...[TRUNCATED]"

    # 🌟 [FIX] ป้องกัน Docstring บวมเกินไป
    safe_docstring = docstring[:300] + "..." if docstring and len(docstring) > 300 else docstring

    header = (
        f"=== CODE CHUNK ===\n"
        f"Function/Class: {name}\n"
        f"Signature: {signature}\n"
        f"Docstring: {safe_docstring or 'None'}\n"
        f"--- Code Source ---\n"
    )

    from langchain_text_splitters import RecursiveCharacterTextSplitter, Language

    splitter = RecursiveCharacterTextSplitter.from_language(
        language=Language.PYTHON,
        chunk_size=chunk_size,
        chunk_overlap=overlap
    )
    raw_chunks = splitter.split_text(code_snippet)
    return [f"{header}{chunk}" for chunk in raw_chunks]


def ingest_code_to_graph(nodes_data: list):
    logger.info(f"📂 กำลังนำเข้าข้อมูล {len(nodes_data)} โหนดลง Neo4j...")
    logger.info("🔌 กำลังเชื่อมต่อ Neo4j...")
    
    driver = GraphDatabase.driver(
        settings.NEO4J_URI,
        auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD)
    )

    with driver.session() as session:
        for i, data in enumerate(nodes_data):
            logger.info(f"⏳ [{i + 1}/{len(nodes_data)}] Ingesting Node & Chunks: {data['name']}")

            summary = data.get("ai_summary", "")
            # 🌟 [FIX] ปรับลดเหลือ 2000 เพื่อให้รอดแน่ๆ (โมเดลส่วนใหญ่รับได้สบาย)
            safe_summary = summary[:2000] if summary else ""
            # carry_unchanged: the same summary has the same vector — not embedded again
            embedding = data.get("_embedding") or (get_text_embedding(safe_summary) if safe_summary else [])
            # embedding ว่าง = embed ล้มเหลว — เก็บ null แทน [] เพื่อไม่ให้ vector search พัง
            if not embedding:
                logger.warning(f"⚠️ Embedding failed for node {data['name']}, storing null embedding")
                embedding = None
            
            node_id = _node_id_for(data)
            from core.card_keys import require_card_key
            epic_key = require_card_key(data.get("epic_key"), "a CodeNode")   # no default epic
            code_snippet = data.get('code_snippet', '')

            query_node = """
            MERGE (c:CodeNode {node_id: $node_id})
            SET c.name = $name,
                c.type = $type,
                c.file_path = $file_path,
                c.parent_class = $parent_class,
                c.docstring = $docstring,
                c.value = $value,
                c.code_snippet = $code_snippet,
                c.ai_summary = $ai_summary,
                c.embedding = $embedding,
                c.lineno = $lineno,
                c.end_lineno = $end_lineno
            """
            session.run(query_node,
                        node_id=node_id,
                        name=data['name'],
                        type=data.get('type', 'function'),
                        file_path=data['file_path'],
                        parent_class=data.get('parent_class', ''),
                        docstring=data.get('docstring', ''),
                        value=data.get('value'),
                        code_snippet=code_snippet,
                        ai_summary=summary,
                        embedding=embedding,
                        lineno=data.get('lineno'),
                        end_lineno=data.get('end_lineno'))

            query_epic = """
            MATCH (c:CodeNode {node_id: $node_id})
            MERGE (e:Ticket {id: $epic_key})
            MERGE (c)-[:BELONGS_TO]->(e)
            """
            session.run(query_epic, node_id=node_id, epic_key=epic_key)

            if code_snippet and not data.get("_chunks_kept"):
                chunks = chunk_code_with_sliding_window(
                    name=data['name'],
                    docstring=data.get('docstring', ''),
                    code_snippet=code_snippet
                )

                session.run("MATCH (c:CodeNode {node_id: $node_id})-[:HAS_CHUNK]->(ch:CodeChunk) DETACH DELETE ch",
                            node_id=node_id)

                for chunk_idx, chunk_text in enumerate(chunks):
                    chunk_id = f"{node_id}_chunk_{chunk_idx}"
                    
                    # 🌟 [FIX] ปรับลดเหลือ 2000 ตัวอักษร
                    safe_chunk_text = chunk_text[:2000]
                    chunk_embedding = get_text_embedding(safe_chunk_text)
                    
                    if not chunk_embedding:
                        logger.warning(f"⚠️ Embedding failed for chunk {chunk_id}, skipping...")
                        continue

                    query_chunk = """
                    MATCH (c:CodeNode {node_id: $node_id})
                    MERGE (ch:CodeChunk {chunk_id: $chunk_id})
                    SET ch.text = $text, 
                        ch.embedding = $embedding
                    MERGE (c)-[:HAS_CHUNK]->(ch)
                    """
                    session.run(query_chunk,
                                node_id=node_id,
                                chunk_id=chunk_id,
                                text=chunk_text,
                                embedding=chunk_embedding)

        logger.info("🔗 กำลังสร้างเส้นความสัมพันธ์ (Dependencies)...")
        for data in nodes_data:
            caller_id = _node_id_for(data)
            calls = data.get("calls", [])
            # SCRUM-43(a): caller ที่เป็นเทสได้เส้น VALIDATES ควบคู่ CALLS — เก็บ CALLS ไว้ด้วย
            # เพราะ query เดิม (impact trace, orphan check) เดินบน CALLS อยู่ ตัดทิ้งคือ breaking change
            is_test = _is_test_caller(data)
            for called_name in calls:
                _merge_scoped_edge(session, caller_id, called_name, "CALLS")
                if is_test:
                    _merge_scoped_edge(session, caller_id, called_name, "VALIDATES")
            # SCRUM-40: ฟังก์ชัน → ค่าคงที่ที่มันอ้างถึง — ถามจากพฤติกรรมเจอตัวเลข และกลับกัน
            for const_name in data.get("references", []):
                _merge_scoped_edge(session, caller_id, const_name, "REFERENCES",
                                   callee_filter="callee.type = 'constant'")

    driver.close()
    logger.info("🎉 Graph Ingestion Complete!")


# ========================= AI AUTO MAPPER FUNCTIONS =========================
def _file_spellings(path: str) -> list:
    """Every way the graph may have written this file's path (the ingester stores str(Path))."""
    raw = str(path or "")
    native = str(Path(raw)) if raw else ""
    out = []
    for one in (native, raw, native.replace(chr(92), "/"), raw.replace("/", chr(92))):
        if one and one not in out:
            out.append(one)
    return out


def run_exact_match_pass(session, epic_key: str, specific_file: str = None) -> int:
    """SCRUM-43(b): link code to tickets that literally name it, before any LLM is consulted.

    The semantic mapper needs an embedding and an LLM verdict — both can fail or guess wrong.
    A ticket whose text contains the function name (or the file's basename) is ground truth, so
    those IMPLEMENTS edges are created directly. Runs FIRST so the semantic pass only sees what
    exact matching could not claim. No embedding filter here: a node whose embedding failed can
    still be exact-matched.
    """
    from core.tools.neo4j_ops import match_code_identifiers

    from core.tools.neo4j_ops import MAX_IMPLEMENTS_PER_NODE

    node_query = """
    MATCH (c:CodeNode)-[:BELONGS_TO]->(e:Ticket {id: $epic_key})
    WHERE NOT (c)-[:IMPLEMENTS]->(:Ticket)
      AND NOT coalesce(c.type, '') IN ['doc_section', 'module']
    """
    if specific_file:
        # THIS file — it was "path ENDS WITH <basename>", so one changed agent.py read every
        # agent's agent.py (16 Nov 2026)
        node_query += "  AND c.file_path IN $files\n"
    node_query += " RETURN c.node_id AS node_id, c.name AS name, c.file_path AS file_path"
    nodes = [r.data() for r in session.run(node_query, epic_key=epic_key,
                                           files=_file_spellings(specific_file))]
    if not nodes:
        return 0
    # a name's ambiguity is counted over the WHOLE epic, never over the unlinked/one-file subset
    scope_names = [r["name"] for r in session.run(
        "MATCH (c:CodeNode)-[:BELONGS_TO]->(:Ticket {id: $epic_key}) "
        "WHERE NOT coalesce(c.type, '') IN ['doc_section', 'module'] RETURN c.name AS name",
        epic_key=epic_key)]

    tickets = session.run("""
        MATCH (t:Ticket)-[:HAS_PARENT*1..2]->(:Ticket {id: $epic_key})
        WHERE coalesce(t.type, '') <> 'Subtask'
        OPTIONAL MATCH (t)-[:HAS_CHUNK]->(ch)
        RETURN t.id AS ticket_id, t.summary AS summary, collect(ch.text) AS chunks
        """, epic_key=epic_key)

    # รอบแรก: แค่จับคู่ (ยังไม่สร้างเส้น) เพื่อเห็นภาพรวมว่าชื่อไหนกำกวม —
    # ชื่อที่โผล่ในการ์ดเกิน MAX_IMPLEMENTS_PER_NODE ใบคือคำ prose ('pipeline' เคยชน 13 ใบ)
    # ไม่ใช่การเจาะจงโค้ด — ข้ามทั้ง node แล้วปล่อยให้ semantic mapper ตัดสิน (SCRUM-45)
    matches_per_ticket = {}
    tickets_per_node = {}
    for t in tickets:
        text = " ".join(filter(None, [t["summary"] or ""] + [c for c in (t["chunks"] or []) if c]))
        matched_ids = match_code_identifiers(text, nodes, scope_names)
        matches_per_ticket[t["ticket_id"]] = matched_ids
        for nid in matched_ids:
            tickets_per_node.setdefault(nid, []).append(t["ticket_id"])

    ambiguous = {nid for nid, tks in tickets_per_node.items()
                 if len(tks) > MAX_IMPLEMENTS_PER_NODE}
    if ambiguous:
        names = {n["node_id"]: n["name"] for n in nodes}
        logger.info(f"⚖️ ข้ามชื่อกำกวม {len(ambiguous)} ตัว (ชนเกิน {MAX_IMPLEMENTS_PER_NODE} ใบ): "
                    f"{sorted(names.get(a, a) for a in ambiguous)}")

    linked = 0
    for ticket_id, matched_ids in matches_per_ticket.items():
        keep = [m for m in matched_ids if m not in ambiguous]
        if keep:
            session.run("""
                MATCH (t:Ticket {id: $ticket_id})
                UNWIND $ids AS nid
                MATCH (c:CodeNode {node_id: nid})
                MERGE (c)-[r:IMPLEMENTS]->(t)
                SET r.source = 'exact'
                """, ticket_id=ticket_id, ids=keep)
            linked += len(keep)
            logger.info(f"🎯 exact-match: {ticket_id} ← {len(keep)} โหนด")
    return linked


def get_unmapped_code_nodes(session, epic_key: str, specific_file: str = None) -> list:
    """ดึง CodeNode ที่ยังไม่ได้ผูกกับตั๋วใบย่อยๆ"""
    
    base_query = """
    MATCH (c:CodeNode)-[:BELONGS_TO]->(e:Ticket {id: $epic_key})
    WHERE NOT (c)-[:IMPLEMENTS]->(:Ticket)
    AND c.embedding IS NOT NULL
    AND size(c.embedding) > 0
    """
    
    if specific_file:
        # THIS file, not every file with its basename: with "ENDS WITH agent.py" each of seven
        # changed agent.py files put all 262 unlinked nodes of every agent's agent.py before the
        # LLM — 1,834 questions a round for those alone (16 Nov 2026)
        base_query += "  AND c.file_path IN $files\n"
        
    base_query += (" RETURN c.node_id AS node_id, c.name AS name, c.type AS type, c.ai_summary AS summary,"
                   " c.embedding AS embedding, c.file_path AS file_path, c.map_asked AS map_asked")

    from core.tools.neo4j_ops import semantic_linkable
    result = session.run(base_query, epic_key=epic_key, files=_file_spellings(specific_file))
    # plain-word names and imports blocks link only when a card names them as code (12 Nov 2026)
    return [r.data() for r in result if semantic_linkable(r["name"] or "", r["type"] or "")]


# how many chunks the vector index is asked for before the epic filter: the index is global (every
# project's tickets), so asking for top_k and filtering afterwards left most code with no candidate
CANDIDATE_POOL = 200


def find_candidate_tickets(session, embedding_vector, top_k=5, epic_key: str = ""):
    """The tickets nearest to a code summary — only the epic's own cards and their Design Contracts
    (<KEY>-DESIGN, a child of its card) when `epic_key` is given (12 Nov 2026: the same scope the
    exact-match pass reads; before, it was "same key prefix", which offered cards no epic held and
    pulled the matcher toward broad early cards). Jira's Design subtasks are left out: they mirror
    the -DESIGN ticket."""
    query = f"""
    CALL db.index.vector.queryNodes('chunk_embedding', $pool, $embedding)
    YIELD node AS chunk, score
    MATCH (t:Ticket)-[:HAS_CHUNK]->(chunk)
    {"MATCH (t)-[:HAS_PARENT*1..2]->(:Ticket {id: $epic_key}) WHERE coalesce(t.type, '') <> 'Subtask'"
     if epic_key else ""}
    WITH t, max(score) AS score, head(collect(chunk.text)) AS details
    RETURN t.id AS ticket_id, t.summary AS summary, details, score
    ORDER BY score DESC
    LIMIT $top_k
    """
    result = session.run(query, pool=max(CANDIDATE_POOL, top_k), top_k=top_k,
                         embedding=embedding_vector, epic_key=epic_key)
    return [record.data() for record in result]


def ask_llm_to_match(code_name, code_summary, candidates, file_path: str = "") -> list:
    """ถามว่าโค้ดชิ้นนี้เขียนขึ้นเพื่อการ์ดใบไหน — ค่าตั้งต้นคือ "ไม่ใบไหนเลย"

    ที่ต้องเขียนใหม่ (26 ส.ค. 2026): candidate มาจาก vector search บนสรุปของโค้ดอยู่แล้ว
    ทุกใบที่ยื่นให้จึง "ฟังดูใกล้เคียง" โดยธรรมชาติ พอถามว่า "ใบไหนตรง" คำถามมันเชียร์ให้ตอบว่าตรง
    ผลคือฟังก์ชันชื่อ save เจ็ดตัวจากคนละไฟล์คนละโลก — ตั้งค่า Wi-Fi บน Raspberry Pi กับแก้ชื่อกลุ่ม
    บนเว็บ — ได้ชุดตั๋วเดียวกันเป๊ะทั้งเจ็ด ทั้งที่สรุปของแต่ละตัวเขียนต่างกันชัดเจน
    ข้อมูลมีพอให้แยก แต่คำถามไม่ได้บังคับให้แยก

    file_path ส่งเข้าไปด้วย: ชื่อ save + สรุปสั้นๆ ไม่พอให้แยก แต่ path บอกได้ทันทีว่าอยู่คนละระบบ
    """
    if not candidates:
        return []

    candidates_text = ""
    for i, cand in enumerate(candidates):
        candidates_text += f"{i + 1}. TICKET: {cand['ticket_id']} | SUMMARY: {cand['summary']}\n"

    system_prompt = """
    You map a piece of source code to the Jira ticket it was WRITTEN FOR.

    The candidates below were pre-selected by similarity search, so every one of them will sound
    related. Sounding related is not evidence. Default to matching NOTHING.

    Match a ticket ONLY if you can name the specific thing in that ticket's summary that THIS
    code implements. Do NOT match when:
    - the code is generic plumbing (a save handler, a form submit, a fetch wrapper, an entry point)
      that many different tickets would each need their own version of
    - the connection is only topical ("both are about groups", "both save something")
    - you would give the same answer for any other function with this name in a different file

    One ticket is the normal answer. Two is rare. Three or more means you are guessing — return
    an empty list instead.

    Output ONLY a valid JSON object:
    {
      "matched_tickets": ["SCRUM-XX"],
      "reason": "What in that ticket this specific code implements, or why nothing matched."
    }
    """

    user_prompt = f"""
    CODE FUNCTION: {code_name}
    FILE: {file_path or "(unknown)"}
    CODE SUMMARY: {code_summary}

    CANDIDATE TICKETS:
    {candidates_text}
    """

    messages = [
        {"role": "system", "content": system_prompt.strip()},
        {"role": "user", "content": user_prompt.strip()}
    ]

    try:
        # think=False for the same reason as summarize_code_node — and it matters more here,
        # because the greedy \{.*\} below would happily span from a brace inside the model's
        # reasoning to a brace inside the answer and parse neither. A failure is silent (returns
        # []), so a mis-parse does not look like an error: the code simply never gets linked.
        raw_text = query_qwen_with_retry(messages, temperature=0.1, think=False)

        if '<!DOCTYPE html>' in raw_text or 'Cloudflare' in raw_text or 'Bad gateway' in raw_text:
            logger.error(f"❌ LLM returned HTML error page instead of JSON for {code_name}")
            return None
        if raw_text.strip().startswith("Error:"):       # query_qwen's own failure string
            logger.error(f"❌ the matcher did not answer for {code_name}: {raw_text.strip()[:120]}")
            return None

        match = re.search(r'\{.*\}', raw_text.replace('\n', ' '), re.DOTALL)
        if match:
            parsed = json.loads(match.group(0))
            return list(parsed.get("matched_tickets") or [])
        logger.warning(f"⚠️ no JSON object in the matcher's reply for {code_name} "
                       f"({len(raw_text)} chars) — nothing linked")
        return None
    except Exception as e:
        logger.error(f"❌ LLM Parsing Error for {code_name}: {e}")
        return None


def question_print(summary: str, candidates: list) -> str:
    """What the matcher is asked, as one fingerprint: the code's summary and the cards offered.

    The matcher's normal answer is "none of these", and that answer left no trace — so every sync
    asked it again about every unlinked node (2,700 of Olympus's 3,738) and paid for the same
    "no". The same summary offered the same cards is the same question: it is asked once. It is
    asked again when the code changes (a new summary) or when a card it has never been offered
    comes near (a new candidate) — the two things that can change the answer."""
    import hashlib
    cards = ",".join(sorted(str(c.get("ticket_id") or "") for c in candidates or []))
    return hashlib.sha1(((summary or "").strip() + "\n" + cards).encode("utf-8")).hexdigest()


def remember_asked(session, node_id: str, fingerprint: str) -> None:
    session.run("MATCH (c:CodeNode {node_id: $id}) SET c.map_asked = $fp", id=node_id, fp=fingerprint)


def link_code_to_tickets(session, node_id, ticket_ids):
    if not ticket_ids:
        return
    query = """
    MATCH (c:CodeNode {node_id: $node_id})
    UNWIND $ticket_ids AS ticket_id
    MATCH (t:Ticket {id: ticket_id})
    MERGE (c)-[r:IMPLEMENTS]->(t)
    SET r.source = coalesce(r.source, 'semantic')
    """
    session.run(query, node_id=node_id, ticket_ids=ticket_ids)


# ── ด่านหลัง mapper: จับ "ตอบเหมือนกันหมด" = ไม่ได้แยกแยะ ────────────────────
# ไม่พึ่ง LLM และไม่ต้องรู้เฉลย — อ่านจากรูปของคำตอบเอง: ถ้าโหนดที่ชื่อเหมือนกันหลายตัว
# จากคนละไฟล์ ได้ชุดตั๋วเดียวกันเป๊ะทุกตัว แปลว่าตัวจับคู่ไม่ได้ดูตัวโค้ด มันดูแค่ชื่อ
# เคสจริง: save 7 ตัว (ตั้งค่า Wi-Fi บน RPi / แก้ชื่อกลุ่ม / แก้ค่าหารบิล) ได้ [MVPIT-2, 70, 10] เท่ากันหมด
UNDISCRIMINATING_MIN_COPIES = 3


def drop_undiscriminating_links(session, epic_key: str) -> int:
    # AI links only (12 Nov 2026): the same answer for every copy of a name is a sign the MAPPER
    # read the name — an exact or commit edge is evidence and was being deleted with them
    rows = [r.data() for r in session.run(
        "MATCH (c:CodeNode)-[:BELONGS_TO]->(:Ticket {id:$e}) "
        "MATCH (c)-[r:IMPLEMENTS]->(t:Ticket) WHERE coalesce(r.source, 'semantic') = 'semantic' "
        "RETURN c.node_id AS nid, c.name AS name, t.id AS tid", e=epic_key)]
    by_node, node_name = {}, {}
    for r in rows:
        by_node.setdefault(r["nid"], set()).add(r["tid"])
        node_name[r["nid"]] = r["name"]

    groups = {}
    for nid, tix in by_node.items():
        groups.setdefault(node_name[nid], []).append((nid, frozenset(tix)))

    victims = []
    for name, members in groups.items():
        if len(members) < UNDISCRIMINATING_MIN_COPIES:
            continue
        if len({tix for _nid, tix in members}) == 1:     # ทุกตัวตอบเหมือนกันเป๊ะ
            victims += [nid for nid, _ in members]
    if not victims:
        return 0
    res = session.run(
        "MATCH (c:CodeNode)-[r:IMPLEMENTS]->(:Ticket) WHERE c.node_id IN $ids "
        "AND coalesce(r.source, 'semantic') = 'semantic' "
        "DELETE r RETURN count(r) AS n", ids=victims).single()
    return res["n"] if res else 0


def run_auto_mapper(epic_key: str = "", target_file: str = None):
    logger.info(f"🚀 เริ่มต้น AI Auto-Mapper สำหรับ Epic {epic_key}...")
    if target_file:
        logger.info(f"🎯 โหมด: ทำงานเฉพาะไฟล์เป้าหมาย -> {target_file}")

    driver = GraphDatabase.driver(
        settings.NEO4J_URI,
        auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD)
    )

    try:
        with driver.session() as session:
            # SCRUM-43(b): exact-match ก่อน — ที่เหลือจากรอบนี้ค่อยให้ semantic + LLM เดา
            exact_count = run_exact_match_pass(session, epic_key, specific_file=target_file)
            if exact_count:
                logger.info(f"🎯 exact-match ผูกไปแล้ว {exact_count} โหนด")
            # 12 Nov 2026: then the cards whose commits WROTE the code (git blame) — evidence, so
            # the AI below only sees what neither the card's text nor the history can place
            from core.commit_links import run_commit_pass
            commit_count = run_commit_pass(session, epic_key, specific_file=target_file)
            if commit_count:
                logger.info(f"🧾 commit history ผูกไปแล้ว {commit_count} เส้น")

            unmapped_nodes = get_unmapped_code_nodes(session, epic_key, specific_file=target_file)

            if not unmapped_nodes:
                logger.info("🎉 ไม่มี CodeNode ที่ต้องการจับคู่ (หรือจับคู่ครบหมดแล้ว)")
                return
                
            logger.info(f"🔍 พบ CodeNode ที่ยังไม่ได้จับคู่ {len(unmapped_nodes)} โหนด")
            success_count = 0
            skipped = 0

            for i, node in enumerate(unmapped_nodes):
                node_id = node['node_id']
                name = node['name']
                summary = node['summary']
                embedding = node['embedding']

                logger.info(f"\n🔄 [{i + 1}/{len(unmapped_nodes)}] กำลังวิเคราะห์โค้ด: {name}")

                # candidates = the epic's own cards (vector search had dragged WM-* across
                # projects; then "same prefix" offered cards no epic held — 12 Nov 2026)
                candidates = find_candidate_tickets(session, embedding, top_k=4, epic_key=epic_key)

                if not candidates:
                    logger.warning(f"⚠️ ไม่พบตั๋วที่ใกล้เคียงสำหรับ {name}")
                    continue

                asked = question_print(summary, candidates)
                if node.get("map_asked") == asked:
                    skipped += 1
                    continue

                matched_tickets = ask_llm_to_match(name, summary, candidates,
                                                   file_path=node.get("file_path", ""))
                if matched_tickets is None:      # no verdict (the LLM failed) — ask again next time
                    continue
                remember_asked(session, node_id, asked)

                if matched_tickets:
                    logger.info(f"✅ AI จับคู่ {name} เข้ากับตั๋ว: {matched_tickets}")
                    link_code_to_tickets(session, node_id, matched_tickets)
                    success_count += 1
                else:
                    logger.info(f"🤷 AI มองว่า {name} ไม่ตรงกับตั๋วใบไหนเลยใน Candidate")

            if skipped:
                logger.info(f"⏭️ {skipped} โหนดเคยถามด้วยสรุปเดิมและการ์ดชุดเดิมแล้ว — ไม่ถามซ้ำ")

            dropped = drop_undiscriminating_links(session, epic_key)
            if dropped:
                logger.warning(f"🧹 ตัดเส้นที่ไม่ได้แยกแยะทิ้ง {dropped} เส้น")

        logger.info(f"\n🎉 Auto-Mapping เสร็จสิ้น! จับคู่สำเร็จ {success_count}/{len(unmapped_nodes)} โหนด")
    except Exception as e:
        logger.error(f"❌ Error in Auto-Mapper: {e}")
    finally:
        driver.close()


# ========================= MAIN PIPELINE FUNCTIONS =========================

def run_code_file_sync(file_path: str, epic_key: str = "") -> str:
    # SCRUM-39: "ยังไม่รองรับ" กับ "ไม่มีอะไร" เป็นคนละคำตอบ — ไฟล์ .ts ที่ตอบ "skipped" ทำให้คน
    # ตรวจความครบของกราฟเข้าใจว่าไฟล์นั้นว่าง ทั้งที่จริงคืออ่านไม่ออก. เช็คก่อน validate epic
    # เพราะคำตอบนี้ไม่ต้องพึ่งกราฟ
    suffix = Path(file_path).suffix.lower()
    if os.path.isfile(file_path) and suffix not in SUPPORTED_EXTENSIONS:
        msg = (f"⛔ ยังไม่รองรับนามสกุล {suffix or '(ไม่มีนามสกุล)'} — ไฟล์นี้ไม่ได้ถูกอ่าน "
               f"(รองรับ: {', '.join(sorted(SUPPORTED_EXTENSIONS))})")
        logger.warning(f"{msg}: {file_path}")
        return msg

    # ไฟล์ข้อมูล/generated ตอบตรงๆ เช่นเดียวกับนามสกุลที่ไม่รองรับ — ไม่ใช่ "Skipped" กำกวม
    if os.path.isfile(file_path):
        reason = data_file_reason(file_path)
        if reason:
            msg = f"🚧 ไม่เข้ากราฟ: {reason}"
            logger.warning(f"{msg}: {file_path}")
            return msg

    try:
        epic_key = validate_epic_key(epic_key)
    except ValueError as e:
        logger.error(str(e))
        return f"❌ {e}"

    if not os.path.exists(file_path):
        err_msg = f"❌ File not found: {file_path}"
        logger.error(err_msg)
        return err_msg

    logger.info(f"🚀 เริ่มต้นการรัน Sync Pipeline สำหรับไฟล์: {file_path} (Epic: {epic_key})")

    try:
        logger.info("\n" + "=" * 40 + "\n🛠️ STEP 1: AST Extraction\n" + "=" * 40)
        raw_nodes = scan_codebase(file_path, epic_key)

        if not raw_nodes:
            msg = f"⏭️ No interesting functions/classes found in {file_path}. Skipped."
            logger.info(msg)
            return msg

        logger.info("\n" + "=" * 40 + "\n🧠 STEP 2: AI Summarization\n" + "=" * 40)
        carry_unchanged(raw_nodes)          # same source = same summary and vectors, no LLM
        processed_nodes = process_extracted_nodes(raw_nodes)

        logger.info("\n" + "=" * 40 + "\n🕸️ STEP 3: Graph Ingestion\n" + "=" * 40)
        ingest_code_to_graph(processed_nodes)

        logger.info("\n" + "=" * 40 + "\n🎯 STEP 4: Auto-Mapper\n" + "=" * 40)
        run_auto_mapper(epic_key, file_path)

        success_msg = f"✅ SYNC COMPLETED FOR: {file_path} (Epic: {epic_key})"
        warning = epic_children_warning(epic_key)
        if warning:
            logger.warning(warning)
            success_msg += f"\n{warning}"
        logger.info(f"\n{success_msg}")
        return success_msg

    except Exception as e:
        err_msg = f"❌ Error during sync pipeline: {str(e)}"
        logger.error(err_msg)
        return err_msg


def run_recent_code_sync(repo_path: str, hours: int = 24, epic_key: str = "") -> str:
    try:
        epic_key = validate_epic_key(epic_key)
    except ValueError as e:
        logger.error(str(e))
        return f"❌ {e}"

    logger.info(f"🔍 Checking for modified CODE files in {repo_path} (Last {hours} hours)...")
    
    if not os.path.exists(repo_path):
        err_msg = f"❌ Repo path not found: {repo_path}"
        logger.error(err_msg)
        return err_msg

    try:
        cmd = ["git", "-C", repo_path, "log", f"--since={hours} hours ago", "--name-only", "--pretty=format:"]
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)

        # ⚠️ ใช้รายการเดียวกับ SUPPORTED_EXTENSIONS เสมอ ห้ามถือรายการของตัวเอง
        # เดิมตรงนี้ hardcode ไว้ 11 นามสกุลและไม่ได้ตามเมื่อ SUPPORTED_EXTENSIONS โตขึ้น
        # ผลที่วัดได้ 21 ต.ค. 2026: `.gd` (Godot, เข้ามาตอน b7b5241) และ `.sql` หายไปทั้งคู่
        # ⇒ sync อัตโนมัติมองไม่เห็นไฟล์ GDScript กับ migration ของทั้งโปรเจกต์ SOB2 เลย
        # และไม่มีใครรู้ เพราะมันไม่ error มันแค่ "ไม่เจอไฟล์ที่เปลี่ยน"
        # ตระกูลเดียวกับ _INDENT_SCOPED_SUFFIXES: รายการที่สองที่ไม่ได้อัปเดตพร้อมรายการหลัก
        # .md อยู่ในลิสต์หลักอยู่แล้วเพราะ SCRUM-39 ให้เอกสารเข้ากราฟด้วย
        valid_extensions = tuple(sorted(SUPPORTED_EXTENSIONS))
        exclude_patterns = ['venv/', '.venv/', '__pycache__/', 'node_modules/', '.git/']
        
        changed_files = list(set([
            f.strip() for f in result.stdout.split('\n') 
            if f.strip().endswith(valid_extensions) 
            and not any(f.strip().startswith(pattern) for pattern in exclude_patterns)
            and not any(exclude in f.strip() for exclude in ['venv', '__pycache__', 'node_modules'])
        ]))

        if not changed_files:
            msg = f"😴 No code files were changed in the last {hours} hours. (Epic: {epic_key})"
            logger.info(msg)
            return msg

        success_count = 0
        logger.info(f"📝 Found {len(changed_files)} changed code files. Starting sync...")
        
        for file_name in changed_files:
            full_path = os.path.join(repo_path, file_name)
            if os.path.exists(full_path):
                logger.info(f"🚀 Triggering sync for: {full_path}")
                run_code_file_sync(full_path, epic_key)
                success_count += 1

        return f"✅ Successfully synced {success_count} recently modified CODE files (Epic: {epic_key})."

    except subprocess.CalledProcessError as e:
        err_msg = f"❌ Git command failed (Is it a valid Git repo?): {e.stderr}"
        logger.error(err_msg)
        return err_msg
    except Exception as e:
        err_msg = f"❌ Error checking recent code files: {str(e)}"
        logger.error(err_msg)
        return err_msg


def run_full_sync_pipeline(project_root: str, epic_key: str = "", extra_excludes=None):
    epic_key = validate_epic_key(epic_key)  # raises — a full sync is too expensive to run and discard
    # เหตุผลเดียวกันใช้กับ path: scan_codebase log "Path not found" แล้วคืน 0 โหนด
    # ส่วน pipeline เดินต่อจนปิดท้ายว่า SUCCESS — ผู้เรียกได้ "สำเร็จ" ที่ไม่ได้ sync อะไรเลย
    if not project_root or not os.path.isdir(project_root):
        raise ValueError(
            f"project_root ไม่ใช่โฟลเดอร์ที่มีอยู่: {project_root!r} — หยุดก่อนรายงานผลสำเร็จปลอม")
    logger.info(f"🚀 เริ่มต้นการรัน Sync Pipeline สำหรับ Epic: {epic_key}")

    logger.info("\n" + "=" * 50 + "\n🛠️ STEP 1: AST Code Extraction\n" + "=" * 50)
    raw_nodes = scan_codebase(project_root, epic_key, extra_excludes=extra_excludes)
    logger.info(f"♻️ สแกนพบ {len(raw_nodes)} โหนดใหม่")

    logger.info("\n" + "=" * 50 + "\n🧠 STEP 2: AI Code Summarization\n" + "=" * 50)
    processed_nodes = process_extracted_nodes(raw_nodes)

    logger.info("\n" + "=" * 50 + "\n🕸️ STEP 3: Neo4j Graph Ingestion\n" + "=" * 50)
    ingest_code_to_graph(processed_nodes)

    logger.info("\n" + "=" * 50 + "\n🎯 STEP 4: AI Auto-Mapper (Link to Jira Tickets)\n" + "=" * 50)
    run_auto_mapper(epic_key)

    logger.info("\n✅✅✅ SYNC PIPELINE COMPLETED SUCCESSFULLY! ✅✅✅")


if __name__ == "__main__":
    import sys

    from core.utils import force_utf8_output
    force_utf8_output()

    if len(sys.argv) < 2:
        print("⚠️ Usage:")
        print("  1. Single File : python -m tools.sync_code_pipeline <file_path> [epic_key]")
        print("  2. Recent Files: python -m tools.sync_code_pipeline --recent <repo_path> <hours> [epic_key]")
        print("  3. Full Repo   : python -m tools.sync_code_pipeline --full <repo_path> <epic_key> "
              "[--exclude dir1,dir2]")
        sys.exit(1)

    if sys.argv[1] == "--full":
        if len(sys.argv) < 4:
            print("⚠️ Error: --full needs <repo_path> <epic_key>")
            sys.exit(1)
        extra = []
        if "--exclude" in sys.argv:
            extra = sys.argv[sys.argv.index("--exclude") + 1].split(",")
        run_full_sync_pipeline(sys.argv[2], sys.argv[3], extra_excludes=extra)

    elif sys.argv[1] == "--recent":
        if len(sys.argv) < 3:
            print("⚠️ Error: Missing arguments for --recent")
            print("Usage: python -m tools.sync_code_pipeline --recent <repo_path> <hours> [epic_key]")
            sys.exit(1)
            
        repo_path = sys.argv[2]
        hours_str = sys.argv[3] if len(sys.argv) > 3 else "24"
        try:
            hours = int(hours_str) if hours_str.strip() else 24
        except (ValueError, TypeError):
            hours = 24
        epic_key = sys.argv[4] if len(sys.argv) > 4 and sys.argv[4].strip() else ""
        
        result = run_recent_code_sync(repo_path, hours, epic_key)
        print(result)
        
    else:
        target_file = sys.argv[1]
        epic_key = sys.argv[2] if len(sys.argv) > 2 else ""
        
        result = run_code_file_sync(target_file, epic_key)
        print(result)