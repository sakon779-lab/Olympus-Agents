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


# 0.8 since the provider became hosted: num_ctx is no longer a KV-cache allocation we have to
# leave room inside (that was the RunPod 32B constraint), it is purely OUR trimming budget, so the
# reserve only has to cover the reply itself.
CTX_RATIO = 0.8
# MEASURED against DeepSeek's tokenizer on this project's own content, 2026-08-01, rather than
# guessed: Thai contract prose 3.61, Python source 3.59, CSV (Thai+English mix) 2.85 chars/token.
# Thai tokenizes about as well as code here — the old "Thai ~2-3" note was wrong.
#
# The constant must be the LOWEST of those, not the average. It converts a token budget into a
# CHARACTER budget, so overestimating it lets more characters through, which means MORE tokens
# than intended — it overshoots the budget, it does not trim early. At 3.5 a CSV-heavy history
# would carry ~23% more tokens than the budget says. 3.0 stays at or under the intent for every
# content type measured; re-measure if the model or the tokenizer changes.
CHARS_PER_TOKEN = 3.0


def ctx_budget_chars(agent_name: str) -> int:
    """งบ chars ของ history ต่อ agent = num_ctx (per-agent .env override ได้) × CTX_RATIO × 3.5.

    128k ctx → ~358k chars ≈ 100k tokens of history. The old default was 32k ctx (~78k chars,
    ~22k tokens) — sized for a self-hosted 32B on RunPod, where a bigger window blew up the KV
    cache. That model is gone; DeepSeek v4-flash serves a 1M-token window, so 32k was spending
    3% of what was available and paying for it in RE-READS: PLRS-48's Hephaestus read
    src/web/pages.py eight times because it kept falling out of the budget, and spent 65 of its
    75 steps reading. A re-read is a fresh, fully-billed turn; a longer prefix is mostly a CACHE
    HIT (85-91% for Hephaestus/Prometheus today). Bigger is both cheaper and more likely to
    finish.

    Trimming still exists, and still matters: exceeding the REAL window makes the server drop the
    HEAD of the context — system prompt and task go first, so the model forgets the rules while
    answering confidently.
    """
    try:
        from core.config import settings
        num_ctx = settings.get_llm_config(agent_name)["num_ctx"]
    except Exception:
        num_ctx = 128000
    return int(num_ctx * CTX_RATIO * CHARS_PER_TOKEN)


def _total_chars(history: list) -> int:
    return sum(len(str(m.get("content", ""))) for m in history)


def compact_history(history: list, keep_recent_pairs: int = 6, head: int = 2,
                    min_pairs_to_compact: int = 10, agent: str = None) -> list:
    """คืน history ใหม่: [head เต็ม] + [digest ของช่วงกลาง] + [keep_recent_pairs คู่ล่าสุดเต็ม].

    - head: จำนวน message แรกที่เก็บ verbatim (system prompt + task)
    - ไม่ถึง min_pairs_to_compact คู่ → คืนของเดิม (run สั้นไม่ต้องยุ่ง) — **เว้นแต่**ขนาดทะลุ
      งบ 0.7×num_ctx ของ agent (ส่ง agent= มาด้วยถึงจะรู้งบ): ไฟล์ยักษ์ไม่กี่ step ก็ท่วม ctx ได้
      โดยไม่แตะเกณฑ์จำนวนคู่เลย
    - ถ้า compact ปกติแล้วยังเกินงบ → ลด keep_recent_pairs ลงเป็นขั้น (6→4→2) จนกว่าจะเข้า
    - เรียกซ้ำได้ทุก step: digest เดิมจะถูกรวมเข้า digest ใหม่ (ข้อความขึ้นต้นด้วย marker)
    """
    budget = ctx_budget_chars(agent) if agent else None
    if budget:
        # SIZE IS THE ONLY REASON TO COMPACT. The step-count path below used to run
        # unconditionally, so a run over 10 pairs was trimmed even at 50% of budget — with a
        # 1M-token window that threw away context we had already paid for and had room to
        # keep, and every dropped file came straight back as a re-read (PLRS-83/85 spent whole
        # rounds re-reading pages.py). Under budget = keep everything.
        if _total_chars(history) <= budget:
            return history
        # Over budget: relax the pair threshold and squeeze harder in steps until it fits.
        for keep in (keep_recent_pairs, 4, 2):
            out = _compact(history, keep, head, min_pairs_to_compact=1)
            if _total_chars(out) <= budget or keep == 2:
                return out
    # No agent given (so no budget): fall back to the pair-count heuristic.
    return _compact(history, keep_recent_pairs, head, min_pairs_to_compact)


def _compact(history: list, keep_recent_pairs: int, head: int,
             min_pairs_to_compact: int) -> list:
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
            "\n[END compacted — older details were dropped to keep context small. Re-read a file "
            "ONLY if you are about to edit one whose content is no longer above; a repeated read "
            "is answered from cache and counts against this round. Do NOT retry an approach a "
            "compacted step already shows failing.]"),
    }
    return history[:head] + [digest] + recent
