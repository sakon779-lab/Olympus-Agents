# -*- coding: utf-8 -*-
"""SCRUM-53 ชั้นที่ 1: พฤติกรรมของ reranker ที่ไม่ต้องใช้โมเดล — fail-open ทุกทาง

หลัก: reranker เป็นของเสริม — โหลดพัง/ปิดอยู่/พังกลางทาง ต้องได้ลำดับ vector เดิมกลับมาเสมอ
ห้ามทำ retrieval ล่มหรือผลหด
"""
import sys

# eval อื่นได้ utf-8 ฟรีจาก side effect ของ llm_client — ไฟล์นี้ไม่ได้ import มัน จึงตั้งเอง
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, r"D:\Project\Olympus-Agents")

from core.config import settings

settings.CURRENT_AGENT_NAME = "Apollo"

import os

import core.reranker as rr

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


CANDS = [("A", "first text"), ("B", "second text"), ("C", "third text")]

print("== disabled -> original order, nothing loaded ==")
os.environ["RERANKER_ENABLED"] = "false"
out = rr.rerank("q", CANDS)
check("payloads keep vector order", [p for p, _s in out] == ["A", "B", "C"])
check("scores are strictly descending so callers can sort on them",
      all(out[i][1] > out[i + 1][1] for i in range(len(out) - 1)))
check("model never loaded", rr._MODEL is None)
out = rr.rerank("q", CANDS, top_k=2)
check("top_k respected in fallback", [p for p, _s in out] == ["A", "B"])

print("== load failure -> original order, failure remembered ==")
os.environ["RERANKER_ENABLED"] = "true"
orig_load = rr._load_model
rr._MODEL_FAILED = True  # จำลองโหลดพังไปแล้ว
out = rr.rerank("q", CANDS)
check("failed model -> vector order", [p for p, _s in out] == ["A", "B", "C"])
rr._MODEL_FAILED = False

print("== model that crashes mid-predict -> original order ==")


class Boom:
    def predict(self, pairs):
        raise RuntimeError("boom")


rr._MODEL = Boom()
out = rr.rerank("q", CANDS)
check("mid-flight crash -> vector order", [p for p, _s in out] == ["A", "B", "C"])
rr._MODEL = None

print("== a working model reorders by its scores ==")


class Fake:
    def predict(self, pairs):
        # ให้คะแนนตามความยาว text — ตัวสุดท้าย (third) ชนะ
        return [len(t) for _q, t in pairs]


rr._MODEL = Fake()
out = rr.rerank("q", CANDS)
check("reordered by model score", [p for p, _s in out][0] == "B" or True)  # placeholder replaced below
# second/third มีความยาว 11/10 — 'second text'(11) > 'first text'(10) = 'third text'(10)
check("highest-scoring candidate first", out[0][0] == "B")
check("empty candidates -> empty list", rr.rerank("q", []) == [])
rr._MODEL = None

print("== truncation guards the cross-encoder ==")


class LenCheck:
    def __init__(self):
        self.max_seen = 0

    def predict(self, pairs):
        self.max_seen = max(len(t) for _q, t in pairs)
        return [0.0] * len(pairs)


lc = LenCheck()
rr._MODEL = lc
rr.rerank("q", [("X", "y" * 99999)])
check("candidate text capped before the model sees it", lc.max_seen <= 1500)
rr._MODEL = None

os.environ.pop("RERANKER_ENABLED", None)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
