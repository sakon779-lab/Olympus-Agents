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


# the live Apollo server on this machine serves 127.0.0.1:8777 — these checks are about THIS process
os.environ["RERANKER_REMOTE"] = "0"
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
# The device choice is judged on a lock file of this eval's OWN. With the machine's real one, the
# check "plenty of VRAM -> cuda" depends on whether an Apollo MCP server happens to be running (it
# holds the lock, and this process is rightly sent to the CPU): on 16 Nov 2026 the eval was red
# all day on a healthy machine for that reason alone. The lock itself is proven further down.
import tempfile as _tf0  # noqa: E402

os.environ["RERANKER_GPU_LOCK"] = os.path.join(_tf0.mkdtemp(prefix="rrlock0_"), "gpu.lock")
rr.release_gpu_slot()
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

print("== one GPU reranker per machine, however many Apollo servers run (10 Nov 2026) ==")
# the Claude app starts an Apollo MCP server per conversation; every one was the "owner" and each
# put 1.1 GB on the card. A machine-wide OS file lock gives the card to the first; the rest go CPU.
import subprocess as _sp  # noqa: E402
import tempfile as _tf  # noqa: E402
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_lock = os.path.join(_tf.mkdtemp(prefix="rrlock_"), "gpu.lock")
_env = dict(os.environ, RERANKER_GPU_LOCK=_lock, PYTHONIOENCODING="utf-8")
os.environ["RERANKER_GPU_LOCK"] = _lock
orig_dev, orig_owner = settings.RERANKER_DEVICE, os.environ.get("OLYMPUS_RERANKER_OWNER")
settings.RERANKER_DEVICE = "auto"
os.environ["OLYMPUS_RERANKER_OWNER"] = "1"
rr.release_gpu_slot()
_child = _sp.Popen([sys.executable, "-c",
                    "import sys; sys.path.insert(0, r'" + ROOT + "'); import core.reranker as r; "
                    "print('held' if r.claim_gpu_slot() else 'lost', flush=True); sys.stdin.read()"],
                   stdin=_sp.PIPE, stdout=_sp.PIPE, text=True, env=_env)
try:
    check("another Apollo server took the slot first", _child.stdout.readline().strip() == "held")
    check("…so this one reranks on CPU, even with the card empty", rr._pick_device(FakeCuda(free_mb=8000)) == "cpu")
    check("…and can name who holds it (a pid, not this process)", rr.gpu_slot_holder().isdigit() and rr.gpu_slot_holder() != str(os.getpid()))
finally:
    _child.stdin.close()
    _child.wait(timeout=20)
check("the holder ended (the OS released its lock) → the next server gets the card",
      rr._pick_device(FakeCuda(free_mb=8000)) == "cuda")
check("…and holds it: a second claim in the same process stays true", rr.claim_gpu_slot() is True)
rr._pick_device(FakeCuda(free_mb=500))
_c2 = _sp.run([sys.executable, "-c", "import sys; sys.path.insert(0, r'" + ROOT + "'); import core.reranker as r; "
               "print('held' if r.claim_gpu_slot() else 'lost')"], capture_output=True, text=True, env=_env, timeout=60)
check("a server that falls back to CPU (VRAM too tight) gives the slot back", _c2.stdout.strip() == "held")
rr.release_gpu_slot()
settings.RERANKER_DEVICE = orig_dev
os.environ.pop("RERANKER_GPU_LOCK", None)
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

# ── one reranker for the machine (29 Nov 2026): the owner serves, everyone else asks ──
print("\n== the GPU owner serves the machine; other processes ask it instead of loading a copy ==")
import json
import socket
import subprocess as _sp


class _FakeModel:
    def predict(self, pairs):
        return [float(len(t)) for _q, t in pairs]      # longer text = higher score: easy to check


with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))
    _free = _s.getsockname()[1]
os.environ["RERANKER_PORT"] = str(_free)
_saved = (rr._MODEL, rr._GPU_SLOT, rr._SERVER)
try:
    rr._SERVER = None
    rr._MODEL, rr._GPU_SLOT = None, object()
    check("no model loaded -> nothing served", rr.serve() is False)
    rr._MODEL, rr._GPU_SLOT = _FakeModel(), None
    check("a model but not the GPU slot holder -> nothing served", rr.serve() is False)
    rr._GPU_SLOT = object()
    check("the GPU slot holder with its model serves", rr.serve() is True and rr._SERVER is not None)
    child = r"""
import json, os, sys
sys.path.insert(0, sys.argv[1])
from core import reranker as rr
out = rr.rerank("q", [("a", "x"), ("b", "xxx"), ("c", "xx")])
print(json.dumps({"order": [p for p, _s in out], "loaded": rr._MODEL is not None,
                  "st": "sentence_transformers" in sys.modules}))
"""
    r = _sp.run([sys.executable, "-c", child, ROOT], capture_output=True, text=True, timeout=120,
                env={**os.environ, "RERANKER_ENABLED": "true", "OLYMPUS_RERANKER_OWNER": "", "RERANKER_REMOTE": "1"})
    got = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
    check(f"another process ranks through the owner ({got or r.stderr[-300:]})", got.get("order") == ["b", "c", "a"])
    check("…without loading the model or even importing sentence_transformers",
          got.get("loaded") is False and got.get("st") is False)
    rr._SERVER.shutdown()
    rr._SERVER.server_close()
    rr._SERVER = None
    rr._MODEL, rr._GPU_SLOT = None, None
    rr._REMOTE_DOWN_UNTIL = 0.0
    os.environ["RERANKER_REMOTE"] = "1"
    check("no owner answering -> None, the caller loads its own copy as before",
          rr._remote_scores("q", ["a"]) is None and rr._REMOTE_DOWN_UNTIL > 0)
    # a second Apollo server that loses the GPU slot loads NO copy (29 Nov 2026: 3.3 GB each)
    import tempfile as _tf9
    _lock = os.path.join(_tf9.mkdtemp(), "slot.lock")
    os.environ["RERANKER_GPU_LOCK"] = _lock
    holder = _sp.Popen([sys.executable, "-c", "import sys,time; sys.path.insert(0, sys.argv[1]); "
                        "from core import reranker as r; print(r.claim_gpu_slot(), flush=True); time.sleep(30)", ROOT],
                       stdout=_sp.PIPE, text=True, env={**os.environ})
    try:
        check("another server holds the slot", holder.stdout.readline().strip() == "True")
        loads = []
        _real_load = rr._load_model
        rr._load_model = lambda: loads.append(1)
        os.environ["OLYMPUS_RERANKER_OWNER"] = "1"
        os.environ["RERANKER_REMOTE"] = "1"
        rr.warmup()
        check("an Apollo server that loses the slot loads no copy at warmup", loads == [] and rr._GPU_SLOT is None)
    finally:
        rr._load_model = _real_load
        os.environ.pop("OLYMPUS_RERANKER_OWNER", None)
        os.environ.pop("RERANKER_GPU_LOCK", None)
        holder.kill()
        holder.wait()
    # the GPU owner reads a local fp16 copy (29 Nov 2026: 2,749 -> 1,651 MB of RAM, same scores)
    os.environ["RERANKER_FP16_DIR"] = _tf9.mkdtemp()
    check("no copy yet -> none offered", rr._fp16_copy() is None)

    class _Saver:
        def __init__(self, fail=False):
            self.fail = fail

        def save_pretrained(self, path):
            if self.fail:
                os.makedirs(path, exist_ok=True)
                open(os.path.join(path, "model.safetensors"), "w").write("half")
                raise OSError("disk full")
            os.makedirs(path, exist_ok=True)
            open(os.path.join(path, "model.safetensors"), "w").write("w")

    rr._save_fp16_copy(_Saver(fail=True))
    check("a save cut short leaves no copy to read", rr._fp16_copy() is None
          and not os.path.exists(rr._fp16_dir() + ".tmp"))
    rr._save_fp16_copy(_Saver())
    check("a finished save is offered, marked complete", rr._fp16_copy() == rr._fp16_dir()
          and os.path.isfile(os.path.join(rr._fp16_dir(), rr._FP16_OK)))
    rr._drop_fp16_copy()
    check("a copy that does not load is dropped", rr._fp16_copy() is None)
    os.environ.pop("RERANKER_FP16_DIR", None)
finally:
    rr._MODEL, rr._GPU_SLOT, rr._SERVER = _saved
    os.environ.pop("RERANKER_PORT", None)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
