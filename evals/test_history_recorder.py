# -*- coding: utf-8 -*-
"""No-LLM eval: การบันทึกบทสนทนาต้องครบจริง เล่นซ้ำได้จริง และไม่เขียนความลับลงดิสก์

ไฟล์นี้บันทึกของลงดิสก์ **ถาวร** และเนื้อหาคือบทสนทนาเต็มของ agent ซึ่งมีโค้ดของ repo ปลายทาง
และผลเครื่องมือทั้งหมด ⇒ สามอย่างต้องจริงเสมอ ไม่ใช่ "น่าจะจริง":
  1. คืนรูปได้ครบทุกตัวอักษร (ไม่งั้น replay ก็ยังเดาเหมือนเดิม ซึ่งเป็นปัญหาที่มันมาแก้)
  2. ไม่เขียน token ลงไฟล์
  3. พังเองแล้วต้องไม่ทำให้รอบงานของ agent พัง

    python evals/test_history_recorder.py
"""
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings  # noqa: E402
from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()
settings.CURRENT_AGENT_NAME = "Hephaestus"

failures = []


def check(name, ok, detail=""):
    print(("  PASS " if ok else "  FAIL ") + name)
    if not ok:
        failures.append(name)
        if detail:
            print("        " + str(detail)[:300])


tmp = tempfile.mkdtemp(prefix="histrec_")
os.environ["HISTORY_DIR"] = tmp
os.environ["RECORD_HISTORY"] = "1"

import core.history_recorder as hr  # noqa: E402

hr._STATE.clear()

BIG = "SYSTEM PROMPT " + ("x" * 43000)      # ขนาดจริงของ prompt Hephaestus
try:
    print("== บันทึกแล้วคืนรูปได้ครบ ==")
    paths = set()
    for i in range(6):
        p = hr.record_call([{"role": "system", "content": BIG},
                            {"role": "user", "content": "task %d" % i},
                            {"role": "assistant", "content": "turn %d" % i}],
                           "response %d" % i, agent="Hephaestus", model="deepseek-v4-flash")
        paths.add(p)
    check("หนึ่งรอบงาน หนึ่งไฟล์", len(paths) == 1, paths)
    path = paths.pop()
    meta, calls = hr.load(path)
    check("meta มี agent + model", meta.get("agent") == "Hephaestus" and meta.get("model"), meta)
    check("ครบ 6 call", len(calls) == 6, len(calls))
    check("system prompt คืนรูปครบทุกตัวอักษรทุกเทิร์น",
          all(c["messages"][0]["content"] == BIG for c in calls),
          [len(c["messages"][0]["content"]) for c in calls])
    check("ข้อความสั้นไม่ถูกแตะ",
          [c["messages"][1]["content"] for c in calls] == ["task %d" % i for i in range(6)])
    check("คำตอบถูกเก็บด้วย (ไม่ใช่เก็บแต่คำถาม)",
          [c["response"] for c in calls] == ["response %d" % i for i in range(6)])
    check("ลำดับ n เรียงจาก 1", [c["n"] for c in calls] == [1, 2, 3, 4, 5, 6],
          [c["n"] for c in calls])

    print("\n== dedup: prompt ซ้ำต้องไม่ถูกเขียนซ้ำ ==")
    size = os.path.getsize(path)
    check("ไฟล์เล็กกว่าการเขียนซ้ำตรงๆ อย่างน้อย 4 เท่า", size * 4 < 6 * len(BIG),
          "ไฟล์ %d bytes vs ซ้ำตรงๆ %d bytes" % (size, 6 * len(BIG)))
    raw = open(path, encoding="utf-8").read()
    check("blob ของ prompt มีใบเดียว", raw.count('"kind": "blob"') == 1,
          raw.count('"kind": "blob"'))

    print("\n== ความลับต้องไม่ลงดิสก์ ==")
    hr._STATE.clear()
    FAKE = "ghp_AAAABBBBCCCCDDDDEEEEFFFFGGGGHHHHIIII"
    orig_token = settings.GITHUB_TOKEN
    try:
        settings.GITHUB_TOKEN = FAKE
        leak = ("remote: https://%s@github.com/x/y.git\n" % FAKE) + ("pad " * 600)
        p2 = hr.record_call([{"role": "user", "content": leak}], "ok: %s" % FAKE,
                            agent="Themis", model="m")
        body = open(p2, encoding="utf-8").read()
        check("token ไม่อยู่ในไฟล์เลย", FAKE not in body)
        check("...และถูกแทนด้วย *** (ไม่ใช่ตัดข้อความทิ้งทั้งก้อน)", "***" in body)
        check("token ไม่หลุดทางช่องคำตอบด้วย", FAKE not in body and "ok: ***" in body, body[-200:])
    finally:
        settings.GITHUB_TOKEN = orig_token

    print("\n== ปิดได้ และปิดแล้วต้องไม่เขียนอะไร ==")
    hr._STATE.clear()
    before = len(os.listdir(tmp))
    os.environ["RECORD_HISTORY"] = "0"
    check("RECORD_HISTORY=0 -> คืน None", hr.record_call([{"role": "user", "content": "x"}],
                                                         "y", agent="A") is None)
    check("...และไม่สร้างไฟล์ใหม่", len(os.listdir(tmp)) == before)
    os.environ["RECORD_HISTORY"] = "1"

    print("\n== พังเองแล้วต้องไม่ทำให้รอบงานพัง ==")
    hr._STATE.clear()
    orig_dir = hr._history_dir
    try:
        hr._history_dir = lambda: (_ for _ in ()).throw(OSError("ดิสก์หาย"))
        check("โฟลเดอร์เขียนไม่ได้ -> คืน None ไม่ raise",
              hr.record_call([{"role": "user", "content": "x"}], "y", agent="A") is None)
    finally:
        hr._history_dir = orig_dir
    hr._STATE.clear()
    check("ข้อความที่ไม่ใช่สตริงไม่ทำให้ล้ม",
          hr.record_call([{"role": "user", "content": [{"type": "text", "text": "x"}]}],
                         None, agent="A") is not None)

    print("\n== เพดานขนาดทำงานจริง ==")
    hr._STATE.clear()
    os.environ["HISTORY_MAX_MB"] = "0.01"
    try:
        p3 = None
        for i in range(12):
            # เนื้อหาต้องไม่ซ้ำ ไม่งั้น dedup ทำให้ไฟล์ไม่โตเลยและเพดานไม่เคยถูกชน
            # (รอบแรกเทสข้อนี้แดงเพราะส่ง "y"*4000 เหมือนกันทุกรอบ — บั๊กของเทส ไม่ใช่ของโค้ด)
            p3 = hr.record_call([{"role": "user", "content": ("y%d " % i) * 1200}], "r",
                                agent="Capped")
        body = open(p3, encoding="utf-8").read()
        check("ถึงเพดานแล้วหยุดเขียน และบอกว่าหยุดเพราะอะไร", '"kind": "capped"' in body)
        check("ไฟล์ไม่โตเกินเพดานมาก", os.path.getsize(p3) < 80 * 1024,
              os.path.getsize(p3))
    finally:
        os.environ.pop("HISTORY_MAX_MB", None)

    print("\n== ที่เดียวที่บันทึก: query_qwen ถูกห่อ ไม่ใช่แทรกตามจุด return ==")
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "core", "llm_client.py"), encoding="utf-8").read()
    check("มี _query_qwen_impl (ตัวจริงถูกแยกออก)", "def _query_qwen_impl(" in src)
    check("query_qwen เรียก impl", "_query_qwen_impl(messages," in src)
    check("record_call ถูกเรียกครั้งเดียวใน llm_client", src.count("record_call(") == 1,
          src.count("record_call("))
    check("การบันทึกถูกครอบ try/except (รอบงานต้องไม่พังเพราะ log)",
          "from core.history_recorder import record_call" in src
          and "except Exception:" in src.split("record_call(")[1][:400])
finally:
    shutil.rmtree(tmp, ignore_errors=True)
    os.environ.pop("HISTORY_DIR", None)
    hr._STATE.clear()

print()
if failures:
    print("❌ %d ข้อไม่ผ่าน: %s" % (len(failures), failures))
    sys.exit(1)
print("✅ all checks passed")
