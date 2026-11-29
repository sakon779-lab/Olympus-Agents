# -*- coding: utf-8 -*-
"""SCRUM-53: cross-encoder reranker — จัดอันดับใหม่ด้วยการอ่านคู่ (คำถาม, ผู้สมัคร) จริงๆ

ทำไมต้องมี: bi-encoder (bge-m3) encode คำถามกับเนื้อหาแยกกัน — เคส margin บางที่เก็บมา 3 กรรม
ต่างวาระ (สตูล/DECO-6 แพ้ 4 ครั้ง, Positioning เบียดตั๋วเมื่อคำถามเป็นประโยคยาว, RIDER_CONTAIN
แพ้เพื่อนบ้านชื่อคล้าย) อาการเดียวกันหมด: ตัวถูกอยู่ใน candidates แต่แพ้อันดับด้วย margin บาง
cross-encoder อ่านคำถามกับผู้สมัคร "พร้อมกัน" จึงตัดสินความตรงเจตนาได้ละเอียดกว่า

ดีไซน์:
- model: BAAI/bge-reranker-v2-m3 (พี่น้อง bge-m3 — multilingual ไทย/อังกฤษเหมือน embedding)
- device: GPU (user เคาะ) — fallback CPU อัตโนมัติถ้า CUDA ไม่พร้อม
- fail-open ทุกทาง: โหลดไม่ได้/พัง = คืนลำดับเดิม ห้ามทำ retrieval ล่มเพราะของเสริม
- ปิดได้ด้วย env RERANKER_ENABLED=false (A/B หรือหนีปัญหาเฉพาะหน้าโดยไม่แตะโค้ด)

บทเรียน MCP ที่ต้องเคารพ (SCRUM-48): FastMCP รัน sync tool บนเธรด event loop และการโหลด DLL
ระหว่าง loop วิ่ง = ค้างทั้ง server ⇒ server ที่ใช้ reranker ต้อง import torch ที่ module level
(main thread ก่อน loop เกิด) — ไฟล์นี้จึงแยก "โหลดโมเดล" ออกมาให้เรียก preload ได้จากที่ปลอดภัย
"""
import logging
import os
import threading

# ⚠️ ต้องตั้งที่หัวไฟล์ ก่อน sentence_transformers/huggingface_hub จะถูก import ที่ไหนก็ตาม
# huggingface_hub อ่านค่านี้ "ตอน import module" ครั้งเดียวแล้วเก็บเป็น constant:
#     HF_HUB_OFFLINE = _is_true(os.environ.get("HF_HUB_OFFLINE") or os.environ.get("TRANSFORMERS_OFFLINE"))
# ⇒ ตั้งทาง os.environ หลังจาก import ไปแล้ว ไม่มีผลเลย ซึ่งเป็นเหตุผลที่เวอร์ชันก่อนหน้า
# ของไฟล์นี้ตั้งค่าใน _load_model() แล้วไม่เคยทำงาน — hub ยังยิง HEAD ไป huggingface.co
# ทุกครั้งที่โหลด แล้ว retry ถอยหลัง 5 ครั้งตอนเน็ตสะดุด
#
# วัดจริง 14 ต.ค. 2026 (startup ของ MCP server apollo):
#   reranker.warmup()  40.69s -> 6.89s     · initialize ทั้ง server  28-56s -> 10-11s
# ตัวเลข 28-56 คือเหตุที่ host ตัดทิ้งว่า "Request timed out" เป็นครั้งคราว (timeout 30s)
#
# `local_files_only=True` ที่ CrossEncoder ใช้แทนไม่ได้ — รับเป็น kwarg แต่ไม่ส่งต่อถึงชั้น hub
# (ลองแล้ว 14 ต.ค.: ยังยิงเน็ตและยัง ConnectionReset เหมือนเดิม)
#
# ไม่ทับค่าที่ตั้งมาจากข้างนอก: .env / env ของ shell ชนะ เพื่อให้เครื่องที่ยังไม่มี cache
# ปิดโหมดนี้แล้วโหลดโมเดลรอบแรกได้ (ถ้าไม่ปิด _load_model จะ fail-open — retrieval ยังทำงาน
# แต่เรียงตามคะแนน vector เฉยๆ)
os.environ.setdefault("HF_HUB_OFFLINE", "1")

logger = logging.getLogger("Reranker")

MODEL_NAME = os.environ.get("RERANKER_MODEL", "BAAI/bge-reranker-v2-m3")

_MODEL = None
_MODEL_LOCK = threading.Lock()
_MODEL_FAILED = False  # โหลดพังครั้งแรกแล้วจำไว้ — ไม่วนโหลดซ้ำทุก query


def is_enabled() -> bool:
    return os.environ.get("RERANKER_ENABLED", "true").strip().lower() not in ("false", "0", "no")


_GPU_SLOT = None   # the open lock file while this process holds the machine's one GPU reranker


def _gpu_lock_path() -> str:
    import tempfile
    return os.getenv("RERANKER_GPU_LOCK") or os.path.join(tempfile.gettempdir(), "olympus_reranker_gpu.lock")


def gpu_slot_holder() -> str:
    """The pid written by whoever holds the GPU slot ("" when unknown)."""
    try:
        with open(_gpu_lock_path(), "rb") as f:
            f.seek(16)
            return f.read(32).decode("ascii", "ignore").strip("\x00 \r\n")
    except OSError:
        return ""


def claim_gpu_slot() -> bool:
    """Take the machine's ONE GPU reranker slot: an OS lock on a file, held open for the life of
    this process and released by the OS when it ends, crash included. 10 Nov 2026: the Claude app
    starts an Apollo MCP server per conversation, every one of them is the "owner", and each put
    its own 1.1 GB reranker on the card (two of them plus the embeddings filled 5.7 of 8 GB while
    another session needed it). The first owner gets the card; every later one reranks on CPU."""
    global _GPU_SLOT
    if _GPU_SLOT is not None:
        return True
    path = _gpu_lock_path()
    try:
        # read-write, created if absent, never truncated ("a" mode would append every write)
        f = os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)), "r+b")
    except OSError as e:
        logger.warning(f"⚠️ reranker GPU lock unavailable ({e}) — CPU")
        return False
    try:
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return False
    try:
        f.seek(16)
        f.write(str(os.getpid()).encode("ascii").ljust(32, b" "))
        f.flush()
    except OSError:
        pass
    _GPU_SLOT = f
    return True


def release_gpu_slot() -> None:
    global _GPU_SLOT
    f, _GPU_SLOT = _GPU_SLOT, None
    if f is None:
        return
    try:
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    f.close()


def _pick_device(torch) -> str:
    """เลือก device ของ reranker — GPU เฉพาะเมื่อยังมีที่ว่างพอจริงๆ

    เหตุผล (บทเรียน 23 ส.ค.): warmup ทำต่อ server process และ MCP host spawn apollo ได้
    มากกว่าหนึ่งตัว ⇒ VRAM ถูกกินคูณจำนวน server จนโมเดล VL ในเครื่องประมวลผลรูปไม่ไหว
    (การ์ด 8GB: VL 5.5GB + apollo 2 ตัว 1.9GB = เหลือ 780MB → VLM ตายสนิท)
    reranker เป็นของเสริมที่ CPU ก็ทำได้ (ช้าลงแต่ยังใช้งานได้) จึงต้องยอมถอยให้ VLM
    """
    from core.config import settings  # import ในฟังก์ชัน — กัน circular และให้ eval สลับค่าได้สด

    forced = (settings.RERANKER_DEVICE or "auto").strip().lower()
    if forced in ("cpu", "cuda"):
        if forced == "cuda" and not torch.cuda.is_available():
            logger.warning("⚠️ RERANKER_DEVICE=cuda แต่ไม่มี CUDA — ใช้ CPU แทน")
            return "cpu"
        return forced

    # 5 Nov 2026 (user: "reranker + embeddings own the card"): `auto` puts a reranker on the GPU
    # only in the process that OWNS one — the Apollo MCP server (OLYMPUS_RERANKER_OWNER=1), warm,
    # serving every consult. Every other process that happens to call search_knowledge_graph
    # (an agent's ask_apollo, the kb_sync probe, a red-team child, a chain) used to load its own
    # 1.1GB copy on the card too: five copies, the card full, and ollama's bge-m3 re-placed on the
    # CPU at its next reload (20x slower embeddings for everyone). Those processes rerank on CPU —
    # seconds per question — and never take VRAM from the embeddings.
    if os.getenv("OLYMPUS_RERANKER_OWNER", "") != "1":
        logger.info("reranker on CPU — this process is not the reranker owner (Apollo MCP server)")
        return "cpu"

    if not torch.cuda.is_available():
        return "cpu"
    if not claim_gpu_slot():
        who = gpu_slot_holder()
        logger.info(f"reranker on CPU — another Apollo server{f' (pid {who})' if who else ''} holds the GPU reranker")
        return "cpu"
    try:
        free_bytes, _total = torch.cuda.mem_get_info()
        free_mb = free_bytes / 1024 / 1024
        need = settings.RERANKER_MIN_FREE_VRAM_MB
        if free_mb < need:
            logger.warning(f"⚠️ VRAM ว่าง {free_mb:.0f}MB < {need}MB ที่ต้องการ — reranker ลง CPU "
                           f"(ปรับได้ที่ RERANKER_DEVICE / RERANKER_MIN_FREE_VRAM_MB)")
            release_gpu_slot()   # not using the card: a later server may
            return "cpu"
        logger.info(f"🎮 VRAM ว่าง {free_mb:.0f}MB — reranker ขึ้น GPU")
        return "cuda"
    except Exception as e:
        logger.warning(f"⚠️ อ่าน VRAM ไม่ได้ ({e}) — reranker ลง CPU เพื่อความปลอดภัย")
        release_gpu_slot()
        return "cpu"


def _fp16_dir() -> str:
    import tempfile
    base = os.environ.get("RERANKER_FP16_DIR") or os.path.join(
        os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(), "olympus", "reranker-fp16")
    return os.path.join(base, MODEL_NAME.replace("/", "--"))


_FP16_OK = "OLYMPUS_FP16_OK"     # written last: a copy without it was cut short and is never read


def _fp16_copy():
    d = _fp16_dir()
    return d if os.path.isfile(os.path.join(d, _FP16_OK)) else None


def _drop_fp16_copy() -> None:
    import shutil
    shutil.rmtree(_fp16_dir(), ignore_errors=True)


def _save_fp16_copy(model) -> None:
    """The loaded fp16 model saved once (~1.1 GB on disk), through a temp folder renamed into place."""
    import shutil
    d = _fp16_dir()
    tmp = d + ".tmp"
    try:
        shutil.rmtree(tmp, ignore_errors=True)
        model.save_pretrained(tmp)
        with open(os.path.join(tmp, _FP16_OK), "w", encoding="utf-8") as f:
            f.write(MODEL_NAME + "\n")
        shutil.rmtree(d, ignore_errors=True)
        os.replace(tmp, d)
        logger.info(f"💾 fp16 copy of the reranker saved to {d} — the next start reads that")
    except Exception as e:  # noqa: BLE001 — the copy only saves RAM; the model is loaded either way
        shutil.rmtree(tmp, ignore_errors=True)
        logger.warning(f"⚠️ could not save the reranker's fp16 copy ({e})")


def _load_model():
    global _MODEL, _MODEL_FAILED
    if _MODEL is not None or _MODEL_FAILED:
        return _MODEL
    with _MODEL_LOCK:
        if _MODEL is not None or _MODEL_FAILED:
            return _MODEL
        try:
            import torch
            from sentence_transformers import CrossEncoder

            device = _pick_device(torch)
            # fp16 บน GPU: weights 2.2GB → ~1.1GB ทั้งเวลา copy และ VRAM (แชร์การ์ดกับงานอื่น)
            kwargs = {"device": device, "max_length": 512}
            if device == "cuda":
                kwargs["model_kwargs"] = {"dtype": torch.float16}
            # 29 Nov 2026: on the GPU the model is loaded from a local fp16 copy — the hub's fp32 file is
            # read whole into RAM before it is cast and moved, and the owner kept 1.1 GB more RAM for it
            # (2,749 → 1,651 MB measured; scores identical). The copy is written once, on first load.
            src = _fp16_copy() if device == "cuda" else None
            logger.info(f"🔃 Loading reranker {src or MODEL_NAME} on {device}...")
            # โหมด offline ถูกตั้งที่หัวไฟล์แล้ว (ดูเหตุผลยาวๆ ตรงนั้น) — ห้ามย้ายมาตั้งตรงนี้
            # เพราะ huggingface_hub อ่านค่าไปตั้งแต่ตอน import `sentence_transformers` ข้างบน
            try:
                _MODEL = CrossEncoder(src or MODEL_NAME, **kwargs)
            except Exception as e:  # noqa: BLE001 — a bad copy is dropped, the hub's file still loads
                if not src:
                    raise
                logger.warning(f"⚠️ fp16 copy {src} did not load ({e}) — dropped, loading {MODEL_NAME}")
                _drop_fp16_copy()
                src = None
                _MODEL = CrossEncoder(MODEL_NAME, **kwargs)
            if device == "cuda" and not src:
                _save_fp16_copy(_MODEL)
            logger.info(f"✅ Reranker ready on {device}")
        except Exception as e:
            _MODEL_FAILED = True
            release_gpu_slot()     # nobody serves a model that did not load: a later server may
            hint = ""
            if os.environ.get("HF_HUB_OFFLINE", "").strip() not in ("", "0", "false", "no"):
                hint = (f" · HF_HUB_OFFLINE เปิดอยู่ ถ้าเครื่องนี้ยังไม่มี cache ของ {MODEL_NAME} "
                        f"ให้ตั้ง HF_HUB_OFFLINE=0 รันหนึ่งรอบเพื่อโหลดโมเดล แล้วเปิดกลับ")
            logger.error(f"❌ Reranker load failed (retrieval falls back to vector order): {e}{hint}")
    return _MODEL


def warmup():
    """โหลดโมเดล + predict หลอกหนึ่งครั้ง — ต้องเรียกจาก MAIN THREAD ก่อน event loop เริ่มเท่านั้น

    ทำไมต้อง predict ด้วย: การโหลดโมเดลดึง DLL ของ transformers/tokenizers/safetensors และ
    predict ครั้งแรกดึง cublas/cudnn เพิ่ม — DLL พวกนี้ทุกตัวต้องขึ้นบน main thread ก่อน loop
    (บทเรียน SCRUM-48/53: โหลดใน preload thread แล้วค้างที่ create_module ทั้งที่ torch เอง
    ขึ้นไปแล้ว — เพราะห่วงโซ่โมเดลมี DLL "ตัวอื่น" ที่ยังไม่เคยโหลด)"""
    if not is_enabled():
        return
    # 29 Nov 2026: the Claude app starts an Apollo server per conversation; the one that wins the
    # GPU slot loads the model and serves it (serve()), and every other one loaded a CPU copy of its
    # own at start — 3.3 GB of RAM each, the CPU at 83% while two loaded at once. A server that does
    # not win the slot now asks the owner instead and loads nothing.
    from core.config import settings
    if (os.getenv("OLYMPUS_RERANKER_OWNER", "") == "1" and os.environ.get("RERANKER_REMOTE", "1") != "0"
            and (settings.RERANKER_DEVICE or "auto").strip().lower() == "auto" and not claim_gpu_slot()):
        who = gpu_slot_holder()
        logger.info(f"reranker: another Apollo server{f' (pid {who})' if who else ''} holds it — this one asks "
                    f"127.0.0.1:{_port()} and loads no copy")
        return
    model = _load_model()
    if model is not None:
        try:
            model.predict([("warmup", "warmup")])
        except Exception as e:
            logger.error(f"❌ Reranker warmup predict failed: {e}")
            return
        serve()      # the GPU slot holder serves the machine (no-op anywhere else)


def rerank(question: str, candidates: list, top_k: int = None) -> list:
    """จัดอันดับ candidates ใหม่ตามความตรงกับคำถาม

    candidates: list ของ (payload, text) — payload คืออะไรก็ได้ (จะถูกคืนตามลำดับใหม่),
    text คือเนื้อที่ให้ cross-encoder อ่านเทียบกับคำถาม
    คืน: list ของ (payload, score) เรียงคะแนนมากไปน้อย — ถ้า reranker ใช้ไม่ได้
    คืนลำดับเดิมพร้อม score ไล่ลงเพื่อให้ caller ใช้ต่อได้โดยไม่ต้องเช็คสองแบบ
    """
    if not candidates:
        return []
    fallback = [(payload, float(len(candidates) - i))
                for i, (payload, _text) in enumerate(candidates)]
    if not is_enabled():
        return fallback[:top_k] if top_k else fallback

    # the machine's owner first (serve() below): no 2.2 GB copy in every process that asks
    remote = _remote_scores(question, [(text or "")[:1500] for _payload, text in candidates]) if _MODEL is None else None
    if remote is not None:
        ranked = sorted(zip((p for p, _t in candidates), remote), key=lambda x: x[1], reverse=True)
        return ranked[:top_k] if top_k else ranked

    # ใน MCP server ห้าม lazy-load เด็ดขาด: tool รันบนเธรด event loop และการโหลด DLL ตรงนั้น
    # แขวนทั้ง server (เจอจริง 23 ส.ค. — ทุก tool timeout รวมตัวที่ไม่แตะ reranker เพราะ
    # _IMPORT_LOCK ถูกถือค้าง) — ถ้า warmup ตอนเปิด server ไม่สำเร็จ ก็อยู่กับลำดับ vector ไป
    if os.environ.get("OLYMPUS_MCP_SERVER") and _MODEL is None:
        return fallback[:top_k] if top_k else fallback

    model = _load_model()
    if model is None:
        return fallback[:top_k] if top_k else fallback

    try:
        # ตัด text กัน pair ยาวเกิน max_length จนเหลือแต่หัว — เอาช่วงต้นซึ่งเป็น summary/หัวข้อ
        pairs = [(question, (text or "")[:1500]) for _payload, text in candidates]
        scores = model.predict(pairs)
        ranked = sorted(zip((p for p, _t in candidates), (float(s) for s in scores)),
                        key=lambda x: x[1], reverse=True)
        return ranked[:top_k] if top_k else ranked
    except Exception as e:
        logger.error(f"❌ Rerank failed mid-flight (falling back to vector order): {e}")
        return fallback[:top_k] if top_k else fallback


# ── one reranker for the machine: the owner serves it on localhost (29 Nov 2026) ───────────────
# The user: the KB-sync probe should use Apollo's reranker instead of loading its own. Every
# process that is not the owner loaded a CPU copy of the 2.2 GB model for every probe round (the
# Jenkins KB-Sync job: 2.6 GB of RAM every two hours). The process that holds the machine's GPU
# slot (an Apollo MCP server) now also answers POST /rerank on 127.0.0.1; every other process asks
# it first and loads its own copy only when no owner answers. Localhost only, no state.

_SERVER = None
_PREDICT_LOCK = threading.Lock()
_REMOTE_DOWN_UNTIL = 0.0
MAX_REMOTE_TEXTS = 400
MAX_REMOTE_BODY = 4 * 1024 * 1024


def _port() -> int:
    return int(os.environ.get("RERANKER_PORT", "8777"))


def _predict(pairs: list) -> list:
    with _PREDICT_LOCK:                       # the HTTP threads and the MCP tools share one model
        return [float(s) for s in _MODEL.predict(pairs)]


def serve() -> bool:
    """Start the machine's rerank service — only in the process that holds the GPU slot, with the
    model loaded. True when this process serves (or already does)."""
    global _SERVER
    if _SERVER is not None:
        return True
    if _MODEL is None or _GPU_SLOT is None or os.environ.get("RERANKER_SERVE", "1") == "0":
        return False
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class _Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, obj: dict):
            data = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            if self.path == "/health":
                return self._send(200, {"ok": True, "pid": os.getpid(), "model": MODEL_NAME})
            return self._send(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            if self.path != "/rerank":
                return self._send(404, {"error": "not found"})
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > MAX_REMOTE_BODY:
                return self._send(413, {"error": "body too large or empty"})
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8"))
                q, texts = str(body["question"]), [str(t or "")[:1500] for t in body["texts"]]
            except Exception:  # noqa: BLE001
                return self._send(400, {"error": "want {question, texts: [...]}"})
            if len(texts) > MAX_REMOTE_TEXTS:
                return self._send(413, {"error": f"at most {MAX_REMOTE_TEXTS} texts"})
            try:
                return self._send(200, {"scores": _predict([(q, t) for t in texts])})
            except Exception as e:  # noqa: BLE001
                return self._send(500, {"error": str(e)[:200]})

        def log_message(self, *args):  # the MCP server's stdout is the protocol pipe
            pass

    try:
        srv = ThreadingHTTPServer(("127.0.0.1", _port()), _Handler)
    except OSError as e:
        logger.warning(f"⚠️ rerank service not started on 127.0.0.1:{_port()} ({e})")
        return False
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, name="rerank-service", daemon=True).start()
    _SERVER = srv
    logger.info(f"🛰️ rerank service on 127.0.0.1:{_port()} — other processes use this reranker")
    return True


def _remote_scores(question: str, texts: list):
    """The owner's scores for these texts, or None (no owner answering, or this IS the owner)."""
    global _REMOTE_DOWN_UNTIL
    import time
    if _GPU_SLOT is not None or _SERVER is not None or os.environ.get("RERANKER_REMOTE", "1") == "0":
        return None
    if time.time() < _REMOTE_DOWN_UNTIL or len(texts) > MAX_REMOTE_TEXTS:
        return None
    import json
    import urllib.request
    req = urllib.request.Request(f"http://127.0.0.1:{_port()}/rerank", method="POST",
                                 data=json.dumps({"question": question, "texts": texts}).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # localhost never through a proxy
    try:
        with opener.open(req, timeout=float(os.environ.get("RERANKER_REMOTE_TIMEOUT", "30"))) as r:
            scores = json.loads(r.read().decode("utf-8")).get("scores")
        if isinstance(scores, list) and len(scores) == len(texts):
            return [float(s) for s in scores]
    except Exception as e:  # noqa: BLE001 — no owner: load a copy here, as before
        logger.info(f"reranker owner not answering on 127.0.0.1:{_port()} ({type(e).__name__}) — local copy")
    _REMOTE_DOWN_UNTIL = time.time() + 60
    return None
