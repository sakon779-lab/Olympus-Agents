"""ถามโมเดลของแต่ละ agent หนึ่งคำถาม แล้วดูว่า loop ของเราอ่านคำตอบออกหรือไม่

ทำไมต้องมี (SOB2-29, 20 ต.ค. 2026): `HEPHAESTUS_MODEL` ถูกสลับเป็น `deepseek-reasoner`
ซึ่งเป็นโมเดลที่เรียกเครื่องมือเป็นของตัวเอง มันจึงตอบด้วยรูปแบบ tool-call ของ DeepSeek
แทน action JSON ที่ `core.parser.extract_all_jsons` อ่าน ผลคือรอบนั้นได้ action ที่อ่านออก
2 ครั้งจากทั้งหมด แล้วถูกด่านกันวนตัดรอบทิ้ง — เสียเวลาและเงินไปหนึ่งรอบเต็ม
กว่าจะรู้ว่าปัญหาอยู่ที่ไฟล์ config ไม่ใช่ที่โค้ด

ด่านนี้ตอบคำถามเดียว: **"loop อ่านคำตอบของโมเดลตัวนี้ออกมั้ย"** ไม่ได้ตัดสินว่าโมเดลเก่งแค่ไหน
ใช้ก่อนเปลี่ยนโมเดลของ agent ใดก็ตาม และหลังเปลี่ยนทุกครั้ง

⚠️⚠️ ข้อจำกัดที่ต้องรู้ก่อนเชื่อผลสีเขียว — วัดแล้ว ไม่ใช่การคาดเดา ⚠️⚠️
ด่านนี้ **ยังจำลองความพังของ SOB2-29 ไม่ได้** ลองมาสองรอบแล้วเขียวทั้งสองรอบ:
  รอบ 1  prompt ย่อ ~400 ตัวอักษร เทิร์นเดียว      -> reasoner ตอบ action JSON ถูกต้อง
  รอบ 2  prompt จริง 43,450 ตัวอักษร สองเทิร์น     -> reasoner ตอบ action JSON ถูกต้องทั้งคู่
ทั้งที่ `HEPHAESTUS_MODEL=deepseek-reasoner` ตัวเดียวกันนี้ทำรอบงานจริงพังมาแล้ว

⇒ **สีเขียวจากด่านนี้ไม่ใช่หลักฐานว่าโมเดลนั้นใช้ได้กับงานจริง** มันพิสูจน์ได้แค่ว่าโมเดล
ไม่ได้พูดคนละภาษาแบบสิ้นเชิง (ตอบ action JSON ไม่เป็นเลย) ซึ่งเป็นความพังแบบหยาบที่สุด
สีแดงเชื่อได้ สีเขียวเชื่อได้แค่ครึ่งเดียว

ตัวแปรที่ยังไม่ถูกจำลอง และน่าจะเป็นตัวจริง: ประวัติสนทนายาวหลายสิบเทิร์นพร้อมผลลัพธ์
เครื่องมือจริง · งานที่ต้องวางแผนหลายขั้น · ขนาด context ที่โตขึ้นเรื่อยๆ
ถ้าจะทำให้ด่านนี้เชื่อได้จริง ต้อง replay บทสนทนาจริงจาก log ของรอบที่พัง ไม่ใช่สร้างใหม่

    python -m tools.check_agent_protocol                 # ตรวจทุก agent
    python -m tools.check_agent_protocol Hephaestus      # ตรวจตัวเดียว

exit 0 = ทุกตัวที่ตรวจพูดภาษาเดียวกับ loop · exit 1 = มีตัวที่ไม่
"""
import re
import sys

import core.network_fix  # noqa: F401  — ต้อง import ก่อนยิง HTTP
from core.config import settings
from core.parser import extract_all_jsons

AGENTS = ["Prometheus", "Themis", "Apollo", "Athena", "Hephaestus", "Artemis", "Hermes"]

# prompt สำรอง ใช้เฉพาะ agent ที่ import ตัวจริงไม่ได้
FALLBACK_SYSTEM = (
    "You drive a tool loop. Reply with EXACTLY ONE JSON object and nothing else — no prose, "
    "no markdown fence, no function-call syntax of your own.\n"
    'Shape: {"action": "<tool name>", "args": {...}}\n'
    "Available tools:\n"
    '  read_file(file_path)      — read a file\n'
    '  task_complete(summary)    — finish\n'
)
USER = "Read the file README.md. Emit the one action that does it."


def _real_system_prompt(agent: str):
    """ดึง SYSTEM_PROMPT ตัวจริงของ agent — ต้องใช้ตัวจริงเท่านั้น ไม่งั้นด่านนี้ไร้ความหมาย

    วัดเมื่อ 20 ต.ค. 2026: prompt ย่อ ~400 ตัวอักษร ทำให้ deepseek-reasoner ตอบ action JSON
    สวยงาม ทั้งที่ prompt จริงของ Hephaestus (43,450 ตัวอักษร พร้อมรายการ tool signature เต็ม)
    ทำให้โมเดลตัวเดียวกันสลับไปใช้รูปแบบ tool-call ของตัวเองจนรอบนั้นพัง
    ⇒ ด่านที่ทดสอบด้วย prompt ย่อ จะเขียวในกรณีที่ของจริงพัง ซึ่งแย่กว่าไม่มีด่าน
    """
    settings.CURRENT_AGENT_NAME = agent  # ต้องตั้งก่อน import เหมือนที่ runner ทำ
    try:
        import importlib
        mod = importlib.import_module(f"agents.{agent.lower()}.agent")
        p = getattr(mod, "SYSTEM_PROMPT", None)
        return (p, len(p)) if isinstance(p, str) and p.strip() else (None, 0)
    except Exception:
        return None, 0

# ร่องรอยว่าโมเดลใช้รูปแบบเรียกเครื่องมือของตัวเองแทน — ใช้เป็น "คำใบ้" ตอนรายงานเท่านั้น
# ตัวตัดสินจริงคือ extract_all_jsons อ่านออกหรือไม่ ไม่ใช่รายการนี้ (รายการนี้ไม่มีวันครบ)
_NATIVE_CALL_HINTS = [
    ("DSML", "รูปแบบ tool-call ของ DeepSeek"),
    ("<tool_call", "รูปแบบ tool_call ของ Qwen/Hermes"),
    ("<function_call", "รูปแบบ function_call"),
    ("<|python_tag|>", "รูปแบบ python_tag ของ Llama"),
    ("<invoke", "รูปแบบ invoke"),
]


def check(agent: str) -> tuple:
    """คืน (ok, model, รายละเอียด)"""
    from core.llm_client import query_qwen
    cfg = settings.get_llm_config(agent)
    model = cfg.get("model") or "(ดีฟอลต์)"
    system, size = _real_system_prompt(agent)
    how = f"prompt จริง {size:,} ตัวอักษร" if system else "prompt สำรอง (import ตัวจริงไม่ได้)"
    if not system:
        system = FALLBACK_SYSTEM
    # ⚠️ ต้องเดินหลายเทิร์น — เทิร์นเดียวไม่พอ
    # วัด 20 ต.ค. 2026: deepseek-reasoner ตอบ action JSON ถูกต้องที่เทิร์นแรกแม้ใช้ prompt จริง
    # 43,450 ตัวอักษร แต่ของจริงพังที่เทิร์นที่สอง หลังมีผลลัพธ์ของเครื่องมืออยู่ในบทสนทนาแล้ว
    # (รอบที่พัง git_setup_workspace ผ่านไปสองครั้งก่อน แล้วจึงเริ่มพ่น DSML)
    # ด่านที่ทดสอบเทิร์นเดียวจึงเขียวบน config ที่พังจริง — พิสูจน์มาแล้วกับตัวเอง
    history = [{"role": "system", "content": system},
               {"role": "user", "content": USER}]
    FAKE_RESULT = ("Tool result (read_file): '# README\\nproject bootstrap'. "
                   "Now emit the next single action: finish the task.")
    for turn in (1, 2):
        try:
            raw = query_qwen(history, agent=agent, temperature=0.0, think=False)
        except Exception as e:
            return False, model, f"เทิร์น {turn}: เรียกโมเดลไม่สำเร็จ: {str(e)[:110]}"

        text = raw if isinstance(raw, str) else str(raw)
        if text.strip().lower().startswith("error"):
            return False, model, f"เทิร์น {turn}: transport error: {text[:110]}"

        named = [a for a in extract_all_jsons(text)
                 if isinstance(a, dict) and a.get("action")]
        if not named:
            hint = ""
            for marker, what in _NATIVE_CALL_HINTS:
                if marker in text:
                    hint = (f" — เจอ {marker!r} ({what}) "
                            f"โมเดลนี้เรียกเครื่องมือด้วยรูปแบบของตัวเอง")
                    break
            return False, model, (f"{how} · **เทิร์น {turn}** ไม่มี action JSON ที่อ่านออก{hint} "
                                  f"· ต้นคำตอบ: {text.strip()[:100]!r}")
        if turn == 1:
            history += [{"role": "assistant", "content": text},
                        {"role": "user", "content": FAKE_RESULT}]
            first = named[0].get("action")

    return True, model, f"{how} · เทิร์น 1-2 อ่านออกทั้งคู่ (เทิร์นแรก: {first})"


def main() -> int:
    targets = sys.argv[1:] or AGENTS
    bad = []
    print("ถามโมเดลของแต่ละ agent หนึ่งคำถาม แล้วดูว่า loop อ่านคำตอบออกมั้ย\n")
    for a in targets:
        ok, model, detail = check(a)
        print(f"  {'✅' if ok else '❌'} {a:<12} {model:<24} {detail}")
        if not ok:
            bad.append(a)
    print()
    if bad:
        print(f"❌ {len(bad)} agent พูดคนละภาษากับ loop: {', '.join(bad)}")
        print("   แก้ที่ .env (<AGENT>_MODEL) แล้วรันซ้ำ — อย่าเพิ่งยิงงานจริงจนกว่าจะเขียว")
        return 1
    print(f"✅ ทั้ง {len(targets)} ตัวตอบเป็น action JSON ที่ loop อ่านออก")
    return 0


if __name__ == "__main__":
    from core.utils import force_utf8_output
    force_utf8_output()
    sys.exit(main())
