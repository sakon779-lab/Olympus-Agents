"""Prompt-assembly checks for ALL agents (skill files standard — Athena V3 pattern).

รันแบบ script: python evals/test_prompt_assembly.py
ตรวจว่า skill files โหลดครบ, ประกอบเข้า SYSTEM_PROMPT ถูกตำแหน่ง, ไม่มี artifact หลุด
(ไม่ใช้ LLM — เร็วพอรันทุกครั้งหลังแก้ skill file หรือ prompt logic)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import core.network_fix  # noqa: F401,E402
import os; os.environ.setdefault("ARTEMIS_TOOL_MODE", "text")   # these checks read the TEXT protocol prompt; .env may say native (6 Nov 2026)
from core.config import settings  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    status = "PASS" if cond else "FAIL"
    print(f"  {status} {name}" + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


AGENTS = {
    # agent: (module, expected skill files, section headers ที่ต้องอยู่ใน prompt)
    "Apollo": ("agents.apollo.agent",
               ["10-routing-rules.md"],
               ["DECISION TREE", "TOOLS AVAILABLE", "RESPONSE FORMAT"]),
    "Artemis": ("agents.artemis.agent",
                ["10-holistic-4-phases.md", "20-anti-patterns.md", "30-coding-standards.md",
                 "40-debugging-rules.md", "50-example.md", "stack-start-protocol.md",
                 "stack-boundary-role.md", "stack-boundary-resources.md", "stack-critical-rules.md",
                 "stack-file-locations.md", "stack-workflow.md", "stack-tool-signatures.md",
                 "stack-content-delivery.md"],
                ["IMMEDIATE ACTION PROTOCOL", "HOLISTIC TEST IMPLEMENTATION", "ANTI-PATTERNS",
                 "PROJECT CODING STANDARDS", "WORKFLOW", "RESPONSE FORMAT"]),
    "Hephaestus": ("agents.hephaestus.agent",
                   ["10-coding-rules.md", "20-core-philosophy.md", "30-architecture-testing.md",
                    "40-troubleshooting.md", "50-technical-constraints.md", "60-docker-rules.md",
                    "70-database-testing-fix.md", "stack-workflow.md", "stack-editing.md",
                    "stack-syntax-errors.md"],
                   ["SAFE CONTENT WRITING PROTOCOL", "SPECIALIZED CODING RULES", "CORE PHILOSOPHY",
                    "ARCHITECTURE & TESTING STANDARDS", "WORKFLOW", "DOCKER — NOT YOURS TO RUN",
                    "FINAL INSTRUCTIONS"]),
}

# Since 1 Nov 2026 a file may live in skills/ (neutral) or skills/stacks/<default>/ (the default
# stack) — the names above are the DEFAULT stack's full set, wherever each file now lives.
for agent_name, (mod_path, skill_files, headers) in AGENTS.items():
    print(f"== {agent_name} ==")
    settings.CURRENT_AGENT_NAME = agent_name
    mod = __import__(mod_path, fromlist=["SYSTEM_PROMPT", "_SKILLS"])
    prompt = mod.SYSTEM_PROMPT
    skills = mod._SKILLS

    check("skill files loaded", set(skills.keys()) == set(skill_files),
          f"expected {sorted(skill_files)}, got {sorted(skills.keys())}")

    for fname in skill_files:
        content = skills.get(fname, "")
        check(f"{fname} non-empty", bool(content.strip()))
        first_line = content.strip().splitlines()[0] if content.strip() else ""
        check(f"{fname} inserted into prompt", first_line in prompt, f"missing: {first_line[:60]}")

    for header in headers:
        check(f"prompt has: {header}", header in prompt)

    check("no unresolved placeholder", "_SKILLS[" not in prompt)
    check("no doubled braces leaked", "{{" not in prompt and "}}" not in prompt)


# ---------------------------------------------------------------------------------------------
# Log plumbing. Every agent builds its log path at the top of its run function, which no eval
# reaches without an LLM — so the log-naming refactor left Themis's review header referring to a
# `ts` that no longer existed, and it stayed broken until a live review crashed on it. These calls
# cost nothing and cover the one path that otherwise only executes on a real run.
print("\n=== LOG PLUMBING ===")
from core.utils import agent_log_path  # noqa: E402

for _agent in ("prometheus", "themis", "athena", "hephaestus", "artemis", "hermes", "apollo"):
    _name = os.path.basename(agent_log_path(_agent, issue_key="PLRS-1", job_id="deadbeef"))
    check(f"{_agent} log path", _name.startswith(f"{_agent}_PLRS-1_"), _name)

_name = os.path.basename(agent_log_path("athena", task="Design test cases for PLRS-49"))
check("ticket read out of the task text", "PLRS-49" in _name, _name)

# _review_log OPENS a real file — left unredirected it dropped a phantom
# "themis_PLRS-1_<ts>_design.log" into logs/themis/ on every eval run, and the monitor
# showed each one as a Themis review of PLRS-1 that never happened. Point _ROOT at a
# temp dir for the duration so the check still exercises the real path-building code.
try:
    import tempfile

    import core.utils as _cu
    from agents.themis.agent import _review_log
    _real_root, _cu._ROOT = _cu._ROOT, tempfile.mkdtemp()
    try:
        with _review_log("design", "PLRS-1") as _p:
            check("themis review-log context opens", bool(_p))
    finally:
        _cu._ROOT = _real_root
except Exception as _e:
    check("themis review-log context opens", False, f"{type(_e).__name__}: {_e}")

# ---------------------------------------------------------------------------------------------
# Artemis CSV fidelity. The gate exists because a green suite is not evidence of a working
# product — PLRS-50 shipped ten green tests with four expectations moved to wherever the app
# landed. Both halves are checked here: it must catch a moved expectation, and it must stay
# silent on a suite that merely asserts MORE than the CSV names (a 201 to set up a 409) or that
# delegates its status check to a keyword. A gate that cries wolf gets worked around.
print("\n=== ARTEMIS CSV FIDELITY GATE ===")
import tempfile  # noqa: E402

from agents.artemis.agent import _check_csv_fidelity  # noqa: E402

_CSV = ('CaseID,TestType,Description,PreRequisites,Steps,ExpectedResult,Post-Assertions,Teardown\n'
        'TC-001,Positive,ok,None,call it,"HTTP 201 Created. JSON contains {\'id\': 1, \'subscribed\': true}",None,None\n'
        'TC-002,Negative,blank,None,call it,"HTTP 400 Bad Request. JSON contains {\'detail\': \'Endpoint is required\'}",None,None\n'
        'TC-003,Negative,dup,None,call it twice,"HTTP 409 Conflict. JSON contains {\'detail\': \'Already registered\'}",None,None\n')

_GOOD = """*** Test Cases ***
TC-001_ok
    ${r}=    POST On Session    api    /x    expected_status=any
    Status Should Be    201    ${r}
    Should Be Equal    ${r.json()}[subscribed]    ${True}
    Should Be Equal As Integers    ${r.json()}[id]    1

TC-002_blank
    ${r}=    POST On Session    api    /x    expected_status=any
    Status Should Be    400    ${r}
    Should Be Equal As Strings    ${r.json()}[detail]    Endpoint is required

TC-003_dup
    ${a}=    POST On Session    api    /x    expected_status=any
    ${b}=    POST On Session    api    /x    expected_status=any
    Status Should Be    201    ${a}
    Assert Conflict    ${b}

*** Keywords ***
Assert Conflict
    [Arguments]    ${r}
    Status Should Be    409    ${r}
    Should Be Equal As Strings    ${r.json()}[detail]    Already registered
"""

# TC-002 asserts 422 where the CSV says 400 — the app's answer, not the specification's.
_MOVED = _GOOD.replace("    Status Should Be    400    ${r}\n"
                       "    Should Be Equal As Strings    ${r.json()}[detail]    Endpoint is required",
                       "    Status Should Be    422    ${r}")

_dir = tempfile.mkdtemp()
os.makedirs(os.path.join(_dir, "test_designs"), exist_ok=True)
with open(os.path.join(_dir, "test_designs", "PLRS-0.csv"), "w", encoding="utf-8") as _f:
    _f.write(_CSV)


def _fidelity(text):
    path = os.path.join(_dir, "PLRS-0.robot")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return _check_csv_fidelity(path, _dir)


_clean = _fidelity(_GOOD)
check("faithful suite passes", not _clean, str(_clean))
_moved = _fidelity(_MOVED)
check("moved expectation is caught", any("TC-002" in p and "422" in p for p in _moved), str(_moved))
_dropped = _fidelity(_GOOD.replace("    Should Be Equal    ${r.json()}[subscribed]    ${True}\n", ""))
check("dropped response field is caught",
      any("subscribed" in p for p in _dropped), str(_dropped))
_missing = _fidelity(_GOOD.replace("TC-003_dup", "TC-999_dup"))
check("unautomated CaseID is caught", any("TC-003" in p for p in _missing), str(_missing))

# ---------------------------------------------------------------------------------------------
# Hermes smoke: a declared success field that the handler never returns. Names only — values
# are Artemis's. PLRS-50 deployed a 201 whose body lacked the contract's `subscribed`, and a
# status-only smoke waved it through.
print("\n=== HERMES SUCCESS-FIELD SMOKE ===")
from agents.hermes.agent import _missing_success_fields  # noqa: E402


class _Resp:
    def __init__(self, payload):
        self._p = payload

    def json(self):
        if self._p is None:
            raise ValueError("not json")
        return self._p


_happy = {"input": {"session_id": 1},
          "expected": {"session_id": 1, "endpoint": "https://x", "subscribed": True}}
check("absent declared field is caught",
      _missing_success_fields(_happy, None, _Resp({"id": 3, "session_id": 1, "endpoint": "https://x"}))
      == ["subscribed"])
check("faithful body is silent",
      not _missing_success_fields(
          _happy, None, _Resp({"session_id": 9, "endpoint": "https://y", "subscribed": True})),
      "different VALUES must not be reported — only missing names")
check("page card is skipped",
      not _missing_success_fields({"expected": {"html_contains": ["x"]}}, ["x"], _Resp(None)))
check("non-JSON response is skipped",
      not _missing_success_fields(_happy, None, _Resp(None)))
# ONODE-29 (7 Nov 2026): the oracle's example named `status_field` (status = the HTTP code) and the
# smoke failed a correct deploy for a name no handler returns. When the contract's success body is a
# dict, only the names IT declares are demanded; a prose spec keeps the example's names.
from agents.hermes.agent import _declared_success_names  # noqa: E402
_c29 = {"endpoints": [{"method": "POST", "path": "/passes", "success": {"status": 201, "body": "prose: {id, vehicle, status}"}}],
        "success": {"status": 201, "body": {"id": "serial", "vehicle": "echo", "status": "always ACTIVE"}}}
_h29 = {"input": {"vehicle": "car"}, "expected": {"status": 200, "vehicle": "car", "status_field": "ACTIVE"}}
check("declared names come from the dict success spec, not the prose one",
      _declared_success_names(_c29, "POST", "/passes") == {"id", "vehicle", "status"})
check("an oracle-only name (status_field) is not demanded when the spec is a dict",
      _missing_success_fields(_h29, None, _Resp({"id": 1, "vehicle": "car", "status": "ACTIVE"}),
                              _declared_success_names(_c29, "POST", "/passes")) == [])
check("...but a declared field the handler drops still is",
      _missing_success_fields(_h29, None, _Resp({"id": 1, "status": "ACTIVE"}),
                              _declared_success_names(_c29, "POST", "/passes")) == ["vehicle"])
check("a prose-only spec keeps the old behaviour (every example name demanded)",
      _declared_success_names({"success": {"body": "prose"}}) is None
      and _missing_success_fields(_h29, None, _Resp({"id": 1, "vehicle": "car", "status": "ACTIVE"}), None) == ["status_field"])

# ---------------------------------------------------------------------------------------------
# Athena: env-gated errors. PLRS-83's coverage gate DEMANDED a row for an error that only
# renders under SANDBOX_MODE=true, which the QA robot can never set — the gate itself trapped
# Athena into a row guaranteed to fail. Env-gated entries are exempt from coverage, and a row
# that still positively asserts one is rejected.
# ---------------------------------------------------------------------------------------------
# Tool-call wrappers. The model answers in whatever shape it was trained to emit; the tool and
# argument names are always OURS, so translating is faithful, not lenient. Each shape that went
# unrecognised cost a whole round (DSML: PLRS-55 · <tool_name>: PLRS-23 · <action>: PLRS-81).
print("\n=== TOOL-CALL WRAPPER PARSING ===")
from core.parser import extract_all_jsons  # noqa: E402

_wrappers = {
    "<action> wrapper": "<tool_operation>\n<action>get_jira_issue</action>\n"
                        "<args>\n<issue_key>PLRS-81</issue_key>\n</args>\n</tool_operation>",
    "<tool_name> wrapper": '<tool_name>save_test_design</tool_name>'
                           '<args>{"filename": "PLRS-81.csv"}</args>',
    "plain json": '{"action": "get_jira_issue", "args": {"issue_key": "PLRS-81"}}',
}
for _label, _text in _wrappers.items():
    _got = extract_all_jsons(_text)
    check(f"{_label} parses to an action", bool(_got) and bool(_got[0].get("action")))
check("<action> wrapper keeps its args",
      extract_all_jsons(_wrappers["<action> wrapper"])[0]["args"] == {"issue_key": "PLRS-81"})
check("prose without a tool call yields nothing",
      not extract_all_jsons("I will now read the ticket and think about the design."))

# A translated call whose ARGS are themselves an {"action", "args"} envelope. The model answers
# in DSML but fills the PARAMETERS with our own field names, so the translator nested twice and
# the tool rejected it: `[ERROR] Invalid arguments: ['action', 'args']. Allowed: ['issue_key']`
# Measured on logs/history 31 Oct 2026: 3 of 18 recorded DSML responses, and the only ones that
# cost a turn — the other 15 translated correctly and the loop advanced. Bytes below are the
# recorded shape, not an invented one.
_D = chr(65340) + chr(65372)          # the DSML delimiter as the model actually emits it
_NESTED = ("<" + _D + "DSML" + _D + "invoke name=\"get_jira_issue\">\n"
           "<" + _D + "DSML" + _D + "parameter name=\"action\" string=\"true\">"
           "get_jira_issue</" + _D + "DSML" + _D + "parameter>\n"
           "<" + _D + "DSML" + _D + "parameter name=\"args\" string=\"true\">"
           '{"issue_key": "SCRUM-37"}</' + _D + "DSML" + _D + "parameter>\n"
           "</" + _D + "DSML" + _D + "invoke>")
_got = extract_all_jsons(_NESTED)
check("double-nested DSML envelope still parses to an action",
      bool(_got) and _got[0].get("action") == "get_jira_issue")
check("...and its args are the REAL tool params, not {'action','args'}",
      bool(_got) and _got[0].get("args") == {"issue_key": "SCRUM-37"})

# the value in the `string` attribute, the tag closed by a bare </DSML> — ONODE-10's Artemis
# called read_file() with no file_path until its 50 steps were gone (3 Nov 2026)
_ATTR = ("<" + _D + "DSML" + _D + " invoke name=\"read_file\">\n"
         "<" + _D + "DSML" + _D + " parameter name=\"file_path\" string=\"tests/node_demo/ONODE-10.spec.ts\""
         "</" + _D + "DSML" + _D + ">\n"
         "</" + _D + "DSML" + _D + " invoke>")
_got = extract_all_jsons(_ATTR)
check("a DSML value carried in the string attribute is recovered",
      bool(_got) and _got[0].get("args") == {"file_path": "tests/node_demo/ONODE-10.spec.ts"}, _got)

# must not over-unwrap: a tool genuinely taking an `args` parameter keeps it
_LEGIT = ('<tool_name>run_command</tool_name>'
          '<args>{"cmd": "pytest", "args": {"q": true}}</args>')
_got = extract_all_jsons(_LEGIT)
check("a real `args` parameter alongside others is left alone",
      bool(_got) and _got[0].get("args") == {"cmd": "pytest", "args": {"q": True}})

print("\n=== ATHENA ENV-GATED ERROR GATE ===")
from agents.athena.agent import _validate_env_gated, _validate_error_coverage  # noqa: E402

_gated = {"condition": "SANDBOX_MODE=true and the drivers table is empty", "status": 200,
          "body": {"detail": "ยังไม่มีข้อมูลตัวละคร — กดปุ่มรีเซ็ตข้อมูลที่หน้า sandbox ก่อน"}}
_plain = {"condition": "plate missing", "status": 400, "body": {"detail": "Plate is required"}}
check("positive assert of env-gated string is caught",
      len(_validate_env_gated(
          [{"CaseID": "TC-004", "ExpectedResult":
            "HTTP 200 OK. HTML contains ['ยังไม่มีข้อมูลตัวละคร — กดปุ่มรีเซ็ตข้อมูลที่หน้า sandbox ก่อน']"}],
          [_gated])) == 1)
check("absence assert of env-gated string is allowed",
      _validate_env_gated(
          [{"CaseID": "TC-001", "ExpectedResult":
            "HTTP 200 OK. HTML contains ['<input'] and does NOT contain "
            "['ยังไม่มีข้อมูลตัวละคร — กดปุ่มรีเซ็ตข้อมูลที่หน้า sandbox ก่อน']"}],
          [_gated]) == [])
check("env-gated entry exempt from coverage",
      _validate_error_coverage([], [_gated]) == [])
check("plain error still requires coverage",
      len(_validate_error_coverage([], [_plain])) == 1)

# ---------------------------------------------------------------------------------------------
# Prometheus: prose that prescribes a status the contract never declares. The PLRS-50 split
# narrowed endpoints/files/out_of_scope and left business_rules promising an idempotent 200
# beside an error_contract declaring 409 — Athena then wrote both, and Artemis "resolved" it.
print("\n=== PROMETHEUS PROSE-STATUS GATE ===")
from agents.prometheus.agent import _check_prose_statuses  # noqa: E402

_base = {
    "success": {"status": 201},
    "error_contract": [{"condition": "dup", "status": 409, "body": {"detail": "x"}},
                       {"condition": "bad", "status": 400, "body": {"detail": "y"}}],
}
_leaked = dict(_base, business_rules=[
    "The subscribe endpoint is idempotent: if the same endpoint is already stored for the "
    "same session, return the existing subscription (200, subscribed=true)."])
check("prose status the contract never declares is caught",
      any("200" in p for p in _check_prose_statuses(_leaked)),
      str(_check_prose_statuses(_leaked)))
check("a rule narrating ANOTHER card's row quotes that row's status, not this card's (ONODE-40)",
      not _check_prose_statuses(dict(_base, ticket="ONODE-40", business_rules=[
          "ONODE-29 TC-021 (breaker OPEN → 503) is retired: the QA stack lifts the breaker"])))
check("edge_cases are read too",
      bool(_check_prose_statuses(dict(_base, edge_cases=[
          "Subscribe twice with the same endpoint → idempotent 200, no duplicate row"]))))
check("declared statuses are silent",
      not _check_prose_statuses(dict(_base, business_rules=[
          "A duplicate endpoint returns 409 and a malformed body returns 400."])))
check("a counterfactual warning is not a prescription",
      not _check_prose_statuses(dict(_base, business_rules=[
          "It cannot post to /web/owner/lots/{id}/spots — the server answers 422 and the "
          "button is simply dead."])))
check("units and ids are not statuses",
      not _check_prose_statuses(dict(_base, business_rules=[
          "The lock lives 300 seconds, the geofence radius is 180 metres, wall code 1234."])))

# ---------------------------------------------------------------------------------------------
# Prometheus read guard. PLRS-71 spent 13 of 15 steps on get_design_contract (four keys
# fetched twice) and hit max_steps with nothing saved. The guard answers duplicates from
# history and refuses all reads past 2/3 budget while nothing is saved.
print("\n=== PROMETHEUS READ GUARD ===")
from agents.prometheus.agent import _read_guard  # noqa: E402

_seen = {}
check("first read allowed",
      _read_guard("get_design_contract", {"issue_key": "PLRS-19"}, 2, 15, False, _seen) is None)
check("identical read refused",
      "REFUSED" in (_read_guard("get_design_contract", {"issue_key": "PLRS-19"}, 5, 15, False, _seen) or ""))
check("different key still allowed",
      _read_guard("get_design_contract", {"issue_key": "PLRS-50"}, 6, 15, False, _seen) is None)
check("read past 2/3 with nothing saved refused",
      "REFUSED" in (_read_guard("get_jira_issue", {"issue_key": "PLRS-71"}, 11, 15, False, _seen) or ""))
check("read past 2/3 allowed once the contract is saved",
      _read_guard("get_jira_issue", {"issue_key": "PLRS-71"}, 11, 15, True, _seen) is None)
check("write actions are never the guard's business",
      _read_guard("save_design_contract", {"filename": "x"}, 14, 15, False, _seen) is None)

# ---------------------------------------------------------------------------------------------
# Prometheus card-literals gate. Two cards in one day passed every structural gate while
# quietly delivering less than the card asked: PLRS-75 dropped the 403 gate from an endpoint
# that deletes the database, PLRS-76 dropped the tour's buttons, step fields and empty state.
print("\n=== PROMETHEUS CARD-LITERALS GATE ===")
from agents.prometheus.agent import _check_card_literals  # noqa: E402

_card = ('ปุ่ม "ลองดู" ยิง request แล้วแสดงผล · ปุ่ม "เริ่มใหม่ทั้งหมด" เรียก reset · '
         'แต่ละ step มี "narrative" และ "expect_status" · ไฟล์หาย -> "ยังไม่มีสถานการณ์ให้ลอง" · '
         'อ่านจาก "static/x.json" ซึ่ง "Claude ดูแล เป็นคนละส่วน"')
_covered = {"business_rules": ["ปุ่ม ลองดู ยิง fetch, ปุ่ม เริ่มใหม่ทั้งหมด เรียก reset"],
            "edge_cases": ["ไฟล์หาย -> ยังไม่มีสถานการณ์ให้ลอง"],
            "endpoints": [{"request": {"narrative": "str", "expect_status": "int"}}],
            "files_to_touch": ["static/x.json"]}
check("fully covered card is silent", not _check_card_literals(_covered, _card),
      str(_check_card_literals(_covered, _card)))

_dropped = {"business_rules": ["renders a list of cards"], "files_to_touch": ["static/x.json"]}
_problems = _check_card_literals(_dropped, _card)
check("dropped button caption is caught", any("ลองดู" in p for p in _problems))
check("dropped step field is caught", any("expect_status" in p for p in _problems))
check("dropped empty-state string is caught", any("ยังไม่มีสถานการณ์ให้ลอง" in p for p in _problems))
check("quoted PHRASE (has whitespace) is treated as narrative, not a requirement",
      not any("Claude" in p for p in _problems), str(_problems))
check("no card description -> nothing to check",
      not _check_card_literals(_dropped, ""))
# PLRS-85: the card wrote EVERY requirement in backticks (`/web/signup`, `users`,
# `plrs_session`) — the quote-only pattern saw zero literals and a contract with a different
# path set, a forbidden ALTER, and no users table sailed through.
_bt_desc = "สร้าง `GET /web/signup` และตาราง `users` cookie ชื่อ `plrs_session` และ `เข้าสู่ระบบ`"
_bt_missing = _check_card_literals({"endpoints": [{"path": "/web/auth/register"}]}, _bt_desc)
check("backtick literal dropped is caught",
      any("/web/signup" in p and "plrs_session" in p for p in _bt_missing))
check("backtick literal present is silent",
      not _check_card_literals(
          {"endpoints": [{"path": "GET /web/signup"}],
           "business_rules": ["table users; cookie plrs_session; navbar เข้าสู่ระบบ"]}, _bt_desc))

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} FAILURE(S): {FAILURES}")
    sys.exit(1)
print("ALL PROMPT ASSEMBLY CHECKS PASSED")
