# -*- coding: utf-8 -*-
"""บันทึกบทสนทนาเต็มของทุก LLM call ลง JSONL เพื่อให้รอบที่พังเล่นซ้ำได้

**ทำไมต้องมี (31 ต.ค. 2026)** `tools/check_agent_protocol.py` เขียนไว้เองว่ามันจำลองความพัง
ของ SOB2-29 ไม่ได้ และบอกทางแก้ว่า "ต้อง replay บทสนทนาจริงจาก log ของรอบที่พัง" ·
พอไปทำจริง (`experiments/protocol_ab/`) ก็ชนกำแพง: log ที่มีคือ stdout ของ DualLogger ซึ่ง
**ตัดผลเครื่องมือทิ้ง 73%** (วัดได้ 3,399 จาก 4,671) ประวัติที่ประกอบกลับได้จึงสั้นกว่าของจริง
ในมิติที่เป็นผู้ต้องสงสัยหลักพอดี — ขนาด context — ผลคือ replay ไม่เคยทำให้โมเดลไปถึงจุดที่พัง
และ SOB2-29 ยังจำลองไม่ได้จนถึงวันนี้

ไฟล์นี้ปิดช่องนั้นที่ต้นทาง: บันทึก `messages` ที่ส่งออกไปจริง **ครบทุกตัวอักษร** พร้อมคำตอบ
ที่ได้กลับมา ⇒ รอบที่พังครั้งหน้าเล่นซ้ำได้แบบไบต์ต่อไบต์ ไม่ต้องเดาจาก log ที่ถูกตัด

**ที่เดียวที่บันทึก** — ห่อ `query_qwen` ชั้นเดียว จึงครอบทุก provider ทุก agent และทุกเส้น
return รวมเส้นที่คืน `"Error: ..."` ด้วย (ซึ่งสำคัญ เพราะข้อความ error คือสิ่งที่ loop เห็นจริง)
ถ้าไปแทรกตามจุด return ในตัว query_qwen มันมี 5 เส้น แล้วเส้นที่หกจะไม่ตาม
ดู [[feedback-second-list-drift]]

**ขนาด** system prompt ของ Hephaestus ยาว 43,450 ตัวอักษร และหนึ่งรอบมี ~50 เทิร์น การเขียน
prompt ซ้ำทุกบรรทัดคือ 2MB ของสำเนาเดียวกัน จึงเก็บ prompt ที่ซ้ำไว้ใน header บรรทัดแรก แล้ว
อ้างด้วย sha ในบรรทัดถัดๆ ไป — replay ได้เหมือนเดิมเป๊ะ (ดู `expand()`)

**ความลับ** ผลเครื่องมือจาก git_ops ถูก `_redact()` มาแล้วก่อนถึง LLM แต่ไฟล์นี้ redact ซ้ำ
อีกชั้นด้วยตัวเดียวกัน ไม่เขียน redactor ใบที่สอง เพราะไฟล์นี้เขียนของลงดิสก์ถาวร

ปิดด้วย `RECORD_HISTORY=0` · เปลี่ยนที่เก็บด้วย `HISTORY_DIR` · เพดานต่อไฟล์ `HISTORY_MAX_MB`
"""
import hashlib
import json
import os
import threading
import time

from core.config import settings

_LOCK = threading.Lock()
_STATE = {}            # agent -> {"path", "n", "seen": {sha: True}, "bytes"}
_DEFAULT_MAX_MB = 200


def _enabled():
    return str(os.getenv("RECORD_HISTORY", "1")).strip().lower() not in ("0", "false", "no", "")


def _history_dir():
    d = os.getenv("HISTORY_DIR")
    if d:
        return d
    # วางข้างๆ logs/ ของ checkout หลัก — ใช้โฟลเดอร์ของ ENV_FILE เป็นตัวบอกว่า checkout หลัก
    # อยู่ไหน (ตัวนั้น resolve เรื่อง worktree ไว้แล้ว) ไม่เขียนวิธีหาใบที่สอง
    from core.config import ENV_FILE
    return os.path.join(os.path.dirname(ENV_FILE), "logs", "history")


def _max_bytes():
    try:
        return float(os.getenv("HISTORY_MAX_MB", _DEFAULT_MAX_MB)) * 1024 * 1024
    except (TypeError, ValueError):
        return _DEFAULT_MAX_MB * 1024 * 1024


def _redact(text):
    """ใช้ตัวเดียวกับที่ git_ops ใช้ ไม่เขียนรายการความลับใบที่สอง"""
    try:
        from core.tools.git_ops import _redact as g
        return g(text)
    except Exception:
        token = getattr(settings, "GITHUB_TOKEN", "")
        return text.replace(token, "***") if (token and text) else text


def _sha(text):
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def _slug(s):
    return "".join(c if (c.isalnum() or c in "-_") else "_" for c in str(s))[:48]


def _open_for(agent, job_id):
    """สถานะไฟล์ของ agent ตัวนี้ในโปรเซสนี้ — หนึ่งรอบงาน หนึ่งไฟล์"""
    key = "%s|%s" % (agent, job_id or "")
    st = _STATE.get(key)
    if st:
        return st
    d = _history_dir()
    os.makedirs(d, exist_ok=True)
    name = "%s_%s_%s.jsonl" % (_slug(agent or "unknown"),
                               _slug(job_id or "nojob"),
                               time.strftime("%Y%m%d-%H%M%S"))
    st = {"path": os.path.join(d, name), "n": 0, "seen": set(), "bytes": 0, "capped": False}
    _STATE[key] = st
    return st


def _write(st, obj):
    line = json.dumps(obj, ensure_ascii=False) + "\n"
    enc = line.encode("utf-8")
    if st["bytes"] + len(enc) > _max_bytes():
        if not st["capped"]:
            st["capped"] = True
            with open(st["path"], "a", encoding="utf-8") as f:
                f.write(json.dumps({"kind": "capped", "note":
                                    "ถึงเพดาน HISTORY_MAX_MB แล้ว หยุดบันทึกรอบนี้"},
                                   ensure_ascii=False) + "\n")
        return
    with open(st["path"], "a", encoding="utf-8") as f:
        f.write(line)
    st["bytes"] += len(enc)


def record_call(messages, response, agent=None, model=None, usage=None, meta=None):
    """บันทึกหนึ่ง LLM call — ห้าม raise ออกไปรบกวนการทำงานของ agent ไม่ว่าเกิดอะไร"""
    if not _enabled():
        return None
    try:
        with _LOCK:
            agent = agent or getattr(settings, "CURRENT_AGENT_NAME", None) or "unknown"
            job_id = (meta or {}).get("job_id") or os.getenv("OLYMPUS_JOB_ID") or ""
            st = _open_for(agent, job_id)
            if st["capped"]:
                return st["path"]
            if st["n"] == 0:
                _write(st, {"kind": "meta", "agent": agent, "model": model,
                            "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
                            "job_id": job_id, "pid": os.getpid(),
                            "note": "บรรทัด kind=call เก็บ messages ครบทุกตัวอักษร ยกเว้นข้อความ "
                                    "ที่ซ้ำกับบรรทัดก่อนซึ่งถูกแทนด้วย {role, ref: sha} — "
                                    "ใช้ expand() คืนรูปเดิมก่อน replay"})
            out = []
            for m in (messages or []):
                content = m.get("content")
                if not isinstance(content, str):
                    out.append(m)
                    continue
                content = _redact(content)
                if len(content) <= 2000:
                    out.append({"role": m.get("role"), "content": content})
                    continue
                h = _sha(content)
                if h not in st["seen"]:
                    st["seen"].add(h)
                    _write(st, {"kind": "blob", "sha": h, "content": content})
                # อ้าง blob ทุกครั้ง รวมครั้งแรก — ถ้าครั้งแรกเขียนทั้ง blob และเนื้อ inline
                # ด้วย เท่ากับเขียนของเดิมสองรอบ ซึ่งทำให้การ dedup แทบไม่ได้อะไรเลย
                out.append({"role": m.get("role"), "ref": h})
            st["n"] += 1
            _write(st, {"kind": "call", "n": st["n"], "messages": out,
                        "response": _redact(response if isinstance(response, str) else ""),
                        "usage": usage, "meta": meta})
            return st["path"]
    except Exception:
        return None            # การบันทึกพังต้องไม่ทำให้รอบงานพัง


def recording(agent):
    """True เมื่อโปรเซสนี้บันทึก LLM call ของ agent ตัวนี้ไปแล้วอย่างน้อยหนึ่งครั้ง — core/lessons และ
    core/worked ใช้ตัดสินว่ารอบนี้เป็นรอบจริง (มีบทสนทนาให้ตามกลับไปดู) หรือเป็น eval ที่ใส่โมเดลปลอม
    ชื่อ agent เทียบแบบไม่สนตัวพิมพ์: loop เรียกตัวเองว่า "athena" ส่วนที่นี่เก็บ "Athena" """
    a = str(agent or "").strip().lower() + "|"
    with _LOCK:
        return any(k.lower().startswith(a) and st.get("n") for k, st in _STATE.items())


def load(path):
    """อ่านไฟล์ที่บันทึกไว้ -> (meta, [call]) โดย call["messages"] ถูกคืนรูปเต็มแล้ว"""
    meta, blobs, calls = {}, {}, []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue           # บรรทัดที่เขียนไม่จบ (โปรเซสถูกฆ่ากลางทาง) ข้ามไป
            k = o.get("kind")
            if k == "meta":
                meta = o
            elif k == "blob":
                blobs[o["sha"]] = o["content"]
            elif k == "call":
                o["messages"] = expand(o.get("messages") or [], blobs)
                calls.append(o)
    return meta, calls


def expand(messages, blobs):
    """คืนรูป {role, ref} กลับเป็น {role, content} — ต้องเรียกก่อน replay ทุกครั้ง"""
    out = []
    for m in messages:
        if "ref" in m:
            out.append({"role": m.get("role"), "content": blobs.get(m["ref"], "")})
        else:
            out.append(m)
    return out
