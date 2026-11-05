"""
Jira Ticket Sync Pipeline Tools
"""

import sys
import os
# Add project root to Python path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

"""
รวบรวมฟังก์ชันที่เกี่ยวข้องกับการ sync Jira tickets จาก Apollo agent
"""

import json
import logging
import ast
import re
from typing import Dict, Any, List

# This pipeline IS Apollo's work, so it claims Apollo's identity itself rather than trusting
# every caller to remember. Run directly (python -c, a one-off script) the identity was never
# set, so `get_llm_config` fell back to the "Common" bucket — a whole day of KB syncing showed
# up as 212 anonymous calls while the token dashboard showed Apollo doing nothing at all.
# Identity also picks the model and the workspace, so getting it wrong is not only a reporting
# problem. A caller that has already chosen an identity keeps it.
from core.config import settings  # noqa: E402

# "Common" is the DEFAULT the thread-local returns when nobody set a name — it is truthy, so a
# plain falsy check never fires. Claim Apollo unless a caller genuinely chose something else.
if getattr(settings, "CURRENT_AGENT_NAME", None) in (None, "", "Common"):
    settings.CURRENT_AGENT_NAME = "Apollo"

# Logging Setup
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - [Jira Sync] %(message)s')
logger = logging.getLogger("JiraSyncPipeline")


# The fields the extraction prompt asks for. Used both to recognise the right JSON object among
# whatever else the model wrote, and to judge afterwards whether the extraction actually happened.
_EXTRACTION_FIELDS = ("business_logic", "technical_spec", "test_scenarios")

# How many times to ask before giving up and reporting DEGRADED. Two is enough: the failure is a
# formatting slip, and a model that writes prose around the JSON twice will not stop on the third.
EXTRACTION_ATTEMPTS = int(os.getenv("JIRA_EXTRACTION_ATTEMPTS", "2"))


def _scan_json_objects(text: str) -> List[Dict[str, Any]]:
    """Every balanced {...} in `text` that parses as a JSON object, in order.

    _extract_all_jsons only keeps dicts carrying an "action" key — it was written for the agent
    loop's tool calls, and an extraction result has no "action", so it never matched here. The
    whole parser therefore fell through to json.loads() on the entire reply, which fails the moment
    the model writes one sentence around the JSON. That is exactly how PLRS-98 was saved with a
    one-character business_logic: the model added a note about the instructions, json.loads raised,
    the parser returned {}, and every field became the "-" placeholder.
    """
    found = []
    decoder = json.JSONDecoder()
    idx = text.find("{")
    while idx != -1:
        try:
            obj, end = decoder.raw_decode(text, idx)
            if isinstance(obj, dict):
                found.append(obj)
                idx = text.find("{", end)
                continue
        except ValueError:
            pass
        idx = text.find("{", idx + 1)
    return found


def robust_json_parser(text: str) -> Dict[str, Any]:
    """ พยายามแกะ JSON หรือ Python Dict จาก Text ให้ได้ """
    # 1. ลองใช้ Parser ตัวเก่งของคุณ _extract_all_jsons
    extracted = _extract_all_jsons(text)
    if extracted:
        return extracted[0]  # เอาตัวแรกที่เจอ

    # 2. ถ้าไม่เจอ ลองท่าไม้ตาย clean string
    try:
        clean = text.strip()
        if clean.startswith("```json"): clean = clean[7:]
        if clean.startswith("```"): clean = clean[3:]
        if clean.endswith("```"): clean = clean[:-3]
        return json.loads(clean.strip())
    except:
        pass

    # 3. The reply was not pure JSON. Find the object that carries the fields we asked for, so
    #    prose around it (or before it) costs nothing.
    candidates = _scan_json_objects(text)
    for obj in candidates:
        if any(k in obj for k in _EXTRACTION_FIELDS):
            return obj
    return candidates[0] if candidates else {}


def _no_json_reason(reply: str) -> str:
    """Why a reply held no JSON — so the log names the cause instead of the symptom."""
    reply = reply or ""
    if not reply.strip():
        return "the model returned nothing"
    if "{" not in reply:
        return (f"the model's reply ({len(reply)} chars) contains no JSON object at all — it "
                f"answered in prose")
    if reply.count("{") > reply.count("}"):
        return (f"the model's reply ({len(reply)} chars) ends mid-object — it hit the output "
                f"budget (num_predict) before finishing the JSON")
    return f"the model's reply ({len(reply)} chars) did not parse into a JSON object"


def extraction_problems(data: Dict[str, Any], raw_content: str, reply: str = None) -> List[str]:
    """What is wrong with an extraction result — empty list means it is worth saving.

    A sync that writes placeholders is worse than one that fails: `save_knowledge` succeeds, the
    caller reports ✅, and the ticket now holds "-" where its requirements used to be. Nobody looks
    again, because nothing said anything was wrong. This is the same class as the DEGRADED KB
    writes found on 2026-08-03 — a silent success that quietly deletes knowledge.

    The bar scales with the source. A one-line card has nothing to extract and must not be failed
    for it; a card with a real description that yields nothing has certainly gone wrong.
    """
    problems = []
    source_len = len((raw_content or "").strip())

    if not isinstance(data, dict) or not data:
        return [_no_json_reason(reply) if reply is not None
                else "the model's reply did not parse into a JSON object at all"]

    def _text_of(field):
        value = data.get(field)
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        return "" if value is None else str(value).strip()

    # A card with a substantial description that produced no business_logic did not get read.
    if source_len >= 200:
        body = _text_of("business_logic")
        if len(body) < 40 or body in ("-", "N/A", "None", "null", "{}", "[]"):
            problems.append(f"business_logic is empty/placeholder ({len(body)} chars) "
                            f"while the ticket has {source_len} chars of content")

    # technical_spec and test_scenarios are legitimately absent on some cards, so they are only
    # damning together: all three empty means the parse failed, not that the card was terse.
    if source_len >= 400 and all(len(_text_of(f)) < 20 for f in _EXTRACTION_FIELDS):
        problems.append("business_logic, technical_spec and test_scenarios are ALL empty — "
                        "this is a failed parse, not a terse ticket")

    return problems


def _extract_all_jsons(text: str) -> List[Dict[str, Any]]:
    """ robust JSON extractor handling multiple blocks and python dict strings """
    results = []
    decoder = json.JSONDecoder()
    pos = 0
    while pos < len(text):
        try:
            search = ast.literal_eval(re.search(r"\{", text[pos:]).group())
            start_index = pos + text[pos:].find("{")
            obj, end_index = decoder.raw_decode(text, idx=start_index)
            if isinstance(obj, dict) and "action" in obj:
                results.append(obj)
            pos = end_index
        except:
            pos += 1

    # Fallback for Python dict strings
    if not results:
        try:
            matches = re.findall(r"(\{.*?\})", text, re.DOTALL)
            for match in matches:
                try:
                    clean = match.replace("true", "True").replace("false", "False").replace("null", "None")
                    obj = ast.literal_eval(clean)
                    if isinstance(obj, dict) and "action" in obj: results.append(obj)
                except:
                    continue
        except:
            pass

    return results


def sync_recent_jira_to_graph(hours: int = 24) -> str:
    """Tool สำหรับให้ Apollo สั่งดึงตั๋วล่าสุดจาก Jira แล้วอัดเข้า Graph Database"""
    print(f"🔄 [Jira Sync Tool] Syncing Jira issues updated in last {hours} hours...")

    # 1. ดึง Key ของตั๋วที่เพิ่งอัปเดต (จาก jira_ops.py)
    from core.tools.jira_ops import get_recently_updated_issues, get_jira_issue
    from core.tools.neo4j_ops import sync_ticket_to_graph
    
    issues_list = get_recently_updated_issues(hours)
    if not issues_list:
        return "✅ Graph Sync Complete: No new tickets found in the specified timeframe."

    success_count = 0
    # 2. วนลูปดึงรายละเอียดตั๋วทีละใบ แล้วยัดลง Graph
    for issue in issues_list:
        issue_key = issue.get("key")
        if not issue_key: continue

        # ใช้ Tool เดิมที่มีอยู่แล้วดึงรายละเอียด
        details = get_jira_issue(issue_key)
        if details.get("success"):
            # โยนเข้า Neo4j
            is_saved = sync_ticket_to_graph(details)
            if is_saved:
                success_count += 1

    return f"✅ Graph Sync Complete: Successfully updated {success_count} out of {len(issues_list)} tickets to Neo4j Graph."


def sync_recent_tickets(hours: int = 24) -> str:
    """
    Automatically syncs tickets that were updated within the last N hours.
    Useful for keeping the knowledge base fresh.
    """
    # 🟢 [LAZY LOAD]
    from core.tools.jira_ops import get_recently_updated_issues
    logger.info(f"🔄 Starting batch sync for the last {hours} hours...")

    # 1. ไปดึง Keys มา
    issue_keys = get_recently_updated_issues(hours)

    if not issue_keys:
        return f"✅ No tickets were updated in the last {hours} hours. Everything is up to date!"

    # 2. วนลูป Sync ทีละตัว (ใช้ function sync_ticket เดิมที่มีอยู่)
    sync_results = []
    for key in issue_keys:
        try:
            status = sync_ticket_to_knowledge_base(key)
            sync_results.append(f"- {key}: {status}")
        except Exception as e:
            import traceback
            logger.error(f"❌ Failed to sync {key}: {e}")
            logger.error(f"❌ Full traceback: {traceback.format_exc()}")
            sync_results.append(f"- {key}: FAILED (Error: {str(e)})")

    return f"🚀 Sync Complete for the last {hours}h:\n" + "\n".join(sync_results)


def _image_contract_chunks(issue_key: str) -> list:
    """SCRUM-54: รูปแนบของตั๋ว → chunk ชนิด UI contract

    รูป mockup ที่กฎ [WEB] บังคับแปะ เคยหายเงียบตอน sync (KB เห็นแต่ข้อความ) — ตอนนี้ VLM
    (default: Qwen2.5-VL บน Ollama เครื่องเรา — ของ confidential ไม่ออกนอกเครื่อง; สลับ
    provider ได้ทาง .env) อ่านรูปเป็น UI contract แล้วเก็บเป็น chunk ของตั๋วเดียวกัน
    ค้นเจอเหมือนเนื้อตั๋ว พร้อม 🔗 Reference ชี้กลับไปที่ไฟล์แนบจริง

    fail-open ทั้งเส้น: Jira พัง/VLM พัง/รูปอ่านไม่ออก = ข้ามรูปนั้น sync เดินต่อ
    คืน (chunks, warnings) — warnings คือเพดานที่ชน (ขนาด/จำนวนรูป) ต้องขึ้นไปถึงผลลัพธ์
    sync ให้คนเห็น จะได้รู้ว่าต้องปรับ VLM_MAX_* ใน .env ไหม (user ขอ)"""
    try:
        from core.tools.jira_ops import get_issue_image_attachments
        from core.vlm_client import describe_image

        images, warnings = get_issue_image_attachments(issue_key)
        out = []
        for att in images:
            logger.info(f"🖼️ VLM reading attachment: {att['filename']}")
            contract = describe_image(att["content"])
            if not contract:
                warnings.append(f"VLM อ่านรูป {att['filename']} ไม่สำเร็จ — รูปนี้ไม่เข้า KB")
                continue
            text = (f"UI CONTRACT จากรูปแนบ \"{att['filename']}\" (สกัดด้วย VLM):\n"
                    f"{contract}\n"
                    f"🔗 Reference: {att['attachment_url']}")
            out.append((f"image {att['filename']}", text))
            # 5 Nov 2026: the picture is also an Asset (sha256 → both KB copies) so a re-sync
            # knows the file was read, with which model, and a reader can get back to it
            from datetime import datetime
            from core import media_ingest
            media_ingest.store_asset({
                "id": media_ingest.sha256(att["content"]), "issue_key": issue_key, "kind": "image",
                "filename": att["filename"], "mime": att.get("mime", "image/*"),
                "uri": att["attachment_url"], "bytes": len(att["content"]), "duration_s": 0.0,
                "model": f"vlm:{settings.VLM_MODEL}",
                "extracted_at": datetime.now().isoformat(timespec="seconds"), "text": contract})
        return out, warnings
    except Exception as e:
        logger.error(f"❌ image chunks for {issue_key} failed (sync continues): {e}")
        return [], [f"เส้นรูปแนบพังทั้งเส้น ({type(e).__name__}) — ตั๋วนี้ sync เฉพาะข้อความ"]


def _media_contract_chunks(issue_key: str) -> tuple:
    """5 Nov 2026: audio/video attachments → transcript (+ keyframes for video) as chunks of the
    ticket, each with a `#t=` Reference, plus an Asset per file (core/media_ingest). Same
    fail-open contract as the image path: nothing here can stop the ticket's text from syncing."""
    try:
        from core.tools.jira_ops import get_issue_media_attachments
        from core.media_ingest import media_chunks
        media, warnings = get_issue_media_attachments(issue_key)
        if not media:
            return [], warnings
        chunks, more = media_chunks(issue_key, media)
        return chunks, warnings + more
    except Exception as e:
        logger.error(f"❌ media chunks for {issue_key} failed (sync continues): {e}")
        return [], [f"เส้นเสียง/วิดีโอแนบพังทั้งเส้น ({type(e).__name__}) — ตั๋วนี้ sync เฉพาะข้อความและรูป"]


def sync_ticket_to_knowledge_base(issue_key: str) -> str:
    """
    Orchestrate the sync process:
    Read Jira -> Extract Info using LLM & Embeddings -> Delegate to knowledge_ops to save (SQL + Graph)
    """
    # 🟢 [LAZY LOAD]
    from core.tools.jira_ops import get_jira_issue
    from core.tools.knowledge_ops import save_knowledge
    from core.tools.chunking import ticket_sections
    from core.llm_client import query_qwen_with_retry, get_text_embedding  # ✅ โหลด Tool สำหรับทำ Vector

    logger.info(f"🔄 Syncing Ticket to Databases: {issue_key}")

    # 1. ดึงข้อมูลครั้งเดียวจาก Jira (One Shot)
    ticket_data = get_jira_issue(issue_key)

    # เช็คว่า Error ไหม
    if not ticket_data or not ticket_data.get("success"):
        return f" Sync Failed: {ticket_data.get('error', 'Failed to fetch data from Jira')}"

    logger.info(f" Extracting knowledge via LLM for {issue_key}...")

    #  Extract Variables  for 
    raw_content = ticket_data["ai_content"]
    real_status = ticket_data["status"]
    real_type = ticket_data["issue_type"]
    real_summary = ticket_data["summary"]
    real_parent_key = ticket_data.get("parent_key")
    real_issue_links = ticket_data.get("issue_links")
    real_assignee = ticket_data.get("assignee")
    real_story_point = ticket_data.get("story_point")
    real_epic_key = ticket_data.get("epic_key")
    real_epic_name = ticket_data.get("epic_name")
    
    # [NEW] Fallback: Find root epic if epic_key is None
    if not real_epic_key:
        from core.tools.jira_ops import find_root_epic
        real_epic_key = find_root_epic(ticket_data.get("issue_key"))

    # ใช้สมอง (Qwen) สรุปข้อมูล
    # 🟢 [NEW] Update raw_content with resolved epic key
    if real_epic_key:
        raw_content = raw_content.replace(f"EPIC: None", f"EPIC: {real_epic_key}")
    
    extraction_prompt = [
        {"role": "system", "content": """
        You are a Data Extractor parsing Jira ticket content into structured JSON.
        Extract the following fields strictly:
        - summary: The title of the ticket.
        - status: The current status (e.g., To Do, Done).
        - business_logic: The core rules and requirements.
        - technical_spec: API endpoints, database changes, or technical constraints.
        - test_scenarios: Test cases and validation requirements.
        - issue_type: (Story, Bug, Task, Epic, Subtask).
        - epic_key: The Epic this ticket belongs to (extract from EPIC: field).

        EXTRACT GRAPH ENTITIES (Crucial):
        - components: List of technical components/systems mentioned (e.g., ["Payment API", "PostgreSQL", "Frontend UI"]). Empty list if none.
        - implicit_depends_on: List of OTHER ticket keys mentioned in text that this ticket depends on (e.g., ["SCRUM-29", "SCRUM-31"]). Empty list if none.

        STRICT RULES:
        1. Use double quotes (") for keys and string values.
        2. Escape inner quotes properly (e.g. "behavior": "Returns \\"Error\\" message").
        3. Do NOT use single quotes (') for JSON strings.
        4. Output JSON ONLY. No markdown, no explanations.
        """},
        {"role": "user", "content": f"Parse this ticket content:\n\n{raw_content}"}
    ]

    try:
        # Helper Serialize
        def safe_serialize(obj):
            if isinstance(obj, (dict, list)):
                return json.dumps(obj, ensure_ascii=False, indent=2)
            return str(obj) if obj else "-"

        # 🛡️ Save-time content gate: extract, check what came back, and ask again if it is empty.
        # Retrying is worth it because this failure is flaky, not deterministic — PLRS-98 produced
        # a placeholder on the first call and a full extraction on the second, same prompt.
        data, problems, content_text = {}, [], ""
        for attempt in range(1, EXTRACTION_ATTEMPTS + 1):
            prompt = list(extraction_prompt)
            if attempt > 1:
                prompt.append({"role": "user", "content":
                               "Your previous reply could not be used: " + "; ".join(problems) +
                               ". Reply with the JSON object ONLY — no preamble, no commentary, "
                               "no markdown fence — and fill business_logic from the ticket text."})

            # think=False is not a tuning preference here, it is the difference between getting
            # JSON and getting nothing. deepseek-v4-flash has thinking ON by default and its
            # reasoning arrives inside `content`: on a design-contract subtask (11.5k chars of
            # ticket, most of it already JSON) the model reasoned for the entire 8000-token output
            # budget and was cut off BEFORE writing a single character of the answer. The reply
            # then contains no JSON at all — no parser can rescue that. Structured output must
            # not share its output budget with the model's thinking.
            content_text = (query_qwen_with_retry(prompt, think=False) or "").strip()

            # 🛡️ Safety Clean
            if content_text.startswith("```json"): content_text = content_text[7:]
            if content_text.endswith("```"): content_text = content_text[:-3]
            content_text = content_text.strip()

            # แปลงเป็น Dict (เรียกใช้ Global Helper robust_json_parser)
            data = robust_json_parser(content_text)
            problems = extraction_problems(data, raw_content, reply=content_text)
            if not problems:
                break
            logger.warning(f"⚠️ {issue_key} extraction attempt {attempt}/{EXTRACTION_ATTEMPTS} "
                           f"rejected: {'; '.join(problems)}")

        if problems:
            # Every attempt came back empty. Keep the raw ticket text — losing it is the actual
            # harm — but do NOT report success: the caller has to be able to tell this apart.
            save_knowledge(
                issue_key=issue_key,
                summary=real_summary,
                status=real_status,
                business_logic=f"[EXTRACTION FAILED] raw ticket content:\n{raw_content[:4000]}",
                technical_spec="-",
                test_scenarios="-",
                issue_type=real_type,
                parent_key=real_parent_key,
                issue_links=real_issue_links,
                assignee=real_assignee,
                story_point=real_story_point,
                epic_key=real_epic_key,
                epic_name=real_epic_name,
                ticket_data=ticket_data,
            )
            return (f"⚠️ DEGRADED — {issue_key} saved WITHOUT extracted knowledge after "
                    f"{EXTRACTION_ATTEMPTS} attempts: {'; '.join(problems)}. "
                    f"Raw ticket text was kept; re-run the sync for this ticket.")

        vector_ready_text = f"""
                TICKET: {issue_key}
                SUMMARY: {real_summary}
                TYPE: {real_type}
                STATUS: {real_status}
                BUSINESS LOGIC: {safe_serialize(data.get("business_logic"))}
                TECHNICAL SPEC: {safe_serialize(data.get("technical_spec"))}
                COMPONENTS: {", ".join(data.get("components", []))}
                """

        # 🎯 [NEW] ดึง Vector Embedding ก่อนเซฟ
        embedding_vector = get_text_embedding(vector_ready_text)
        # 👇 [เพิ่มบรรทัดนี้ลงไปเพื่อแอบดู] 👇
        print(f"📊 DEBUG Vector Size: {len(embedding_vector)} dimensions")


        # SCRUM-54: อ่านรูปแนบก่อนเซฟ — ได้ทั้ง chunk และคำเตือนเพดาน (ถ้าชน)
        image_chunks, image_warnings = _image_contract_chunks(issue_key)
        # 5 Nov 2026: + เสียง/วิดีโอแนบ (transcript + keyframe) — chunk ของตั๋วเดียวกัน
        media_chunks, media_warnings = _media_contract_chunks(issue_key)
        image_chunks, image_warnings = image_chunks + media_chunks, image_warnings + media_warnings

        # 🗄️ โยนทุกอย่างให้ knowledge_ops จัดการเซฟ (SQL + Neo4j Graph)
        result = save_knowledge(
            issue_key=issue_key,
            summary=real_summary,
            status=real_status,
            business_logic=safe_serialize(data.get("business_logic")),
            technical_spec=safe_serialize(data.get("technical_spec")),
            test_scenarios=safe_serialize(data.get("test_scenarios")),
            issue_type=real_type,
            parent_key=real_parent_key,
            issue_links=real_issue_links,
            assignee=real_assignee,
            story_point=real_story_point,
            epic_key=real_epic_key,
            epic_name=real_epic_name,
            # ✅ โยนของใหม่ไปให้ท่อ Neo4j ด้านในทำต่อ
            ticket_data=ticket_data,
            extracted_data=data,
            embedding_vector=embedding_vector,
            raw_text=raw_content,
            # A ticket written in the house `== Section ==` style becomes one chunk PER section, so
            # a hit can point at "Acceptance criteria" rather than the whole card. The single
            # embedding above stays as the fallback for descriptions with no headers.
            # SCRUM-54: + chunk จากรูปแนบ (UI contract ที่ VLM สกัด) — ค้นได้เหมือนเนื้อตั๋ว
            chunks=ticket_sections(raw_content) + image_chunks,
        )

        # คำเตือนเพดานรูปต้องอยู่ในผลลัพธ์ที่คนเห็น ไม่ใช่จมใน log (บทเรียน "อย่าเชื่อสถานะ
        # COMPLETED ต้องอ่านผลรายบรรทัด" ใช้กับตัวเราเองด้วย)
        warn_text = "".join(f"\n⚠️ {w}" for w in image_warnings)
        return f"✅ Sync Flow Completed for {issue_key}!{warn_text}\nDetails: {result}"

    except json.JSONDecodeError as je:
        logger.error(f" JSON Error: {je} \nRaw Text: {content_text}")
        save_knowledge(
            issue_key=issue_key,
            summary=f"[AI Error] {real_summary}",
            status=real_status,
            business_logic=f" AI Parsing Failed. Raw Content:\n{raw_content[:2000]}",
            technical_spec="-",
            test_scenarios="-",
            issue_type=real_type,
            parent_key=real_parent_key,
            issue_links=real_issue_links,
            assignee=real_assignee,
            story_point=real_story_point,
            epic_key=real_epic_key,
            epic_name=real_epic_name,
            ticket_data=ticket_data  # ส่งข้อมูลดิบไปให้รอดำเนินการทำ Graph ได้แม้ AI จะพัง
        )
        return f" Synced {issue_key} (Meta PostgREST OK, but AI Analysis failed). Saved raw content."

    except Exception as e:
        logger.error(f" General Error: {e}")
        save_knowledge(
            issue_key=issue_key,
            summary=f"[Error] {real_summary}",
            status=real_status,
            business_logic=f" Error Occurred. Raw Content:\n{raw_content[:2000]}",
            technical_spec="-",
            test_scenarios="-",
            issue_type=real_type,
            parent_key=real_parent_key,
            issue_links=real_issue_links,
            assignee=real_assignee,
            story_point=real_story_point,
            epic_key=real_epic_key,
            epic_name=real_epic_name,
            ticket_data=ticket_data  # ส่งข้อมูลดิบไปให้รอดำเนินการทำ Graph ได้แม้ AI จะพัง
        )
        # A degraded sync must NAME what broke and must not read like a success. PLRS-55 and
        # PLRS-73 both came back "Synced ... but an error occurred", the MCP job wrapped that in
        # ✅ COMPLETED, and the KB quietly kept serving a raw dump instead of the parsed record —
        # the failure was flaky (one retry fixed both), so without the reason in the message
        # nobody would ever know which tickets had degraded or why.
        return (f"⚠️ DEGRADED: {issue_key} saved as RAW CONTENT only — the parsed record was NOT "
                f"written. Reason: {type(e).__name__}: {e}. Re-run the sync for this ticket.")


if __name__ == "__main__":
    import sys

    from core.utils import force_utf8_output
    force_utf8_output()

    # 1.  Validate and parse command line arguments
    if len(sys.argv) > 1:
        try:
            hours = int(sys.argv[1])
            if hours < 1:
                print("Error: LOOKBACK_HOURS must be greater than 0")
                sys.exit(1)
        except ValueError:
            print("Error: LOOKBACK_HOURS must be a valid number")
            sys.exit(1)
    else:
        hours = 24
    
    # 2.  Display start message
    print(f"Jira Sync Pipeline: Starting sync for the last {hours} hours...")
    from datetime import datetime
    print(f"Timestamp: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    
    # 3.  Execute main sync function
    try:
        result = sync_recent_tickets(hours)
        print(result)
        
        # 4.  Provide clear completion status
        if "No tickets were updated" in result:
            print("STATUS: No sync needed - all tickets up to date")
        elif "Sync Complete" in result:
            print("STATUS: Sync completed successfully")
        else:
            print("STATUS: Sync completed with warnings")
            
    except Exception as e:
        logger.error(f"Pipeline failed: {e}")
        print(f"CRITICAL ERROR: {e}")
        sys.exit(1)
