# -*- coding: utf-8 -*-
"""SCRUM-56 gate 3 ชั้น deterministic: contract literal ต้องอยู่ในโค้ดจริง verbatim

หลัก: error detail + html anchor ถูก assert ตรงตัวอักษรทุกชั้นปลายน้ำ (smoke/CSV/robot) —
โค้ดที่ paraphrase = แดงทั้งกระดานแน่นอน จึง REJECT ได้โดยไม่ต้องพึ่ง LLM · fail-open เมื่อเช็คไม่ได้
"""
import os
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings

settings.CURRENT_AGENT_NAME = "Themis"

import agents.themis.agent as ta

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


print("== searchable fragment: what can honestly be searched for ==")
check("plain string -> itself", ta._searchable_fragment("Invalid email or password") == "Invalid email or password")
check("placeholder string -> longest literal fragment",
      ta._searchable_fragment("จองในชื่อ {name} (บัญชีที่ล็อกอินอยู่)") == "(บัญชีที่ล็อกอินอยู่)")
check("all-placeholder -> None (unverifiable)", ta._searchable_fragment("{x}{y}") is None)
check("only tiny fragments left -> None", ta._searchable_fragment("ab {n} cd") is None)
check("empty -> None", ta._searchable_fragment("  ") is None)

print("== collecting the contract's literals ==")
CONTRACT = {
    "error_contract": [
        {"condition": "bad login", "status": 401, "body": {"detail": "Invalid email or password"}},
        {"condition": "no bridge", "status": 200,
         "body": {"detail": "No driver linked to this account — please log out and log in again"}},
        {"condition": "redirect", "status": 303, "location": "/web/login"},  # no body → ไม่เก็บ
    ],
    "success": {"status": 200, "body": {"html_contains": "การจองของฉัน"}},
    "endpoints": [
        {"method": "GET", "path": "/web/staff",
         "success": {"status": 200, "html_contains": ["จอดอยู่", "เกินเวลา"]}},
    ],
    "worked_examples": [
        {"input": {}, "expected": {"html_contains": ["การจองของฉัน", "ว่าง"]}},
    ],
}
lits = ta._contract_literals(CONTRACT)
kinds = {}
for kind, lit in lits:
    kinds.setdefault(kind, []).append(lit)
check("two error details collected (redirect row skipped)", len(kinds.get("error detail", [])) == 2)
check("anchors from success + endpoints + worked_examples, deduped",
      sorted(kinds.get("html anchor", [])) == ["การจองของฉัน", "จอดอยู่", "ว่าง", "เกินเวลา"])

print("== the gate against a fake workspace ==")
ws = tempfile.mkdtemp(prefix="code_gate_")
os.makedirs(os.path.join(ws, "src"))
os.makedirs(os.path.join(ws, "templates"))
os.makedirs(os.path.join(ws, ".venv", "lib"))
with open(os.path.join(ws, "src", "auth.py"), "w", encoding="utf-8") as f:
    # detail ยาวถูก black หั่นเป็น implicit concatenation — gate ต้องยังเจอ
    f.write('DETAIL = ("No driver linked to this account — "\n'
            '          "please log out and log in again")\n'
            'LOGIN_ERR = "Invalid email or password"\n')
with open(os.path.join(ws, "templates", "staff.html"), "w", encoding="utf-8") as f:
    f.write("<div>จอดอยู่</div><div>เกินเวลา</div><div>ว่าง</div>\n")
with open(os.path.join(ws, "templates", "bookings.html"), "w", encoding="utf-8") as f:
    f.write("<h1>การจองของฉัน</h1>\n")
with open(os.path.join(ws, ".venv", "lib", "junk.py"), "w", encoding="utf-8") as f:
    f.write('X = "ghost string that must not count"\n')

ran, gaps, verified = ta._code_rules_gate(CONTRACT, workspace=ws)
check("gate ran", ran)
check("everything present -> no gaps", gaps == [])
check("verified evidence names the file",
      any("auth.py" in v for v in verified) and any("staff.html" in v for v in verified))
check("wrapped/concatenated long string still found",
      any("No driver linked" in v for v in verified))

# ลบ anchor หนึ่งตัวออกจาก template → ต้อง fail พร้อมชี้ string ตรงตัว
os.remove(os.path.join(ws, "templates", "bookings.html"))
ran, gaps, verified = ta._code_rules_gate(CONTRACT, workspace=ws)
check("missing anchor -> gap", ran and len(gaps) == 1)
check("gap names the exact string", gaps and "การจองของฉัน" in gaps[0])
check("gap explains the downstream cost", gaps and "robot" in gaps[0])

print("== runtime-rendered strings must not false-reject (23 Aug sweep classes) ==")
DYN_CONTRACT = {
    "error_contract": [
        # f-string field prefix: โค้ดมี f"{field} must be an ISO 8601 datetime" (PLRS-81)
        {"condition": "bad dt", "status": 400,
         "body": {"detail": "start_at must be an ISO 8601 datetime"}},
    ],
    "success": {"status": 200, "body": {"html_contains": [
        "ลานจอด: 3",          # template มี 'ลานจอด: {{ n }}' (PLRS-23)
        "3/10",                # dynamic ล้วน สั้นเกิน verify (PLRS-46)
        "Central Plaza",       # data จาก input ของ example (PLRS-49)
        "ลองจองจากหน้า sandbox ก่อน",  # มี <a> tag คั่นกลางประโยค (PLRS-89)
    ]}},
    "worked_examples": [{"input": {"name": "Central Plaza"}, "expected": {}}],
}
with open(os.path.join(ws, "src", "views.py"), "w", encoding="utf-8") as f:
    f.write('detail=f"{field} must be an ISO 8601 datetime"\n')
with open(os.path.join(ws, "templates", "summary.html"), "w", encoding="utf-8") as f:
    f.write('<div>ลานจอด: {{ lot_count }}</div>\n'
            '<span>ลองจองจากหน้า <a class="link" href="/web/sandbox">sandbox</a> ก่อน</span>\n')
ran, gaps, verified = ta._code_rules_gate(DYN_CONTRACT, workspace=ws)
check("gate ran on dynamic contract", ran)
check("no false rejects across all four classes", gaps == [])
check("f-string prefix matched as dynamic", any("dynamic part" in v and "ISO 8601" in v for v in verified))
check("template-variable anchor matched as dynamic", any("ลานจอด" in v for v in verified))
check("too-short anchor skipped with a note, not gapped", any("3/10" in v and "NOT verified" in v for v in verified))
check("example-input data recognised as data-borne", any("Central Plaza" in v and "data" in v for v in verified))
check("tag-interrupted sentence found via the stripped view",
      any("ลองจองจากหน้า" in v and "found in" in v for v in verified))
os.remove(os.path.join(ws, "src", "views.py"))
os.remove(os.path.join(ws, "templates", "summary.html"))

print("== fail-open: infrastructure problems never block ==")
ran, gaps, _ = ta._code_rules_gate(CONTRACT, workspace=os.path.join(ws, "no_such_dir"))
check("no workspace -> ran=False, no gaps", not ran and gaps == [])
ran, gaps, _ = ta._code_rules_gate({"summary": "no literals here"}, workspace=ws)
check("contract with nothing literal -> ran=False", not ran and gaps == [])

print("== review_code wiring: deterministic REJECT happens BEFORE the LLM ==")
orig_contract = ta.get_design_contract
orig_judge = ta._judge
orig_skill = ta._skill
orig_ws = ta._hephaestus_workspace
JUDGE_CALLS = []
try:
    ta.get_design_contract = lambda k: CONTRACT
    ta._skill = lambda f: "criteria"
    ta._hephaestus_workspace = lambda: ws

    def judge_spy(criteria, ctx):
        JUDGE_CALLS.append(ctx)
        return {"verdict": "APPROVE", "gaps": [], "summary": "llm ok"}

    ta._judge = judge_spy

    res = ta.review_code("PLRS-97", "diff --git a/x b/x")  # bookings.html ยังหายอยู่
    check("missing literal -> REJECT without spending the LLM",
          res.get("verdict") == "REJECT" and JUDGE_CALLS == [])
    check("REJECT summary says rules-as-code", "rules-as-code" in res.get("summary", ""))

    with open(os.path.join(ws, "templates", "bookings.html"), "w", encoding="utf-8") as f:
        f.write("<h1>การจองของฉัน</h1>\n")
    res = ta.review_code("PLRS-97", "diff --git a/x b/x")
    check("literals present -> falls through to the LLM", res.get("verdict") == "APPROVE" and len(JUDGE_CALLS) == 1)
    check("LLM context carries the machine-verified evidence",
          JUDGE_CALLS and "MACHINE-VERIFIED" in JUDGE_CALLS[0])
finally:
    ta.get_design_contract = orig_contract
    ta._judge = orig_judge
    ta._skill = orig_skill
    ta._hephaestus_workspace = orig_ws

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
