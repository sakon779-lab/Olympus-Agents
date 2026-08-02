"""Generate the sandbox's scenario file FROM Athena's test designs.

    python -m tools.generate_sandbox_scenarios          # writes into the app repo
    python -m tools.generate_sandbox_scenarios --check  # regenerate + diff, write nothing

The sandbox page (PLRS-76, GET /web/sandbox) renders static/sandbox_scenarios.json: a
guided tour where every step is a real request the visitor can fire. This tool is why
that tour cannot rot: each step's method, path, payload, and expected outcome are pulled
out of a named row of a test-design CSV — the same row Artemis automates — so when a
card changes the behaviour, regenerating the file changes the tour. Only the NARRATIVES
(the teaching text) are hand-written, in the spec below; everything checkable is not.

A step is (ticket, case_id, narrative, substitutions). The CSV rows use placeholder ids
(<dynamic_id>, <dynamic_driver_id>) because tests seed their own worlds; the sandbox
instead runs against the demo seed, so the spec pins each placeholder to a demo id.
This assumes PLRS-75's reset restores ids 1,2,... (TRUNCATE ... RESTART IDENTITY).

If a referenced row cannot be parsed, generation FAILS — a tour silently missing steps
teaches wrong things.
"""
import argparse
import ast
import csv
import json
import re
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

QA_DESIGNS = r"D:\WorkSpace\qa-automation-repo_Artemis\test_designs"
APP_TARGET = r"D:\WorkSpace\Parking-Lot-Reservation-System_Hephaestus\static\sandbox_scenarios.json"

_CALL = re.compile(r"Call\s+(GET|POST|PUT|PATCH|DELETE)\s+(\S+?)(?:\s+with JSON\s+(\{.*\}))?\s*(?:\||$)", re.S)
_STATUS = re.compile(r"HTTP\s+(\d{3})")
_CONTAINS = re.compile(r"JSON contains\s+(\{.*?\})(?:\s*\||$)", re.S)

# ---------------------------------------------------------------------------------------------
# The spec: which CSV rows become tour steps, in what order, told how. (Editorial layer —
# the ONLY hand-maintained part.)
SCENARIOS = [
    {
        "id": "booking-basics",
        "title": "จองที่จอดผ่าน API — ราคาคิดยังไง และฟอร์มผิดตรงไหนระบบว่ายังไง",
        "intro": "ลานเดโม Demo Lot 1 มี 2 ช่องจอด ราคา ฿40/ชม. (เศษชั่วโมงปัดขึ้น) — "
                 "กดลองได้เลย ถ้าช่องเต็มให้กด 'เริ่มใหม่ทั้งหมด' ด้านบน",
        "steps": [
            ("PLRS-5", "TC-001", "จอง 2 ชั่วโมง (10:00→12:00) — ระบบล็อกช่องให้ 300 วินาที "
                                 "ระหว่างรอจ่ายเงิน ราคา 2 ชม. × ฿40 = ฿80",
             {"<dynamic_driver_id>": 1, "<dynamic_lot_id>": 1}),
            ("PLRS-5", "TC-002", "จองแค่ 30 นาที — เศษชั่วโมงปัดขึ้นเสมอ จึงคิดเต็มชั่วโมง ฿40",
             {"<dynamic_driver_id>": 2, "<dynamic_lot_id>": 1}),
            ("PLRS-5", "TC-004", "ใส่เวลากลับหัว (ออกก่อนเข้า) — ระบบปฏิเสธพร้อมบอกตรงๆ ว่าผิดตรงไหน",
             {"<dynamic_driver_id>": 1, "<dynamic_lot_id>": 1}),
            ("PLRS-5", "TC-006", "ลืมใส่รหัสผู้ขับ — ทุก field ที่ขาดมีข้อความของตัวเอง ไม่ใช่ error รวมๆ",
             {"<dynamic_lot_id>": 1}),
        ],
    },
    {
        "id": "overnight-booking",
        "title": "จองข้ามคืน — เวลาออก 'ก่อน' เวลาเข้าได้ ถ้าบอกระบบว่าข้ามคืน",
        "intro": "flag overnight บอกระบบว่าเวลาออกคือของวันถัดไป — 23:00→01:00 จึงเป็น 2 ชั่วโมง "
                 "ไม่ใช่เวลาย้อนหลัง (ใช้ลาน Demo Lot 2)",
        "steps": [
            ("PLRS-55", "TC-001", "ข้ามเที่ยงคืน 23:00→01:00 = 2 ชม. = ฿80",
             {"<dynamic_id> + 1": 1, "<dynamic_id> + 2": 2}),
            ("PLRS-55", "TC-003", "เวลาเข้า-ออกเท่ากันพอดี + overnight = จองเต็ม 24 ชั่วโมง (฿960)",
             {"<dynamic_id> + 1": 2, "<dynamic_id> + 2": 2}),
            ("PLRS-55", "TC-004", "ติ๊ก overnight แต่ใส่เวลาแบบวันเดียวกัน (09:00→17:00) — "
                                  "ขัดกันเอง ระบบไม่เดาให้ แต่บอกว่าต้องแก้ยังไง",
             {"<dynamic_id> + 1": 1, "<dynamic_id> + 2": 2}),
        ],
    },
    {
        "id": "push-subscription-errors",
        "title": "Web Push subscription — ระบบกันข้อมูลพังยังไง",
        "intro": "endpoint นี้เก็บที่อยู่สำหรับส่งแจ้งเตือนของเบราว์เซอร์ — เคสในนี้ตั้งใจส่งของผิด "
                 "เพื่อดูว่า error contract ตอบอะไร (แต่ละเงื่อนไขมีข้อความเฉพาะของมัน)",
        "steps": [
            ("PLRS-50", "TC-003", "ไม่บอกว่า subscription เป็นของ session ไหน — 400 ทันที ไม่แตะฐานข้อมูล",
             {"<dynamic_id>": 999999}),
            ("PLRS-50", "TC-006", "มี endpoint แต่ไม่มีกุญแจเข้ารหัส (keys) — เก็บไปก็ส่งแจ้งเตือนไม่ได้ จึงถูกปฏิเสธ",
             {"<dynamic_id>": 999999}),
            ("PLRS-50", "TC-009", "อ้าง session ที่ไม่มีอยู่จริง — 404 พร้อมข้อความตรงตัว",
             {"<non_existent_integer_id>": 999999, "<dynamic_id>": 999999}),
        ],
    },
]
# ---------------------------------------------------------------------------------------------


def _substitute(text: str, subs: dict) -> str:
    # longest token first, so "<dynamic_id> + 1" wins over plain "<dynamic_id>"
    for token in sorted(subs, key=len, reverse=True):
        text = text.replace(token, str(subs[token]))
    return text


def _parse_row(ticket: str, case_id: str, narrative: str, subs: dict) -> dict:
    with open(f"{QA_DESIGNS}\\{ticket}.csv", encoding="utf-8-sig") as f:
        row = next((r for r in csv.DictReader(f) if r["CaseID"].strip() == case_id), None)
    if row is None:
        raise SystemExit(f"❌ {ticket} {case_id}: no such row — the tour references a case that is gone")

    steps_text = _substitute(row["Steps"], subs)
    call = _CALL.search(steps_text)
    if not call:
        raise SystemExit(f"❌ {ticket} {case_id}: Steps cell has no parseable 'Call METHOD /path' — {steps_text[:80]!r}")
    method, path, payload_text = call.group(1), call.group(2), call.group(3)

    payload = None
    if payload_text:
        try:
            payload = ast.literal_eval(payload_text.replace("true", "True").replace("false", "False")
                                       .replace("null", "None"))
        except (ValueError, SyntaxError) as e:
            raise SystemExit(f"❌ {ticket} {case_id}: payload does not parse after substitution: {e}\n"
                             f"   {payload_text[:120]}")

    expected = _substitute(row["ExpectedResult"], subs)
    status = _STATUS.search(expected)
    if not status:
        raise SystemExit(f"❌ {ticket} {case_id}: ExpectedResult declares no HTTP status")
    contains = []
    m = _CONTAINS.search(expected)
    if m:
        try:
            declared = ast.literal_eval(m.group(1).replace("true", "True").replace("false", "False"))
            contains = [str(v) for v in declared.values() if isinstance(v, (str, int))]
        except (ValueError, SyntaxError):
            pass  # the status assertion still stands; contains is best-effort by design

    return {
        "source": f"{ticket} {case_id}",       # the row this step IS — the anti-rot link
        "narrative": narrative,
        "method": method,
        "path": path,
        "payload": payload,
        "expect_status": int(status.group(1)),
        "expect_contains": contains,
    }


def build() -> list:
    return [{
        "id": s["id"],
        "title": s["title"],
        "intro": s["intro"],
        "steps": [_parse_row(*step) for step in s["steps"]],
    } for s in SCENARIOS]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="regenerate and diff; write nothing")
    args = ap.parse_args()

    doc = build()
    rendered = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    if args.check:
        try:
            with open(APP_TARGET, encoding="utf-8") as f:
                current = f.read()
        except FileNotFoundError:
            current = ""
        if current == rendered:
            print("✅ up to date")
            return 0
        print("❌ static/sandbox_scenarios.json is stale — regenerate and commit")
        return 1

    with open(APP_TARGET, "w", encoding="utf-8") as f:
        f.write(rendered)
    total = sum(len(s["steps"]) for s in doc)
    print(f"✅ wrote {len(doc)} scenarios / {total} steps to {APP_TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
