"""Generate what the sandbox page shows: a guided tour of the REAL screens, and the API view.

    python -m tools.generate_sandbox_scenarios          # writes both files into the app repo
    python -m tools.generate_sandbox_scenarios --check  # regenerate + diff, write nothing

TWO audiences, one page. The first version generated only an API console — every step fired
a JSON request and showed the status and body. That answers a developer's question ("what
does this endpoint return?"), not the one the sandbox exists for: someone who has never seen
the product opening it and understanding what it DOES. So the page now leads with a walk
through the actual screens, by persona, and keeps the API console below it for whoever wants
to see the wiring.

  sandbox_tour.json       — personas -> screens: what you are doing, what you should see,
                            and a button that opens the real page
  sandbox_scenarios.json  — the API console steps (unchanged shape)

Both are DERIVED from Athena's test designs — the same rows Artemis automates — so a card
that changes behaviour changes this when it is re-run. The persona framing and the Thai
narration are the only hand-written layer.

If a referenced row cannot be parsed, generation FAILS — a tour quietly missing a step
teaches the wrong thing.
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
APP_STATIC = r"D:\WorkSpace\Parking-Lot-Reservation-System_Hephaestus\static"
TOUR_TARGET = APP_STATIC + r"\sandbox_tour.json"
API_TARGET = APP_STATIC + r"\sandbox_scenarios.json"

_CONTAINS = re.compile(r"(?:JSON|HTML) contains\s+(\[.*?\]|\{.*?\})(?:\s*\||$)", re.S)
_CALL = re.compile(r"Call\s+(GET|POST|PUT|PATCH|DELETE)\s+(\S+?)(?:\s+with JSON\s+(\{.*\}))?\s*(?:\||$)", re.S)
_STATUS = re.compile(r"HTTP\s+(\d{3})")


def _facts(ticket: str, case_id: str) -> dict:
    """Pull the concrete values a row asserts — prices, error strings — from the CSV.

    These are what the screen really shows, so the tour quotes the test design instead of
    a number someone typed into a template and forgot about.
    """
    with open(f"{QA_DESIGNS}\\{ticket}.csv", encoding="utf-8-sig") as f:
        row = next((r for r in csv.DictReader(f) if r["CaseID"].strip() == case_id), None)
    if row is None:
        raise SystemExit(f"❌ {ticket} {case_id}: no such row — the tour cites a case that is gone")

    expected = row["ExpectedResult"]
    values = []
    for blob in _CONTAINS.findall(expected):
        try:
            parsed = ast.literal_eval(blob.replace("true", "True").replace("false", "False")
                                      .replace("null", "None"))
        except (ValueError, SyntaxError):
            continue
        items = parsed.values() if isinstance(parsed, dict) else parsed
        values += [str(v) for v in items if isinstance(v, (str, int, float))]
    if not values:
        raise SystemExit(f"❌ {ticket} {case_id}: nothing quotable in ExpectedResult — "
                         f"the tour would be citing an empty promise")
    return {"source": f"{ticket} {case_id}", "shows": values}


# ---------------------------------------------------------------------------------------------
# The tour: three people, in the order a real day happens. Editorial layer — the only part
# written by hand. `cites` names the test-design row that proves what the screen shows.
TOUR = [
    {
        "id": "driver",
        "persona": "คนขับรถ",
        "icon": "🚗",
        "title": "ผมจะไปห้าง หาที่จอดไว้ก่อน",
        "intro": "ไล่ตามลำดับนี้ได้เลย — จองที่จอด → ไปถึงลาน → เช็คอิน → ดูสถานะ. "
                 "เลือกตัวละครจากเมนู 'เล่นเป็นใคร' ได้เลย ไม่ต้องรู้รหัสอะไรทั้งนั้น (PLRS-83)",
        "steps": [
            {"title": "ดูว่าลานไหนมีที่ว่าง — บนแผนที่",
             "do": "หน้ารวมลานจอดมีสองแท็บ: 'แผนที่' ปักหมุดทุกลานที่รู้พิกัด กดหมุดแล้วเห็น "
                   "ราคา จำนวนที่ว่างสดๆ และปุ่มจองของลานนั้น ส่วน 'รายการ' คือการ์ดแบบเดิม "
                   "ลานที่ยังไม่ได้ใส่พิกัดจะไม่มีหมุด แต่ยังอยู่ในรายการ",
             "url": "/web/lots",
             "cites": ("PLRS-82", "TC-002")},
            {"title": "จองที่จอด 2 ชั่วโมง",
             "do": "เลือกว่าจะเล่นเป็นใครจากเมนู แล้วใส่เวลาเข้า 10:00 เวลาออก 12:00 — "
                   "ราคาจะขึ้นให้ดูก่อนกดจอง แล้วระบบจะล็อกช่องไว้ให้ 300 วินาทีระหว่างรอจ่ายเงิน",
             "url": "/web/bookings/new?lot_id=1",
             "cites": ("PLRS-47", "TC-001")},
            {"title": "จองข้ามคืน หรือข้ามหลายวันก็ได้",
             "do": "ไม่มีช่องติ๊ก 'จองข้ามคืน' อีกแล้ว — ช่องเวลาเป็นวันที่+เวลาเต็ม เลือกวันจบ "
                   "เป็นวันถัดไปก็จองข้ามคืนได้ เลือกห่างเป็นสัปดาห์ก็ได้ ราคาคิดจากชั่วโมงจริง "
                   "ทั้งช่วง (ลองตั้ง 43 ชั่วโมงครึ่งที่ ฿40/ชม. แล้วดูราคาที่คำนวณให้)",
             "url": "/web/bookings/new?lot_id=2",
             "cites": ("PLRS-81", "TC-003")},
            {"title": "ไปถึงลานแล้ว เช็คอิน",
             "do": "กรอกหมายเลขจองที่ได้จากขั้นก่อน กับรหัสหน้าลาน 1234 "
                   "(ลองใส่รหัสผิดดูก่อนก็ได้ จะได้เห็นว่าระบบตอบว่าอะไร)",
             "url": "/web/checkin",
             "cites": ("PLRS-48", "TC-002")},
            {"title": "เช็คอินด้วย GPS แทนก็ได้",
             "do": "กด 'รับตำแหน่งปัจจุบัน' แล้วแผนที่จะวาดวงรัศมีของลานกับจุดที่คุณยืนอยู่ "
                   "พร้อมบอกว่าห่างกี่เมตรและอยู่ในเขตหรือยัง — ระยะทางคำนวณที่เซิร์ฟเวอร์ "
                   "ด้วยกติกาเดียวกับตอนกดเช็คอินจริง หน้านี้แค่วาดให้ดู",
             "url": "/web/checkin/gps",
             "cites": ("PLRS-82", "TC-005")},
        ],
    },
    {
        "id": "member",
        "persona": "สมาชิก",
        "icon": "🧑",
        "title": "ผมจอดบ่อย ไม่อยากกรอกทะเบียนรถซ้ำทุกครั้ง",
        "intro": "สมัครบัญชีแล้วเก็บรถของตัวเองไว้ ครั้งต่อไปไม่ต้องพิมพ์ทะเบียนใหม่ "
                 "หน้าพวกนี้เข้าได้เฉพาะตอนล็อกอิน — ลองเปิดทั้งที่ยังไม่ล็อกอินดูได้ "
                 "ระบบจะพากลับไปหน้าล็อกอินเอง",
        "steps": [
            {"title": "สมัครสมาชิก",
             "do": "กรอกชื่อ อีเมล เบอร์ และรหัสผ่าน (สั้นกว่า 8 ตัวระบบจะบอกทันที) "
                   "สมัครเสร็จถือว่าล็อกอินให้เลย ไม่ต้องล็อกอินซ้ำ",
             "url": "/web/signup",
             "cites": ("PLRS-85", "TC-001")},
            {"title": "เก็บทะเบียนรถไว้ในโปรไฟล์",
             "do": "หน้าโปรไฟล์แสดงชื่อ อีเมล เบอร์ และ 'รถของฉัน' — เพิ่มทะเบียนได้ ลบได้ "
                   "ทะเบียนซ้ำของตัวเองระบบจะไม่ให้ใส่ซ้ำ และรถของคนอื่นจะไม่มีทางโผล่มาในนี้",
             "url": "/web/profile",
             "cites": ("PLRS-86", "TC-001")},
        ],
    },
    {
        "id": "owner",
        "persona": "เจ้าของลานจอด",
        "icon": "🏢",
        "title": "ผมมีที่ว่างหน้าบ้าน อยากปล่อยเช่า",
        "intro": "สมัคร → สร้างลาน → เพิ่มช่องจอด จบใน 3 ฟอร์มบนหน้าเดียว",
        "steps": [
            {"title": "สมัคร สร้างลาน และเพิ่มช่องจอด",
             "do": "ทั้งสามฟอร์มอยู่บนหน้าเดียวกัน ทำจากบนลงล่าง — รหัสหน้าลานต้องเป็นตัวเลข 4 หลัก "
                   "(ลองใส่ '12a4' ดูจะเห็นว่าระบบบอกอะไร)",
             "url": "/web/owner",
             "cites": ("PLRS-49", "TC-002")},
        ],
    },
    {
        "id": "staff",
        "persona": "พนักงานหน้าลาน",
        "icon": "👮",
        "title": "มีรถจอดเกินเวลา ผมต้องเช็ค",
        "intro": "ค้นจากทะเบียนรถอย่างเดียว เห็นว่าใครกำลังจอดอยู่และเกินเวลาหรือยัง",
        "steps": [
            {"title": "ค้นด้วยทะเบียนรถ",
             "do": "พิมพ์ทะเบียนของ Demo Driver One แล้วดูสถานะการจอดปัจจุบัน "
                   "(ทะเบียนที่ไม่มีในระบบจะขึ้นข้อความบอก ไม่ใช่หน้าว่าง)",
             "url": "/web/staff/search",
             "cites": ("PLRS-23", "TC-001")},
        ],
    },
]

# The API console below the tour — for whoever wants to see the wiring. Same rows, read as
# requests rather than as screens.
API_STEPS = [
    ("PLRS-5", "TC-001", "จอง 2 ชั่วโมง — ล็อกช่องไว้ 300 วินาที ราคา 2 ชม. × ฿40 = ฿80",
     {"<dynamic_driver_id>": 1, "<dynamic_lot_id>": 1}),
    ("PLRS-5", "TC-002", "จอง 30 นาที — เศษชั่วโมงปัดขึ้น จึงคิดเต็มชั่วโมง ฿40",
     {"<dynamic_driver_id>": 2, "<dynamic_lot_id>": 1}),
    ("PLRS-5", "TC-006", "ลืมใส่รหัสผู้ขับ — ทุก field ที่ขาดมีข้อความของตัวเอง",
     {"<dynamic_lot_id>": 1}),
    ("PLRS-55", "TC-001", "ข้ามเที่ยงคืน 23:00→01:00 = 2 ชม. = ฿80",
     {"<dynamic_id> + 1": 1, "<dynamic_id> + 2": 2}),
    ("PLRS-55", "TC-004", "ติ๊กข้ามคืนแต่ใส่เวลาแบบวันเดียวกัน — ขัดกันเอง ระบบไม่เดาให้",
     {"<dynamic_id> + 1": 1, "<dynamic_id> + 2": 2}),
    ("PLRS-50", "TC-009", "อ้าง session ที่ไม่มีอยู่จริง — 404 พร้อมข้อความตรงตัว",
     {"<non_existent_integer_id>": 999999, "<dynamic_id>": 999999}),
]
# ---------------------------------------------------------------------------------------------


def _substitute(text: str, subs: dict) -> str:
    for token in sorted(subs, key=len, reverse=True):   # longest first: "<x> + 1" beats "<x>"
        text = text.replace(token, str(subs[token]))
    return text


def _api_step(ticket: str, case_id: str, narrative: str, subs: dict) -> dict:
    with open(f"{QA_DESIGNS}\\{ticket}.csv", encoding="utf-8-sig") as f:
        row = next((r for r in csv.DictReader(f) if r["CaseID"].strip() == case_id), None)
    if row is None:
        raise SystemExit(f"❌ {ticket} {case_id}: no such row")
    call = _CALL.search(_substitute(row["Steps"], subs))
    if not call:
        raise SystemExit(f"❌ {ticket} {case_id}: Steps has no parseable 'Call METHOD /path'")
    payload = None
    if call.group(3):
        try:
            payload = ast.literal_eval(call.group(3).replace("true", "True")
                                       .replace("false", "False").replace("null", "None"))
        except (ValueError, SyntaxError) as e:
            raise SystemExit(f"❌ {ticket} {case_id}: payload does not parse: {e}")
    expected = _substitute(row["ExpectedResult"], subs)
    status = _STATUS.search(expected)
    if not status:
        raise SystemExit(f"❌ {ticket} {case_id}: ExpectedResult declares no HTTP status")
    return {"source": f"{ticket} {case_id}", "narrative": narrative,
            "method": call.group(1), "path": call.group(2), "payload": payload,
            "expect_status": int(status.group(1)),
            "expect_contains": _facts(ticket, case_id)["shows"][:4]}


def build_api() -> list:
    return [{"id": "api-console",
             "title": "เบื้องหลัง: ยิง API ตรงๆ",
             "intro": "ขั้นตอนเดียวกับที่หน้าจอทำ แต่เห็น request และคำตอบดิบๆ",
             "steps": [_api_step(*s) for s in API_STEPS]}]


def build() -> list:
    tour = []
    for scenario in TOUR:
        steps = []
        for step in scenario["steps"]:
            facts = _facts(*step["cites"])
            steps.append({"title": step["title"], "do": step["do"], "url": step["url"],
                          "source": facts["source"], "shows": facts["shows"][:6]})
        tour.append({"id": scenario["id"], "persona": scenario["persona"],
                     "icon": scenario["icon"], "title": scenario["title"],
                     "intro": scenario["intro"], "steps": steps})
    return tour


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="regenerate and diff; write nothing")
    args = ap.parse_args()

    outputs = {TOUR_TARGET: build(), API_TARGET: build_api()}
    stale = []
    for path, doc in outputs.items():
        rendered = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
        if args.check:
            try:
                with open(path, encoding="utf-8") as f:
                    current = f.read()
            except FileNotFoundError:
                current = ""
            if current != rendered:
                stale.append(path)
            continue
        with open(path, "w", encoding="utf-8") as f:
            f.write(rendered)

    if args.check:
        if stale:
            print("❌ stale — regenerate and commit:\n  " + "\n  ".join(stale))
            return 1
        print("✅ up to date")
        return 0

    tour, api = outputs[TOUR_TARGET], outputs[API_TARGET]
    print(f"✅ tour: {len(tour)} personas / {sum(len(s['steps']) for s in tour)} screens")
    print(f"✅ api : {sum(len(s['steps']) for s in api)} requests")
    return 0


if __name__ == "__main__":
    sys.exit(main())
