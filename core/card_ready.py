# -*- coding: utf-8 -*-
"""Is a card ready to be designed? Gate 0, before any token is spent (OLY-47, 15 Nov 2026).

After Augment's ticket quality gate (a card goes to the agent only when it can be built from):
Prometheus designs from whatever the card says, so a card that does not say how anyone will know
it is done gets a contract whose worked examples are the model's guesses, and a card that does not
say what it must not touch gets a contract that touches it. Both are cheaper to fix in the card,
by the person who knows, than in three agents' rounds.

No LLM. A card is read by MEANING SLOTS, each found by words a person writes in Thai or English
at the start of a line (a heading, a bold label, or a plain "Acceptance" line — ONODE's early
cards have no markdown headings at all, the section names are ordinary lines):

  what   — what is wanted (the body says enough: MIN_CHARS non-space characters)
  done   — how anyone will know it is done: acceptance / done when / worked examples / Given-When-Then
  scope  — what it does not touch: out of scope / must not change / "ห้ามเปลี่ยน" anywhere
  now    — a BUG card says what happens today (symptom, evidence, cause)

and a card that leaves an open question in its own text (TBD, ยังไม่รู้, …) is not ready either.

A team changes it without editing Olympus: `.olympus/project.json`
  "card_ready": {"requires": ["what", "done", "scope"], "words": {"done": ["…"]}, "min_chars": 150}
and the mode is the usual policy id `review.card_ready` (enforce | advisory | off).
"""
import re

MIN_CHARS = 150

# words that open a section of that meaning (matched at the start of a line, case-insensitive)
SECTION_WORDS = {
    "what": ["สิ่งที่ต้องทำ", "สิ่งที่ต้องการ", "ต้องการ", "ปัญหา", "อาการ", "เป้าหมาย", "user story",
             "ในฐานะ", "as a ", "wanted", "what to do", "required behaviour", "required behavior",
             "problem", "goal", "background", "context", "ที่มา"],
    "done": ["acceptance", "done when", "definition of done", "เสร็จเมื่อ", "เกณฑ์", "criteria",
             "worked example", "ตัวอย่าง", "examples", "given ", "ใครพิสูจน์อะไร", "proof", "edge case",
             "error contract", "error_contract", "expected", "ผลที่คาด", "ผลที่ต้องได้", "ต้องได้",
             "test", "เทส", "การทดสอบ", "ทดสอบ", "verify", "ตรวจรับ"],
    "scope": ["นอกขอบเขต", "out of scope", "non-goal", "not in scope", "ไม่รวม", "ต้องไม่เปลี่ยน",
              "must not change", "unchanged", "ไม่อยู่ในขอบเขต"],
    "now": ["อาการ", "ปัญหา", "problem", "ตอนนี้", "ปัจจุบัน", "สาเหตุ", "หลักฐาน", "ขั้นตอนทำซ้ำ", "actual", "currently",
            "observed", "symptom", "steps to reproduce", "reproduce", "evidence", "cause", "today"],
}
# phrases that state the slot wherever they appear in the text
ANYWHERE_WORDS = {
    "scope": ["out of scope", "นอกขอบเขต", "ห้ามเปลี่ยน", "ห้ามแตะ", "ไม่แตะ", "ไม่เปลี่ยน",
              "must not change", "do not change", "does not change", "never change", "เหมือนเดิม",
              "unchanged"],
    "now": ["ตอนนี้", "ปัจจุบัน", "currently", "today", "returns 500", "ตอบ 500"],
}
OPEN_QUESTION = re.compile(r"(?<![A-Za-z])(TBD|TBC|to be decided|to be confirmed|\?\?\?)(?![A-Za-z])|"
                           r"ยังไม่รู้|ยังไม่ตัดสิน|ยังไม่แน่ใจ|รอถาม|รอยืนยัน|รอตัดสินใจ", re.I)
_LINE_LEAD = re.compile(r"^[\s#>*_\-•·\d.)(\[\]]*")
_GWT = re.compile(r"\bgiven\b.{0,400}?\bthen\b", re.I | re.S)
_EXAMPLE = re.compile(r"(→|->|=>|⇒)\s*\S")
_ITEM = re.compile(r"^\s*(?:[-*•·]|\d+[.)])\s+\S")
MIN_WANTED_ITEMS = 3     # a "Wanted" list of checkable behaviours IS an acceptance list (ONODE-50/53)

LABELS = {
    "what": ("สิ่งที่ต้องการ / What is wanted",
             "เขียนว่าต้องการอะไร ใครใช้ และทำไม (อย่างน้อยสองสามประโยค)"),
    "done": ("เสร็จเมื่อ / Done when",
             "ใส่หัวข้อ Acceptance หรือ เสร็จเมื่อ หรือ Worked examples พร้อมผลที่ต้องได้ตรงตัว "
             "(เช่น 'car, 11 เดือน → 14850 THB' หรือ Given … When … Then …)"),
    "scope": ("นอกขอบเขต / Out of scope",
              "ใส่หัวข้อ นอกขอบเขต บอกว่าการ์ดนี้ไม่แตะอะไร (API ไหน หน้าไหน กติกาไหน ต้องเหมือนเดิม)"),
    "now": ("อาการตอนนี้ / What happens now",
            "บั๊ก: บอกว่าตอนนี้เกิดอะไร (อาการ ข้อความ error หลักฐาน) เทียบกับที่ควรเป็น"),
}
DEFAULT_REQUIRES = ("what", "done", "scope")


def _norm(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\\n", "\n")


def _starts(line: str, words) -> bool:
    s = _LINE_LEAD.sub("", line).strip().lower()
    return any(s.startswith(w) for w in words)


def _wanted_items(lines, what_words) -> int:
    """The most list items under any one what/wanted section (each ends at the next short line)."""
    best = n = 0
    inside = False
    for ln in lines:
        if _ITEM.match(ln):
            n += inside
        elif _starts(ln, what_words):
            inside, n = True, 0
        elif inside and len(ln.strip()) < 60:   # a short non-item line = the next section's name
            inside = False
        best = max(best, n)
    return best


def _is_bug(summary: str, issuetype: str) -> bool:
    return (issuetype or "").strip().lower() == "bug" or bool(re.search(r"\[\s*bug\s*\]", summary or "", re.I))


def check(summary: str, description: str, issuetype: str = "", config: dict = None) -> dict:
    """{ready, missing: [slot], found: [slot], open_questions: [line], requires: [slot]}"""
    cfg = config if isinstance(config, dict) else {}
    text = _norm(description)
    lines = [ln for ln in text.split("\n") if ln.strip()]
    low = text.lower()
    words = {k: list(v) + [str(w).lower() for w in ((cfg.get("words") or {}).get(k) or [])]
             for k, v in SECTION_WORDS.items()}
    requires = [str(s) for s in (cfg.get("requires") or DEFAULT_REQUIRES) if str(s) in LABELS]
    if _is_bug(summary, issuetype) and "now" not in requires and "now" not in (cfg.get("skip") or []):
        requires.append("now")
    min_chars = int(cfg.get("min_chars") or MIN_CHARS)

    found = set()
    if len(re.sub(r"\s", "", text)) >= min_chars:
        found.add("what")
    for slot in ("done", "scope", "now"):
        if any(_starts(ln, words[slot]) for ln in lines):
            found.add(slot)
        elif any(w in low for w in ANYWHERE_WORDS.get(slot, ())):
            found.add(slot)
    if "done" not in found and (_GWT.search(text) or sum(1 for ln in lines if _EXAMPLE.search(ln)) >= 2
                                or _wanted_items(lines, words["what"]) >= MIN_WANTED_ITEMS):
        found.add("done")

    open_q = [ln.strip()[:160] for ln in lines if OPEN_QUESTION.search(ln)]
    missing = [s for s in requires if s not in found]
    return {"ready": not missing and not open_q, "missing": missing, "found": sorted(found),
            "open_questions": open_q, "requires": requires}


def report(key: str, res: dict) -> str:
    """The Jira comment: what to add, in the card's own words, so a person can fix it in one edit."""
    if res.get("ready"):
        return ""
    out = [f"🚦 {key} ยังไม่พร้อมให้ออกแบบ — Olympus ยังไม่เริ่ม chain (ยังไม่ได้ใช้ token)",
           f"{key} is not ready to be designed — the chain has not started.", ""]
    for slot in res.get("missing", []):
        title, how = LABELS[slot]
        out.append(f"• ขาด {title}: {how}")
    if res.get("open_questions"):
        out.append("• ยังมีคำถามที่ยังไม่ตัดสินในการ์ด (ต้องตัดสินก่อน ไม่อย่างนั้น Prometheus จะเดาเอง):")
        out += [f"    - {q}" for q in res["open_questions"][:5]]
    out += ["", "แก้การ์ดแล้วสั่ง chain ใหม่ได้เลย. ทีมปรับเกณฑ์ได้ที่ .olympus/project.json \"card_ready\" "
                "หรือปิดด้วย policy review.card_ready"]
    return "\n".join(out)


if __name__ == "__main__":     # python -m core.card_ready <KEY> [...] — what gate 0 would say, nothing posted
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    from core.config import settings
    settings.CURRENT_AGENT_NAME = "Themis"
    from agents.themis.agent import card_readiness
    for k in sys.argv[1:]:
        r = card_readiness(k.upper(), post=False)
        print(f"{k.upper()}: {'READY' if r['ready'] and not r['comment'] else 'NOT READY'} ({r['mode']})")
        if r["comment"]:
            print(r["comment"])
