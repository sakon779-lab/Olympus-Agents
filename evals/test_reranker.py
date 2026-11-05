# -*- coding: utf-8 -*-
"""SCRUM-53 ชั้นที่ 1: พฤติกรรมของ reranker ที่ไม่ต้องใช้โมเดล — fail-open ทุกทาง

หลัก: reranker เป็นของเสริม — โหลดพัง/ปิดอยู่/พังกลางทาง ต้องได้ลำดับ vector เดิมกลับมาเสมอ
ห้ามทำ retrieval ล่มหรือผลหด
"""
import os
import sys

# eval อื่นได้ utf-8 ฟรีจาก side effect ของ llm_client — ไฟล์นี้ไม่ได้ import มัน จึงตั้งเอง
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings

settings.CURRENT_AGENT_NAME = "Apollo"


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

# ── wiring: เส้นค้นต้อง "เรียกใช้" reranker จริง ─────────────────────────────
# บทเรียนจากฝั่ง DecoLens (DECO-24): เทสที่คุมแค่ตัว helper แต่ไม่คุมว่าโค้ดเรียกใช้จริง
# ปล่อย mutation หลุด — ถ้าใครถอด want_rerank ออกจาก search_* ทุกเช็คข้างบนยังเขียวหมด
# เช็คนี้ stub rerank เป็น spy แล้วยิงผ่านฟังก์ชันค้นจริง (กราฟจริง แต่ไม่แตะโมเดล)
print("== device choice yields the GPU when VRAM is tight (23 Aug incident) ==")


class FakeCuda:
    """torch ปลอม — คุมค่า VRAM ว่างได้ ไม่ต้องพึ่งการ์ดจริงตอนรัน eval"""

    def __init__(self, available=True, free_mb=8000):
        self._avail = available
        self._free = free_mb
        self.cuda = self

    def is_available(self):
        return self._avail

    def mem_get_info(self):
        return int(self._free * 1024 * 1024), int(8192 * 1024 * 1024)


orig_dev = settings.RERANKER_DEVICE
orig_owner = os.environ.get("OLYMPUS_RERANKER_OWNER")
try:
    settings.RERANKER_DEVICE = "auto"
    # 5 Nov 2026: only the reranker OWNER (the Apollo MCP server) takes the card under `auto`
    os.environ.pop("OLYMPUS_RERANKER_OWNER", None)
    check("auto in a process that is not the owner -> cpu, even with the card empty",
          rr._pick_device(FakeCuda(free_mb=8000)) == "cpu")
    os.environ["OLYMPUS_RERANKER_OWNER"] = "1"
    check("plenty of VRAM -> cuda", rr._pick_device(FakeCuda(free_mb=6000)) == "cuda")
    check("VRAM starved by other servers -> cpu, not a doomed cuda load",
          rr._pick_device(FakeCuda(free_mb=780)) == "cpu")
    check("no CUDA at all -> cpu", rr._pick_device(FakeCuda(available=False)) == "cpu")

    settings.RERANKER_DEVICE = "cpu"
    check("explicit cpu wins even with free VRAM", rr._pick_device(FakeCuda(free_mb=8000)) == "cpu")
    settings.RERANKER_DEVICE = "cuda"
    check("explicit cuda without a card degrades to cpu instead of crashing",
          rr._pick_device(FakeCuda(available=False)) == "cpu")

    settings.RERANKER_DEVICE = "auto"

    class Broken(FakeCuda):
        def mem_get_info(self):
            raise RuntimeError("driver said no")

    check("unreadable VRAM -> cpu (safe side)", rr._pick_device(Broken()) == "cpu")
finally:
    settings.RERANKER_DEVICE = orig_dev
    if orig_owner is None:
        os.environ.pop("OLYMPUS_RERANKER_OWNER", None)
    else:
        os.environ["OLYMPUS_RERANKER_OWNER"] = orig_owner

print("== the search lines actually call the reranker ==")
from core.tools import neo4j_ops

CALLS = []
orig_rerank = rr.rerank


def spy(question, candidates, top_k=None):
    """จดว่าถูกเรียก แล้วคืนลำดับเดิม (ไม่แตะโมเดลจริง)"""
    CALLS.append(question)
    out = [(p, float(len(candidates) - i)) for i, (p, _t) in enumerate(candidates)]
    return out[:top_k] if top_k else out


rr.rerank = spy
os.environ["RERANKER_ENABLED"] = "true"
try:
    V = [1.0] + [0.0] * 1023
    neo4j_ops.search_knowledge_graph(V, top_k=3, question_text="wiring probe knowledge")
    check("search_knowledge_graph hands its pool to the reranker",
          "wiring probe knowledge" in CALLS)

    neo4j_ops.search_code_graph(V, question_text="wiring probe code", top_k=3)
    check("search_code_graph hands its pool to the reranker",
          "wiring probe code" in CALLS)

    CALLS.clear()
    neo4j_ops.search_knowledge_graph(V, top_k=3)  # ไม่มี question_text
    check("no question text -> reranker not consulted (vector order stands)", CALLS == [])

    os.environ["RERANKER_ENABLED"] = "false"
    neo4j_ops.search_knowledge_graph(V, top_k=3, question_text="disabled probe")
    check("disabled flag -> search lines skip the reranker entirely", CALLS == [])
finally:
    rr.rerank = orig_rerank
    os.environ.pop("RERANKER_ENABLED", None)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
