"""ReAct history compaction — งาน "C" ของ pilot.

ทุก step agent จะ resend history ทั้งก้อน: ไฟล์เต็มทุกเวอร์ชัน + ผลเทสทุกรอบ → input บวมชน
num_ctx (Hephaestus 870k tokens/card; Artemis 31k/call ที่ step 21) แล้วหัว context โดนตัดเงียบๆ
— โมเดล "ลืม" error เก่าและวนแก้ผิดซ้ำ.

วิธี: บีบช่วงกลางของ history เป็น digest เดียวแบบ DETERMINISTIC (ไม่ใช้ LLM สรุป — ถูก, เร็ว,
ทำซ้ำได้): เก็บ head (system + task) เต็ม, เก็บ N คู่ล่าสุดเต็ม, ช่วงกลางเหลือบรรทัดละ step
(action + ผลบรรทัดแรก + error ถ้ามี) — ทำหน้าที่เป็น "progress memory" กันลืมไปในตัว.
"""
import re

_ACTION_RE = re.compile(r'"action"\s*:\s*"([a-z_]+)"')
# ผลลัพธ์ที่ต้องเก็บเสียงดังใน digest — คือสิ่งที่โมเดลห้ามลืม
_LOUD_RE = re.compile(r"(❌|⛔|REJECTED|FAILED|Error|error:|violates|Traceback|not found|"
                      r"\d+ failed|Tests Passed)", re.IGNORECASE)


def _digest_line(step_no: int, assistant_msg: str, result_msg: str) -> str:
    m = _ACTION_RE.search(assistant_msg or "")
    action = m.group(1) if m else (assistant_msg or "").strip()[:40]
    result = ""
    for line in (result_msg or "").strip().splitlines():
        line = line.strip()
        if not line:
            continue
        if _LOUD_RE.search(line):
            result = line[:200]
            break
        if not result:
            result = line[:120]
    return f"  step {step_no}: {action} → {result}" if result else f"  step {step_no}: {action}"


def compact_history(history: list, keep_recent_pairs: int = 6, head: int = 2,
                    min_pairs_to_compact: int = 10) -> list:
    """คืน history ใหม่: [head เต็ม] + [digest ของช่วงกลาง] + [keep_recent_pairs คู่ล่าสุดเต็ม].

    - head: จำนวน message แรกที่เก็บ verbatim (system prompt + task)
    - ไม่ถึง min_pairs_to_compact คู่ → คืนของเดิม (run สั้นไม่ต้องยุ่ง)
    - เรียกซ้ำได้ทุก step: digest เดิมจะถูกรวมเข้า digest ใหม่ (ข้อความขึ้นต้นด้วย marker)
    """
    MARKER = "[EARLIER STEPS — compacted]"
    body = history[head:]
    if len(body) <= max(keep_recent_pairs * 2, min_pairs_to_compact * 2):
        return history

    # ถ้ามี digest เดิมอยู่หัว body — แยกออกมาต่อยอด ไม่ digest ซ้อน digest
    prior_digest_lines = []
    if body and body[0]["role"] == "user" and str(body[0].get("content", "")).startswith(MARKER):
        prior = str(body[0]["content"]).splitlines()
        prior_digest_lines = [l for l in prior[1:] if l.startswith("  step ")]
        body = body[1:]
        if len(body) <= keep_recent_pairs * 2:
            return history

    old, recent = body[:-keep_recent_pairs * 2], body[-keep_recent_pairs * 2:]
    if not old:
        return history

    lines = list(prior_digest_lines)
    step_no = len(prior_digest_lines)
    i = 0
    while i < len(old):
        msg = old[i]
        if msg["role"] == "assistant":
            step_no += 1
            result = str(old[i + 1].get("content", "")) if i + 1 < len(old) and old[i + 1]["role"] == "user" else ""
            lines.append(_digest_line(step_no, str(msg.get("content", "")), result))
            i += 2
        else:
            # user message ที่ไม่มีคู่ (แทรก/feedback) — เก็บบรรทัดแรกไว้
            first = str(msg.get("content", "")).strip().splitlines()
            if first:
                lines.append(f"  note: {first[0][:160]}")
            i += 1

    digest = {
        "role": "user",
        "content": (
            f"{MARKER}\n" + "\n".join(lines) +
            "\n[END compacted — older details were dropped to keep context small. Do NOT assume you "
            "remember old file contents: read_file again before editing. Do NOT retry an approach a "
            "compacted step already shows failing.]"),
    }
    return history[:head] + [digest] + recent
