"""No-LLM checks for Artemis's repo-wide retired-declaration gate.

Replays the two runs that this gate exists to prevent, against a throwaway workspace:

  Jenkins #57  PLRS-81 renamed start_time/end_time/overnight -> 61 failures in five older suites
  Jenkins #66  PLRS-103 renamed 'สมัคร Owner' and deleted the Google Maps link -> 446/448,
               PLRS-49 and PLRS-98 still asserting the old copy from a different repo

    python evals/test_retired_declarations.py
"""
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("CURRENT_AGENT_NAME", "Artemis")

from agents.artemis.agent import _check_retired_fields  # noqa: E402

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


def build_workspace(contract: dict, suites: dict, csvs: dict) -> tuple:
    """A workspace laid out like the QA repo; the contract arrives the way it does for real —
    through the KB door (`_load_contract`), since it lives in the DEV repo Artemis has no clone of."""
    root = tempfile.mkdtemp(prefix="retired_eval_")
    workspace = os.path.join(root, "qa-automation-repo")
    for sub in ("tests/parking_service", "test_designs"):
        os.makedirs(os.path.join(workspace, sub), exist_ok=True)
    # ป้อนคำตอบของ KB ผ่านทางเข้าเดียวกับที่โค้ดจริงใช้ — ไม่เขียนไฟล์ไว้ที่ไหน (ไฟล์อยู่ใน dev repo)
    import agents.artemis.agent as _art
    _art._load_contract = lambda ticket, _c=json.loads(json.dumps(contract)): (
        _c if ticket == "PLRS-103" else None)
    for name, body in suites.items():
        with open(os.path.join(workspace, "tests/parking_service", name), "w",
                  encoding="utf-8") as f:
            f.write(body)
    for name, body in csvs.items():
        with open(os.path.join(workspace, "test_designs", name), "w", encoding="utf-8") as f:
            f.write(body)
    return root, workspace, os.path.join(workspace, "tests/parking_service/PLRS-103.robot")


OWN_SUITE = "*** Test Cases ***\nTC-001 pin a coordinate\n    Log    สมัคร Owner\n"
OLD_HEADING_SUITE = ("*** Test Cases ***\nTC-001 owner page renders\n"
                     "    Page Should Contain    สมัคร Owner\n")
OLD_LINK_SUITE = ("*** Test Cases ***\nTC-020 coordinate section\n"
                  "    Page Should Contain    คัดพิกัดจาก Google Maps\n")
MIGRATED_SUITE = ("*** Test Cases ***\nTC-001 owner page renders\n"
                  "    Page Should Contain    สมัครเจ้าของลาน\n")
OLD_FIELD_SUITE = ("*** Test Cases ***\nTC-003 book overnight\n"
                   "    ${b}=    Create Dictionary    start_time=22:00    overnight=${TRUE}\n")

CSV_OLD = "CaseID,Steps,ExpectedResult\nTC-001,open /web/owner,page shows สมัคร Owner\n"
CSV_MIGRATED = "CaseID,Steps,ExpectedResult\nTC-001,open /web/owner,page shows สมัครเจ้าของลาน\n"


print("=== retired_ui_text (the PLRS-103 breakage) ===")

root, ws, robot = build_workspace(
    {"retired_ui_text": ["สมัคร Owner", "คัดพิกัดจาก Google Maps"]},
    {"PLRS-103.robot": OWN_SUITE, "PLRS-49.robot": OLD_HEADING_SUITE,
     "PLRS-98.robot": OLD_LINK_SUITE},
    {"PLRS-49.csv": CSV_OLD})
problems = _check_retired_fields(robot, ws)
joined = " | ".join(problems)
check("the suite still asserting the renamed heading is named",
      any("PLRS-49.robot" in p and "สมัคร Owner" in p for p in problems))
check("the suite still asserting the deleted link is named",
      any("PLRS-98.robot" in p and "Google Maps" in p for p in problems))
check("the CSV is caught too, not just the .robot",
      any("PLRS-49.csv" in p for p in problems))
check("the card's OWN suite is never reported against itself",
      "PLRS-103" not in joined)
shutil.rmtree(root, ignore_errors=True)

root, ws, robot = build_workspace(
    {"retired_ui_text": ["สมัคร Owner"]},
    {"PLRS-103.robot": OWN_SUITE, "PLRS-49.robot": MIGRATED_SUITE},
    {"PLRS-49.csv": CSV_MIGRATED})
check("a fully migrated repo delivers (no false positive)",
      _check_retired_fields(robot, ws) == [])
shutil.rmtree(root, ignore_errors=True)

root, ws, robot = build_workspace(
    {"retired_ui_text": ["สมัคร Owner"]},
    {"PLRS-103.robot": OWN_SUITE, "PLRS-49.robot": MIGRATED_SUITE},
    {"PLRS-49.csv": CSV_OLD})
check("migrating only the .robot and not the CSV is still blocked",
      any("PLRS-49.csv" in p for p in _check_retired_fields(robot, ws)))
shutil.rmtree(root, ignore_errors=True)


print("\n=== retired_request_fields (the PLRS-81 breakage, unchanged) ===")

root, ws, robot = build_workspace(
    {"retired_request_fields": ["start_time", "overnight"]},
    {"PLRS-103.robot": OWN_SUITE, "PLRS-5.robot": OLD_FIELD_SUITE},
    {})
problems = _check_retired_fields(robot, ws)
check("a suite still sending a retired field is named",
      any("PLRS-5.robot" in p and "start_time" in p for p in problems))
check("both retired fields are listed",
      any("overnight" in p for p in problems))
shutil.rmtree(root, ignore_errors=True)

# A CSV describing behaviour may legitimately use the WORD; only requests matter for fields.
root, ws, robot = build_workspace(
    {"retired_request_fields": ["overnight"]},
    {"PLRS-103.robot": OWN_SUITE},
    {"PLRS-5.csv": "CaseID,Steps\nTC-001,book an overnight stay\n"})
check("a field name merely mentioned in CSV prose is NOT a field violation",
      _check_retired_fields(robot, ws) == [])
shutil.rmtree(root, ignore_errors=True)


print("\n=== declaring nothing keeps the old behaviour ===")

root, ws, robot = build_workspace(
    {}, {"PLRS-103.robot": OWN_SUITE, "PLRS-49.robot": OLD_HEADING_SUITE}, {"PLRS-49.csv": CSV_OLD})
check("an empty contract blocks nothing", _check_retired_fields(robot, ws) == [])
shutil.rmtree(root, ignore_errors=True)

root, ws, robot = build_workspace(
    {"retired_ui_text": ["สมัคร Owner"]}, {"PLRS-103.robot": OWN_SUITE}, {})
import agents.artemis.agent as _art  # noqa: E402
_art._load_contract = lambda ticket: None     # KB ไม่มี row ของใบนี้
check("a missing contract is skipped, not crashed on", _check_retired_fields(robot, ws) == [])
shutil.rmtree(root, ignore_errors=True)


print()
if FAILURES:
    print(f"❌ {len(FAILURES)} CHECK(S) FAILED")
    for f in FAILURES:
        print("   -", f)
    sys.exit(1)
print("ALL RETIRED-DECLARATION CHECKS PASSED")
