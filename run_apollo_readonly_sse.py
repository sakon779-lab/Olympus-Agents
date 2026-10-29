"""Apollo แบบ READ-ONLY เป็น remote MCP server (streamable-http) สำหรับต่อออกนอกเครื่องผ่าน tunnel

ปล่อยเฉพาะ tool ที่อ่าน (`consult_*` / `trace_* `/ `check_*`) ไม่ปล่อย tool ที่เขียนหรือมีผลข้างเคียง
(`sync_*`, `create_dashboard`, `cancel_job`) ตัว server รันบนเครื่องนี้ จึงเข้าถึง KB ในเครื่องได้ครบ
(Postgres + Neo4j) และอ่าน `.env` ในเครื่อง — ไม่มีความลับไหลออกไปกับตัว protocol

    python run_apollo_readonly_sse.py            # bind 127.0.0.1:8200 แล้วเอา port นี้ไปต่อ tunnel

**ใช้กับ Claude บนมือถือได้** โดยเพิ่มเป็น custom connector ที่ Customize > Connectors บน claude.ai
(Free/Pro/Max เพิ่มเองได้) connector ที่เพิ่มบนเว็บใช้ได้ในแอปมือถือด้วย ใส่ URL ของ tunnel + `/mcp`
Claude ยิงมาจาก **คลาวด์ของ Anthropic ไม่ใช่จากมือถือ** ดังนั้น endpoint ต้องเปิดถึงจากอินเทอร์เน็ตจริง
(Tailscale/VPN ใช้ไม่ได้ · MCP tunnel ของ Anthropic เองมีแต่แพลน Enterprise)

⚠️ **ไฟล์นี้ไม่มีการยืนยันตัวตนในตัวเอง** ใครถือ URL ก็เรียกได้ ก่อนเปิด tunnel ต้องมีอย่างน้อยหนึ่งข้อ:
  1. ใส่ความลับใน path (เช่น `/<32-hex>/mcp`) แล้วถือว่า URL คือกุญแจ — Claude เก็บ URL ให้เอง
  2. ถ้า dialog ของ connector มีช่อง **Request headers** (ยังเป็น beta เฉพาะบางองค์กร) ใส่ bearer token
  3. จำกัดที่ขอบ tunnel ให้รับเฉพาะ IP ขาออกของ Anthropic
และจำไว้ว่า `consult_database_stats` รัน SQL ที่โมเดลแต่งเองบน DB จริง — ด่าน `core/tools/sql_guard.py`
กันได้แค่ "อ่านเท่านั้น" ชั้นที่ควรพึ่งจริงคือให้ DB user เป็น read-only role
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import core.network_fix  # noqa: F401  (import side effects: network patching)

from core.config import settings
settings.CURRENT_AGENT_NAME = "Apollo"

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

# The full server registers every tool; its stdio run() is under `if __name__ == "__main__"`, so
# importing it only defines the tool functions (safe). We re-register just the read-only ones.
from mcp_servers.server_apollo import (
    consult_knowledge_base,
    consult_database_stats,
    consult_agent_effort,
    consult_technical_architecture,
    consult_ticket_comments,
    consult_qa_test_cases,
    trace_code_impact_analysis,
    check_test_execution_results,
    check_test_automation_coverage,
    check_job_status,
)

# ⚠️ รายการนี้ต้องครอบ tool ของ server_apollo ให้ครบทุกตัว — tool ที่ไม่อยู่ในนี้และไม่อยู่ใน
# WRITE_TOOLS คือ tool ที่ยังไม่มีใครตัดสินว่าปล่อยออกนอกเครื่องได้มั้ย `evals/test_apollo_readonly.py`
# จะแดงถ้ามีตัวตกหล่น · เคยตกหล่นมาแล้วจริง: ไฟล์นี้เขียน 27 ก.ค. ด้วย 8 ตัว แล้ว server โตเป็น 17
# โดยที่ไฟล์นี้ไม่ตาม (consult_agent_effort / consult_ticket_comments หายไปสองตัว เพิ่งเติม 29 ต.ค.)
READ_ONLY_TOOLS = [
    consult_knowledge_base,
    consult_database_stats,
    consult_agent_effort,
    consult_technical_architecture,
    consult_ticket_comments,
    consult_qa_test_cases,
    trace_code_impact_analysis,
    check_test_execution_results,
    check_test_automation_coverage,
    check_job_status,
]

# ตั้งใจไม่ปล่อย — เขียน/มีผลข้างเคียง ชื่อไว้ตรงนี้เพื่อให้ eval เทียบได้ว่าไม่มี tool ตัวไหนหลุดสำรวจ
WITHHELD_TOOLS = [
    "sync_codebase_async", "sync_jira_ticket", "sync_code_file",
    "sync_recent_code_updates", "sync_recent_updates", "create_dashboard", "cancel_job",
]

# Disable DNS-rebinding host validation so the request can arrive via the cloudflare tunnel host
# (default only allows localhost -> a tunneled request 421s). The tunnel + read-only tool set is the
# actual boundary here, not the Host header.
ro = FastMCP(
    "Olympus - Apollo (read-only)",
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)
for _fn in READ_ONLY_TOOLS:
    ro.tool()(_fn)

if __name__ == "__main__":
    ro.settings.host = "127.0.0.1"
    ro.settings.port = 8200
    # streamable-http (endpoint /mcp) tunnels far more reliably through cloudflare quick-tunnels than
    # SSE (which 421s on the edge). mcp-remote bridges either for Claude Desktop.
    print(f"🔎 Apollo READ-ONLY MCP (streamable-http) on http://127.0.0.1:8200/mcp — {len(READ_ONLY_TOOLS)} query tools", flush=True)
    ro.run(transport="streamable-http")
