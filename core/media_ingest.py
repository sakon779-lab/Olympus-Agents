# -*- coding: utf-8 -*-
"""Media attachments → text the KB can search, plus an Asset record that points back at the file.

The KB stores TEXT (bge-m3, 1024-dim vectors from text) and a pointer, never the file: a vector
of a picture in the same index would be queried against text and silently match nothing. So every
image, audio or video attached to a card becomes
  - chunks of the ticket (searchable like its description, each with a 🔗 Reference to the
    attachment — for audio/video a `#t=<seconds>` so a hit points at the moment, not the file)
  - one `(:Asset {id: sha256})-[:ATTACHED_TO]->(:Ticket)` node in Neo4j + a row in Postgres
    `kb_assets`, holding kind, filename, uri, duration, the model that extracted it and the
    extracted text — the file itself stays in Jira
Extraction runs once per sha256 + model: a re-sync of the card reuses the stored text.

  image → VLM (core.vlm_client.describe_image — DeepSeek since 5 Nov 2026)
  audio → transcript with timestamps (faster-whisper, local GPU; WHISPER_MODEL, default medium)
  video → transcript of its audio + one keyframe every MEDIA_KEYFRAME_S seconds (ffmpeg, capped
          at MEDIA_MAX_KEYFRAMES) read by the same VLM → one timeline

fail-open everywhere, like the image path before it: a file that cannot be read is skipped with
a warning that reaches the sync result; the ticket's text still syncs. The heavy tools are module
functions (transcribe, keyframes, probe_duration) so an eval can stub them (5 Nov 2026).
"""
import hashlib
import logging
import os
import shutil
import subprocess
import tempfile
from datetime import datetime

from core.config import settings

logger = logging.getLogger("MediaIngest")

KINDS = {"image": "image/", "audio": "audio/", "video": "video/"}

FRAME_PROMPT = """This is one frame, at {ts}, of a screen recording or video attached to a software ticket.
Describe what is on screen at this moment: every visible text VERBATIM in quotes (buttons, labels,
messages, errors), the controls, the state (empty / loading / error / disabled) and every number.
Do NOT guess what is not visible. Compact bullet list, no preamble."""


def kind_of(mime: str):
    mime = str(mime or "").lower()
    for kind, prefix in KINDS.items():
        if mime.startswith(prefix):
            return kind
    return None


def sha256(data: bytes) -> str:
    return hashlib.sha256(data or b"").hexdigest()


def _fmt(sec: float) -> str:
    sec = max(0, int(sec or 0))
    return f"{sec // 60:02d}:{sec % 60:02d}"


# ── heavy tools (stubbed by evals) ────────────────────────────────────────────────────────────

def probe_duration(path: str) -> float:
    """Seconds, via ffprobe; 0.0 when it cannot be read."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=noprint_wrappers=1:nokey=1", path],
                           capture_output=True, text=True, timeout=60)
        return float((r.stdout or "0").strip() or 0)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"⚠️ ffprobe failed for {os.path.basename(path)}: {e}")
        return 0.0


_WHISPER = {}


def transcribe(path: str) -> list:
    """[{start, end, text}] via faster-whisper on the local GPU (CPU int8 when no CUDA).
    The model loads once per process. [] when whisper is missing or the file has no speech."""
    try:
        from faster_whisper import WhisperModel
        name = settings.WHISPER_MODEL
        for device, compute in _whisper_devices():
            try:
                if (name, device) not in _WHISPER:
                    logger.info(f"🎙️ loading whisper {name} on {device}")
                    _WHISPER[(name, device)] = WhisperModel(name, device=device, compute_type=compute)
                segments, _info = _WHISPER[(name, device)].transcribe(path, vad_filter=True, beam_size=5)
                return [{"start": float(s.start), "end": float(s.end), "text": s.text.strip()}
                        for s in list(segments) if s.text.strip()]
            except Exception as e:  # noqa: BLE001
                # ctranslate2 on Windows needs cublas64_12.dll / cudnn on the DLL path — torch's
                # own copies are not enough (5 Nov 2026: "Library cublas64_12.dll is not found").
                # The CPU lane is slower, never wrong.
                logger.warning(f"⚠️ whisper on {device} failed ({str(e)[:120]}) — "
                               + ("falling back to cpu" if device == "cuda" else "giving up"))
        return []
    except Exception as e:  # noqa: BLE001
        logger.error(f"❌ transcription failed for {os.path.basename(path)}: {e}")
        return []


def _whisper_devices() -> list:
    """[(device, compute_type)] to try in order: cuda (with the nvidia wheels' DLL dirs on the
    load path, the way torch does it) then cpu."""
    out = []
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() > 0:
            dll_dirs = []
            for pkg in ("cublas", "cudnn", "cuda_runtime"):
                try:
                    import importlib
                    mod = importlib.import_module(f"nvidia.{pkg}")
                    dll_dirs += [os.path.join(base, "bin") for base in mod.__path__]
                except Exception:  # noqa: BLE001
                    pass
            try:
                import torch
                dll_dirs.append(os.path.join(os.path.dirname(torch.__file__), "lib"))   # ships the same DLLs
            except Exception:  # noqa: BLE001
                pass
            for binp in dll_dirs:
                if os.path.isdir(binp) and hasattr(os, "add_dll_directory"):
                    os.add_dll_directory(binp)
                    os.environ["PATH"] = binp + os.pathsep + os.environ.get("PATH", "")
            out.append(("cuda", "int8_float16"))
    except Exception:  # noqa: BLE001
        pass
    out.append(("cpu", "int8"))
    return out


def keyframes(path: str, every_s: float, cap: int) -> list:
    """[(seconds, png_bytes)] — one frame every `every_s` seconds, at most `cap` frames, via
    ffmpeg. Fixed interval on purpose: deterministic, so the same video gives the same chunks."""
    tmp = tempfile.mkdtemp(prefix="olympus_frames_")
    try:
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf", f"fps=1/{every_s}",
                            "-frames:v", str(cap), os.path.join(tmp, "f%04d.png")],
                           capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            logger.error(f"❌ ffmpeg keyframes failed: {r.stderr[:200]}")
            return []
        out = []
        for i, name in enumerate(sorted(os.listdir(tmp))):
            with open(os.path.join(tmp, name), "rb") as fh:
                out.append((i * every_s, fh.read()))
        return out
    except Exception as e:  # noqa: BLE001
        logger.error(f"❌ keyframes failed for {os.path.basename(path)}: {e}")
        return []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── extraction ────────────────────────────────────────────────────────────────────────────────

def _transcript_lines(segments: list) -> list:
    return [f"[{_fmt(s['start'])}–{_fmt(s['end'])}] {s['text']}" for s in segments]


def extract(kind: str, data: bytes, filename: str) -> dict:
    """{"text", "model", "duration_s", "segments", "frames"} — text is "" when nothing could be read."""
    from core.vlm_client import describe_image
    if kind == "image":
        return {"text": describe_image(data), "model": f"vlm:{settings.VLM_MODEL}",
                "duration_s": 0.0, "segments": 0, "frames": 0}
    suffix = os.path.splitext(filename or "")[1] or (".mp4" if kind == "video" else ".wav")
    fd, path = tempfile.mkstemp(prefix="olympus_media_", suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        duration = probe_duration(path)
        segments = transcribe(path)
        lines = _transcript_lines(segments)
        frames = []
        if kind == "video":
            every = max(float(settings.MEDIA_KEYFRAME_S),
                        duration / settings.MEDIA_MAX_KEYFRAMES if duration else 0)
            for ts, png in keyframes(path, every, settings.MEDIA_MAX_KEYFRAMES):
                seen = describe_image(png, FRAME_PROMPT.format(ts=_fmt(ts)))
                if seen:
                    frames.append((ts, seen))
        # one timeline: transcript lines and frame descriptions in time order
        timeline = [(s["start"], f"[{_fmt(s['start'])}–{_fmt(s['end'])}] 🗣️ {s['text']}") for s in segments]
        timeline += [(ts, f"[{_fmt(ts)}] 🖼️ frame:\n{seen}") for ts, seen in frames]
        timeline.sort(key=lambda t: t[0])
        model = f"whisper:{settings.WHISPER_MODEL}" + (f" + vlm:{settings.VLM_MODEL}" if kind == "video" else "")
        return {"text": "\n".join(t for _, t in timeline) if kind == "video" else "\n".join(lines),
                "model": model, "duration_s": duration, "segments": len(segments), "frames": len(frames)}
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# ── the KB copies: Neo4j Asset node + Postgres kb_assets ──────────────────────────────────────

_PG_DDL = """CREATE TABLE IF NOT EXISTS kb_assets (
    id text PRIMARY KEY, issue_key text, project text, kind text, filename text, mime text,
    uri text, bytes bigint, duration_s real, model text, extracted_at timestamptz,
    text text, updated_at timestamptz)"""


def cached_text(asset_id: str, model: str):
    """The text an earlier sync extracted from this exact file with this exact model, or None."""
    try:
        from core.tools.neo4j_ops import get_neo4j_driver
        d = get_neo4j_driver()
        try:
            with d.session() as s:
                rec = s.run("MATCH (a:Asset {id: $id}) RETURN a.model AS model, a.text AS text",
                            id=asset_id).single()
        finally:
            d.close()
        if rec and rec["model"] == model and rec["text"]:
            return rec["text"]
    except Exception as e:  # noqa: BLE001
        logger.warning(f"⚠️ asset cache lookup failed ({str(e)[:120]}) — extracting again")
    return None


def store_asset(rec: dict) -> None:
    """Both copies, best-effort: the graph (Asset node linked to the Ticket) and the table."""
    for copy in (_neo4j_set, _pg_upsert):
        try:
            copy(rec)
        except Exception as e:  # noqa: BLE001 — the chunk is already in the KB; this is provenance
            logger.warning(f"⚠️ asset {rec.get('filename')}: {copy.__name__} failed: {str(e)[:160]}")


def _neo4j_set(rec: dict) -> None:
    from core.card_keys import require_card_key
    from core.tools.neo4j_ops import get_neo4j_driver
    require_card_key(rec.get("issue_key"), "an Asset")   # MERGE below would create the Ticket
    d = get_neo4j_driver()
    try:
        with d.session() as s:
            s.run("MERGE (a:Asset {id: $id}) SET a.kind = $kind, a.filename = $filename, a.mime = $mime, "
                  "a.uri = $uri, a.bytes = $bytes, a.duration_s = $duration_s, a.model = $model, "
                  "a.extracted_at = $extracted_at, a.text = $text, a.issue_key = $issue_key "
                  "WITH a MERGE (t:Ticket {id: $issue_key}) MERGE (a)-[:ATTACHED_TO]->(t)", **rec)
    finally:
        d.close()


def _pg_upsert(rec: dict) -> None:
    from sqlalchemy import create_engine, text
    eng = create_engine(settings.DATABASE_URI)
    with eng.begin() as c:
        c.execute(text(_PG_DDL))
        c.execute(text("""INSERT INTO kb_assets (id, issue_key, project, kind, filename, mime, uri, bytes,
                duration_s, model, extracted_at, text, updated_at)
            VALUES (:id, :issue_key, :project, :kind, :filename, :mime, :uri, :bytes, :duration_s,
                    :model, :extracted_at, :text, now())
            ON CONFLICT (id) DO UPDATE SET issue_key = EXCLUDED.issue_key, model = EXCLUDED.model,
                extracted_at = EXCLUDED.extracted_at, text = EXCLUDED.text, updated_at = now()"""),
                  dict(rec, project=str(rec.get("issue_key", "")).split("-")[0]))


# ── the pipeline entry ────────────────────────────────────────────────────────────────────────

def media_chunks(issue_key: str, attachments: list) -> tuple:
    """attachments = [{filename, content, mime, attachment_url}] (any kind) →
    ([(label, text)], [warnings]). Each attachment: sha256 → cached text or extraction → chunk
    + Asset record. Audio/video chunks are split per MEDIA_CHUNK_S window so a hit lands on a
    moment; every chunk's Reference carries `#t=<seconds>`."""
    chunks, warnings = [], []
    for att in attachments or []:
        kind = kind_of(att.get("mime")) or att.get("kind")
        if kind not in KINDS:
            continue
        data, fn = att.get("content") or b"", att.get("filename", "unnamed")
        asset_id = sha256(data)
        try:
            model = (f"vlm:{settings.VLM_MODEL}" if kind == "image" else
                     f"whisper:{settings.WHISPER_MODEL}" + (f" + vlm:{settings.VLM_MODEL}" if kind == "video" else ""))
            text = cached_text(asset_id, model)
            if text is None:
                logger.info(f"{'🖼️' if kind == 'image' else '🎬' if kind == 'video' else '🎙️'} reading {fn} ({kind}, {len(data)} bytes)")
                res = extract(kind, data, fn)
                text = res["text"]
                meta = res
            else:
                meta = {"duration_s": 0.0, "segments": 0, "frames": 0, "model": model, "cached": True}
            if not text:
                warnings.append(f"อ่าน{'รูป' if kind == 'image' else 'ไฟล์'} {fn} ไม่สำเร็จ ({kind}) — ไฟล์นี้ไม่เข้า KB")
                continue
            url = att.get("attachment_url", "")
            for label, body in _split(kind, fn, text, url):
                chunks.append((label, body))
            store_asset({"id": asset_id, "issue_key": issue_key, "kind": kind, "filename": fn,
                         "mime": att.get("mime", ""), "uri": url, "bytes": len(data),
                         "duration_s": float(meta.get("duration_s") or 0), "model": model,
                         "extracted_at": datetime.now().isoformat(timespec="seconds"), "text": text})
        except Exception as e:  # noqa: BLE001
            logger.error(f"❌ media {fn} failed (sync continues): {e}")
            warnings.append(f"ไฟล์แนบ {fn} พังระหว่างสกัด ({type(e).__name__}) — ไม่เข้า KB")
    return chunks, warnings


def _split(kind: str, fn: str, text: str, url: str) -> list:
    """Image = one chunk (as before). Audio/video = one chunk per MEDIA_CHUNK_S of timeline."""
    if kind == "image":
        return [(f"image {fn}", f"UI CONTRACT จากรูปแนบ \"{fn}\" (สกัดด้วย VLM):\n{text}\n🔗 Reference: {url}")]
    window = float(settings.MEDIA_CHUNK_S)
    buckets = {}
    last = 0.0
    for line in text.splitlines():
        ts = _line_ts(line)
        if ts is None:
            ts = last            # a continuation line (a frame's bullets) belongs to its stamp
        last = ts
        buckets.setdefault(int(ts // window), []).append(line)
    out = []
    head = "TRANSCRIPT" if kind == "audio" else "VIDEO TIMELINE (transcript + keyframes)"
    for b in sorted(buckets):
        start = b * window
        span = f"{_fmt(start)}–{_fmt(start + window)}"
        out.append((f"{kind} {fn} {span}",
                    f"{head} จากไฟล์แนบ \"{fn}\" ช่วง {span}:\n" + "\n".join(buckets[b])
                    + f"\n🔗 Reference: {url}#t={int(start)}"))
    return out


def _line_ts(line: str):
    """Seconds from a leading [mm:ss…] stamp, or None."""
    import re
    m = re.match(r"\[(\d+):(\d+)", line)
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None
