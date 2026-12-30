"""Themis — the Reviewer agent (tier-2 quality gate).

Themis judges other agents' work at multiple checkpoints, against the requirement and the
Design Contract — the kind of judgement that can't be fully encoded as a validator:

    review_design(key)   Prometheus's Design Contract vs the Jira requirement
    review_tests(key)     Athena's test cases vs the contract's boundaries/errors/examples
    review_code(key, chg) Hephaestus's change vs the contract

Each review runs a deterministic structural gate first (fast, free), then an LLM judgement
guided by the criteria in skills/*.md. It FAILS CLOSED: if the artifact is missing or the
LLM is unavailable/unparseable, the verdict is REJECT — never a false approve. Reasons are
always returned so the producing agent can fix the exact gap.

As an A2A node Themis consumes `design.ready` and emits `design.approved` / `design.rejected`;
review_tests / review_code are on-demand capabilities (MCP tools / direct calls).
"""
import os
import re
from core.ticket_key import TICKET_KEY
import sys
import json
import glob
import logging
import functools
from contextlib import contextmanager
from datetime import datetime

from core.config import settings
from core.llm_client import query_qwen_with_retry, LLMQueryError
from core.parser import sanitize_json_input
from core.rules_sandbox import first_banned, lookup_table_oracle
from core.tools.apollo_client import get_design_contract
from core.tools.jira_ops import get_jira_issue
from core.utils import DualLogger, agent_log_path

logger = logging.getLogger("Themis")
logger.setLevel(logging.INFO)  # ensure INFO verdicts reach our per-review file handler
                               # regardless of whether an agent already ran basicConfig

_LOG_DIR = os.path.join("logs", "themis")


@contextmanager
def _review_log(checkpoint: str, issue_key: str):
    """Give a review its own log file under logs/themis/ (like the other agents).

    Themis is logging-based, not print-based, so we do two things for the duration of
    the review: tee sys.stdout via the (thread-aware) DualLogger — captures the LLM
    judge's streamed output — and attach a temporary FileHandler to the Themis logger —
    captures every verdict / rules-as-code / advisory line. Both are torn down after.
    """
    # checkpoint rides in the job slot ("themis_PLRS-49_20260802-121500_design.log") — Themis is the
    # one agent that reviews the same ticket at several gates, and the gate is what tells them apart.
    path = agent_log_path("themis", issue_key=issue_key, job_id=checkpoint)
    dual_logger = DualLogger(path)
    sys.stdout = dual_logger
    handler = logging.StreamHandler(dual_logger)
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - [Themis] %(message)s"))
    logger.addHandler(handler)
    print(f"===== Themis {checkpoint} review: {issue_key} @ "
          f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} =====")
    try:
        yield path
    finally:
        logger.removeHandler(handler)
        dual_logger.close()


def _logged(checkpoint: str):
    """Wrap a review function so its whole run streams into a per-review log file.
    The ticket key is the first positional arg on every review_* function.

    Every verdict is also recorded with the engine that reached it and the artifact it saw
    (core/gate_verdicts, OLY-51): the machine half and, on gates 1/2, the LLM advisor's own verdict.
    Recording never changes the result."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(issue_key, *args, **kwargs):
            from core import gate_verdicts as _gv
            _gv.seen(None)
            with _review_log(checkpoint, (issue_key or "").strip().upper() or "UNKNOWN"):
                res = fn(issue_key, *args, **kwargs)
            _record_verdicts(checkpoint, issue_key, res, pre_ui=bool(kwargs.get("pre_ui") or
                                                                      (checkpoint == "design" and args and args[0])))
            return res
        return wrapper
    return deco


_GATE_OF_CHECKPOINT = {"design": "gate1", "tests": "gate2", "code": "gate3"}


def _record_verdicts(checkpoint: str, issue_key, res, pre_ui: bool = False) -> None:
    try:
        from core import gate_verdicts as _gv
        if not isinstance(res, dict):
            return
        gate = "gate1-pre" if checkpoint == "design" and pre_ui else _GATE_OF_CHECKPOINT.get(checkpoint, checkpoint)
        _gv.record(issue_key, gate, res.get("verdict"), res.get("engine") or "code",
                   check=res.get("check") or "", blocking=True, reasons=res.get("gaps") or [])
        if res.get("verdict") == "REJECT" and (res.get("engine") or "code") == "code" and gate != "gate1-pre":
            from core.guard_fires import fired   # OLY-52: the review's machine half refused
            fired({"gate1": "review.design", "gate2": "review.tests", "gate3": "review.code"}.get(gate, ""),
                  "block", agent="Themis", key=issue_key, detail=str(res.get("check") or "")[:120])
        advice = res.pop("_advice", None)
        if isinstance(advice, dict):
            _gv.record(issue_key, gate, advice.get("verdict"), "llm", check="advisor", blocking=False,
                       reasons=advice.get("gaps") or [])
    except Exception:  # noqa: BLE001 — a measurement never touches the verdict
        pass

_SKILLS_DIR = os.path.join(os.path.dirname(__file__), "skills")
REQUIRED_KEYS = ["endpoints", "success", "error_contract", "business_rules",
                 "edge_cases", "worked_examples"]
MIN_WORKED_EXAMPLES = 3
MIN_TEST_CASES = 3


# A section may legitimately be empty when the work-type has no such case — a sweep or a
# cross-cutting middleware has no 4xx path at all. "Empty" and "forgotten" look identical from
# here, so the contract must DECLARE it: an empty section passes only when its opt-out field
# carries a real sentence. Without this, Prometheus loops inventing fake error cases to satisfy
# the gate, or the card dead-ends (PLRS-22 quiesced here).
_EMPTY_OPT_OUT = {"error_contract": "no_error_cases_reason"}


def _empty_is_declared(contract: dict, key: str) -> bool:
    """True when `key` is empty but the contract states WHY, in its opt-out field."""
    field = _EMPTY_OPT_OUT.get(key)
    if not field:
        return False
    reason = contract.get(field)
    return isinstance(reason, str) and len(reason.strip()) >= 20


def _skill(filename: str) -> str:
    """Load one review-criteria skill file (empty string if absent)."""
    try:
        with open(os.path.join(_SKILLS_DIR, filename), encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""


# the role and its principles live in agents/themis/role.md (body) since 1 Nov 2026
from core.roles import load_role as _load_role  # noqa: E402
_PRINCIPLES = _load_role("Themis").body


_SATISFIED_RE = re.compile(r"\bno gap\b|\bis satisfied\b|\bthis is satisfied\b", re.IGNORECASE)
_VIOLATION_RE = re.compile(
    r"\bmissing\b|\bdoes not\b|\bdoesn't\b|\bfails?\b|\bnot implement|\babsent\b|\bincorrect\b"
    r"|\bwrong\b|\bviolat|\bout[- ]of[- ]scope\b|\bduplicate\b|\bnever\b", re.IGNORECASE)


def _is_satisfied_note(gap) -> bool:
    """True เมื่อบรรทัดใน `gaps` ที่จริงแล้วบอกว่า 'ข้อนี้ผ่าน' — ไม่ใช่ข้อบกพร่อง

    ทำไมต้องกรอง: reviewer บางรอบใช้ช่อง gaps เป็น checklist เดินสัญญาทีละข้อแล้วปิดท้ายว่า
    "This is satisfied; no gap." — โค้ด fail-closed (APPROVE ที่มี gaps = REJECT) เลยพลิก
    APPROVE ของ reviewer เป็น REJECT และงานที่ผ่านแล้วตกฟรี (SCRUM-37 รอบ 15: 46 บรรทัด)

    ตัดสินที่ **ประโยคปิดท้าย** เพราะนั่นคือข้อสรุปของบรรทัด: รอบถัดมา reviewer เขียนแบบแซนด์วิช
    "The change does not implement X … which is correct. No gap." — ขึ้นต้นเหมือนตำหนิ ปิดท้ายว่า
    ผ่าน ตัวกรองรุ่นแรกที่ดูทั้งบรรทัดจึงเก็บมันไว้เป็น gap แล้ว REJECT ซ้ำอีกรอบ
    """
    text = " ".join(str(gap or "").split())
    if not text:
        return False
    tail = re.split(r"[.;]", text.rstrip(". "))[-1] or ""
    if len(tail.strip()) < 4:                       # "… No gap." → ประโยคสุดท้ายสั้นมาก
        tail = " ".join(re.split(r"[.;]", text.rstrip(". "))[-2:])
    if _SATISFIED_RE.search(tail) and not _VIOLATION_RE.search(tail):
        return True
    # ไม่มีข้อสรุปชัดที่ท้ายบรรทัด → ใช้เกณฑ์เดิม (ทั้งบรรทัดต้องไม่มีคำตำหนิเลย)
    return bool(_SATISFIED_RE.search(text)) and not _VIOLATION_RE.search(text)


TEST_REVIEW_ROWS = 40


def _amended_by_other_cards(issue_key: str) -> set:
    """CaseIDs of this card's CSV that a DELIVERED card declares it rewrote (`modifies.cards`)."""
    key = str(issue_key or "").strip().upper()
    if not key:
        return set()
    try:
        from core.amend_scope import cross_cards
        from core.contract_store import delivered_contracts
        out = set()
        for k, c, _t in delivered_contracts(key):
            if str(k).upper() != key:
                out |= {str(i).strip() for i in (cross_cards(c).get(key) or [])}
        return out
    except Exception:  # noqa: BLE001 — cannot look = nothing skipped, the advisor reads every row
        return set()


def _test_review_context(contract: dict, rows: list, cases: list) -> str:
    """What gate 2's advisor reads: the obligations BY LAYER with their ids, and each row with the
    ids it cites.

    Until 16 Nov 2026 it read the contract's raw JSON cut at 4,000 characters and rows without
    their Covers, under a skill written before test layers existed ("a worked example with no test
    case is a gap"). So it reported the developer's unit obligations as missing QA rows on every
    card (ONODE-69: "B9/B10 has no corresponding test case", "B3 has no negative test case" — all
    unit layer), and the one true note of the day — ONODE-66's TC-006 expected the catch-all's
    body on a route that keeps its own 404 — sat in a list of false ones that nobody could act on.
    A real QA round then found it. The advisor now sees what a row claims to prove and what that
    obligation says, and is asked for contradictions only."""
    from core.test_obligations import obligations as _obs
    obs = _obs(contract)
    acc = [o for o in obs if o.acceptance]
    unit_only = [o.id for o in obs if not o.acceptance]
    lines = ["ACCEPTANCE OBLIGATIONS (what QA rows prove — coverage is already machine-checked):"]
    lines += [f"- [{o.id}] {o.text[:420]}" for o in acc[:60]] or ["- (none declared)"]
    if unit_only:
        lines.append("\nUNIT-LAYER IDS (the developer's unit tests — a missing QA row for these is CORRECT, "
                     "never a gap): " + ", ".join(unit_only[:80]))
    eps = [f"{e.get('method', '')} {e.get('path', '')}".strip() for e in (contract.get("endpoints") or [])
           if isinstance(e, dict)]
    if eps:
        lines.append("\nENDPOINTS: " + "; ".join(eps[:20]))
    # A row a LATER card amended (that card's `modifies.cards`) is right by THAT card's contract,
    # not this one's: ONODE-12's TC-004/018/021 were re-aimed by ONODE-60/23/31 and read as three
    # contradictions of ONODE-12 — the only three flags over 385 delivered rows of 26 green suites.
    amended = _amended_by_other_cards(str(contract.get("ticket") or ""))
    row_lines = []
    for r in [r for r in (rows or []) if str(r.get("CaseID") or "").strip() not in amended][:TEST_REVIEW_ROWS]:
        row_lines.append(f"- {r.get('CaseID')} (Covers {str(r.get('Covers') or '—').strip()}): "
                         f"{str(r.get('Description', ''))[:140]}\n"
                         f"    Steps: {str(r.get('Steps', ''))[:420]}\n"
                         f"    Expected: {str(r.get('ExpectedResult', ''))[:320]}")
    body = "\n".join(row_lines) if row_lines else \
        "\n".join(f"- {c['id']}: {c['title']}" for c in cases)
    return "\n".join(lines) + f"\n\nTEST CASES ({len(rows or cases)}):\n{body}"


def _judge(criteria: str, context: str) -> dict:
    """Single-shot LLM verdict guided by `criteria`. Fails closed to REJECT.
    Returns {verdict, gaps, notes, summary}."""
    # THREE fields, in reasoning order: notes → gaps → verdict.
    #
    # `notes` exists because the reviewer needs somewhere to THINK. Without it, a model walking
    # the contract clause by clause writes that walk into `gaps` — 46 lines each ending "this is
    # satisfied; no gap" — and then applies our own "any gap = REJECT" rule to its own scratch
    # paper. That is where an unexplained REJECT came from (SCRUM-37, 25 Aug): not a confused
    # reviewer, a field asked to hold both the reasoning and the conclusion.
    #
    # gaps BEFORE verdict stays: the model writes tokens in order, so asking for the verdict
    # first makes it commit before walking the evidence (SCRUM-56).
    prompt = [
        {"role": "system", "content":
            f"{_PRINCIPLES}\n\n{criteria}\n\n"
            'Reply with STRICT JSON only, keys in THIS order: '
            '{"notes": ["..."], "gaps": ["..."], "verdict": "APPROVE" or "REJECT", '
            '"summary": "one line"}.\n'
            '`notes` is YOUR SCRATCH PAD: walk the contract clause by clause here, including '
            'everything you find SATISFIED. Nothing in `notes` affects the verdict.\n'
            '`gaps` lists VIOLATIONS ONLY — if an item is satisfied it belongs in `notes`, '
            'never here. An empty `gaps` list is the normal outcome for a good change.\n'
            'Derive `verdict` from `gaps` alone: empty gaps = APPROVE, any gap = REJECT. '
            'The two must never disagree.'},
        {"role": "user", "content": context},
    ]
    try:
        raw = query_qwen_with_retry(prompt, agent="Themis", temperature=0.0, think=False)
    except LLMQueryError as e:
        return {"verdict": "REJECT", "gaps": [f"reviewer LLM unavailable: {e}"],
                "summary": "LLM error — failing closed"}
    try:
        data = json.loads(sanitize_json_input(raw))
    except Exception:
        return {"verdict": "REJECT", "gaps": ["reviewer output was not valid JSON"],
                "summary": "parse error — failing closed"}
    verdict = "APPROVE" if str(data.get("verdict", "")).upper() == "APPROVE" else "REJECT"
    notes = [str(n) for n in (data.get("notes") or []) if str(n).strip()]

    # ตาข่ายรอง: ถึงจะมี `notes` ให้แล้ว โมเดลก็ยังเผลอเขียนบรรทัด "ข้อนี้ผ่าน" ลง gaps ได้
    # — ย้ายไปกอง notes แทนที่จะนับเป็นข้อบกพร่อง (ตัวกรองเดิม แต่ตอนนี้เป็นแค่ backstop)
    raw_gaps = [g for g in (data.get("gaps") or []) if str(g).strip()]
    gaps = [g for g in raw_gaps if not _is_satisfied_note(g)]
    misfiled = [g for g in raw_gaps if _is_satisfied_note(g)]
    if misfiled:
        notes.extend(str(g) for g in misfiled)
        logger.info(f"📝 moved {len(misfiled)} satisfied line(s) out of gaps into notes")

    if verdict == "APPROVE" and gaps:
        verdict = "REJECT"  # verdict ขัดกับหลักฐานของตัวเอง → เชื่อ gaps, fail closed
    if verdict == "REJECT" and not gaps:
        # REJECT ที่ไม่มีข้อบกพร่องระบุไว้เลย: คงคำตัดสินไว้ (fail closed — ไม่เดาแทน Themis)
        # แต่ติดป้ายให้คนเห็นว่ามันไม่ได้บอกเหตุผล จะได้ไม่ไปนั่งหาข้อผิดที่ไม่มีอยู่
        logger.warning("⚖️ REJECT with no stated violation — verdict stands, flagged as unexplained")
        return {"verdict": "REJECT", "gaps": [], "notes": notes,
                "summary": (data.get("summary") or "")
                           + " [unexplained REJECT — the reviewer named no violation]"}
    return {"verdict": verdict, "gaps": gaps, "notes": notes,
            "summary": data.get("summary", "")}


def _result(checkpoint: str, verdict_obj: dict) -> dict:
    approved = verdict_obj["verdict"] == "APPROVE"
    notes = verdict_obj.get("notes") or []
    logger.info(f"Themis[{checkpoint}] {verdict_obj['verdict']}: {verdict_obj['summary']} "
                f"| gaps={verdict_obj['gaps']}")
    # notes ไม่มีผลกับคำตัดสิน แต่คือบันทึกว่า reviewer "ตรวจอะไรไปบ้าง" — เขียนลง log ต่างหาก
    # เพื่อให้ย้อนดูได้ว่ามันมองข้ามข้อไหน โดยไม่ไปปนกับบรรทัดที่คนอ่านเพื่อหาเหตุผลของ verdict
    if notes:
        logger.info(f"📝 Themis[{checkpoint}] walked {len(notes)} item(s): "
                    + " | ".join(str(n)[:90] for n in notes[:12])
                    + (f" | (+{len(notes) - 12} more)" if len(notes) > 12 else ""))
    engine = verdict_obj.get("engine") or "code"
    return {"checkpoint": checkpoint, "approved": approved, "verdict": verdict_obj["verdict"],
            "gaps": verdict_obj["gaps"], "notes": notes, "summary": verdict_obj["summary"],
            "engine": engine, "check": "judge" if engine == "llm" else str(verdict_obj["summary"] or "")[:80]}


def _requirement(issue_key: str) -> str:
    issue = get_jira_issue(issue_key)
    if isinstance(issue, dict) and issue.get("success"):
        return issue.get("ai_content", "")
    return f"(could not fetch requirement for {issue_key})"


# --- rules-as-code gate (deterministic numeric review) ----------------------
# A reviewer that eyeballs tier/amount logic can hallucinate (e.g. call "5000 is
# Bronze" when the contract plainly says Silver). Instead, EXECUTE the contract's
# own rules_code against the requirement's concrete example(s) and tier boundaries
# and compare deterministically. Real numeric defects → hard REJECT with the exact
# diff; proven-correct numbers → the LLM is told not to re-litigate them.

def _load_rules(rules_code: str):
    """Safe-exec rules_code → (expected_fn, error). Uses the SAME banned-construct guard
    Prometheus applied at save time (core.rules_sandbox) — see that module for why the two
    must never drift."""
    banned = first_banned(rules_code)
    if banned:
        return None, f"rules_code contains forbidden construct '{banned.strip()}'"
    ns = {}
    try:
        exec(rules_code, ns)  # noqa: S102 — banned-token guarded, pure-compute by contract
    except Exception as e:
        return None, f"rules_code failed to load: {type(e).__name__}: {e}"
    fn = ns.get("expected")
    if not callable(fn):
        return None, "rules_code must define expected(payload)"
    return fn, None


def _num(v):
    """Normalize numbers so 12500 == 12500.0; leave non-numbers untouched."""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v)
    return v


def _input_keys(contract: dict) -> set:
    """Feature's input schema = union of keys across worked_examples[].input."""
    keys = set()
    for w in contract.get("worked_examples") or []:
        if isinstance(w, dict) and isinstance(w.get("input"), dict):
            keys |= set(w["input"].keys())
    return keys


def _json_objects(text: str) -> list:
    """Every flat JSON object literal embedded in free text (requirement examples)."""
    out = []
    for m in re.findall(r"\{[^{}]*\}", text or ""):
        try:
            obj = json.loads(m)
            if isinstance(obj, dict):
                out.append(obj)
        except Exception:
            pass
    return out


def _parse_tier_table(text: str) -> list:
    """Parse a 'Name low - high cashback N%' / 'Name >= X cashback N%' table from the
    requirement → [(name, low, high|None, cashback), ...]; [] if not confidently present."""
    rows = []
    for m in re.finditer(r"([A-Za-z]+)\s+([\d,]+)\s*-\s*([\d,]+)\s+cashback\s+(\d+)\s*%",
                         text or "", re.IGNORECASE):
        name, low, high, cb = m.groups()
        rows.append((name, int(low.replace(",", "")), int(high.replace(",", "")), int(cb)))
    for m in re.finditer(r"([A-Za-z]+)\s+>=\s*([\d,]+)\s+cashback\s+(\d+)\s*%",
                         text or "", re.IGNORECASE):
        name, low, cb = m.groups()
        rows.append((name, int(low.replace(",", "")), None, int(cb)))
    return rows


def _rules_as_code_gate(contract: dict, requirement: str):
    """Deterministic numeric review. Returns (ran, failures, verified).
    ran=False → nothing executable to check (fall through to pure-LLM judgement).
    verified → human-readable list of inputs proven correct (evidence for the LLM)."""
    rc = contract.get("rules_code")
    if not rc or not isinstance(rc, str):
        return False, [], []
    fn, err = _load_rules(rc)
    if err:
        return True, [err], []   # a contract whose own rules_code won't run is a real defect

    failures, verified = [], []
    in_keys = _input_keys(contract)

    # A) conformance to the requirement's own concrete example(s)
    for ex in _json_objects(requirement):
        payload = {k: ex[k] for k in in_keys if k in ex}
        if not payload:
            continue
        try:
            got = fn(payload)
        except Exception:
            continue
        if not isinstance(got, dict):
            continue
        bad = False
        for k, v in got.items():
            if k in ex and _num(ex[k]) != _num(v):
                failures.append(f"requirement example {payload}: expects {k}={ex[k]!r} "
                                f"but rules_code computes {v!r}")
                bad = True
        if not bad:
            verified.append(f"{payload} → matches the requirement's stated example")

    # B) tier-boundary probe (only when the input is a single numeric threshold)
    numeric_field = next(iter(in_keys)) if len(in_keys) == 1 else None
    tiers = _parse_tier_table(requirement)
    if numeric_field and len(tiers) >= 2:
        for name, low, high, cb in tiers:
            for probe in (low, high):
                if probe is None:
                    continue
                try:
                    got = fn({numeric_field: probe})
                except Exception:
                    continue
                if not isinstance(got, dict):
                    continue
                if got.get("tier") != name:
                    failures.append(f"{numeric_field}={probe} must be tier {name!r} "
                                    f"(requirement table) but rules_code gives {got.get('tier')!r}")
                elif "cashback_percent" in got and _num(got["cashback_percent"]) != _num(cb):
                    failures.append(f"{numeric_field}={probe} ({name}) cashback must be {cb}% "
                                    f"but rules_code gives {got.get('cashback_percent')!r}")
                else:
                    verified.append(f"{numeric_field}={probe} → {name} (cashback {cb}%)")

    def _dedup(seq):
        seen, out = set(), []
        for x in seq:
            if x not in seen:
                seen.add(x)
                out.append(x)
        return out

    return True, _dedup(failures), _dedup(verified)


# --- checkpoint 1: design ---------------------------------------------------

# ไฟล์ที่ "เป็น migration" — ดูจากตำแหน่งในรีโป ไม่ใช่จากคำในประโยค
_MIGRATION_PATH = re.compile(r"(^|[\s`'\"(/\\])(supabase[/\\])?migrations?[/\\]", re.IGNORECASE)
# ไฟล์ที่ "เป็นเทสต์" — ชื่อไฟล์เท่านั้น ไม่ใช่คำว่า test ที่ลอยอยู่ในคำอธิบาย
_TEST_FILENAME = re.compile(r"[\w.\-]*(test|spec)[\w.\-]*\.(m?js|ts|py|mjs)\b", re.IGNORECASE)


def _unapplied_migration_gap(contract: dict) -> list:
    """สัญญาที่สั่งให้เขียนไฟล์ migration แต่ไม่ประกาศ schema_changes = ไฟล์ที่ไม่มีใครรัน

    ท่อมีผู้รันไฟล์ schema อยู่คนเดียวคือ Hermes และมันอ่านจาก contract["schema_changes"]
    ถ้าช่องนั้นว่าง ไฟล์ SQL ที่ files_to_touch สั่งให้สร้างจะถูก commit ลงรีโปแล้วไม่มีสเตจไหน
    แตะมันอีกเลย — ความไม่ตรงระหว่าง SQL กับโค้ดจะไปโผล่ตอน Artemis รันกับ DB จริง
    ซึ่งอาจเป็นอีกหลายการ์ดข้างหน้า หรือไม่โผล่เลยถ้าโปรเจกต์นั้นไม่มี QA env

    ตระกูลเดียวกับ ADD COLUMN IF NOT EXISTS ของ MVPIT-2: migration มีอยู่ อ่านแล้วดูถูก
    แต่ไม่มีอะไรบังคับว่ามันถูก แล้วเงียบไปสามเดือน

    สองทางที่ยอมรับได้ (ไม่ใช่ทางเดียว — การ์ดที่ตั้งใจเลื่อน backend ต้องไปต่อได้):
      1. ประกาศ schema_changes → Hermes เอาไป apply จริง = มีคนรัน
      2. ใส่ไฟล์เทสต์ที่อ่าน migration นั้นไว้ใน files_to_touch = มีคนตรวจ
    ไม่มีสักทาง → REJECT พร้อมบอกว่าต้องเลือกทางไหน ไม่ใช่แค่บอกว่าผิด
    """
    raw = contract.get("files_to_touch") or []
    entries = [x if isinstance(x, str) else json.dumps(x, ensure_ascii=False) for x in raw]
    migrations = [e for e in entries if _MIGRATION_PATH.search(e)]
    if not migrations:
        return []
    if contract.get("schema_changes"):
        return []  # ทาง 1: Hermes รันให้

    # ทาง 2: ต้องมีไฟล์เทสต์ที่พูดถึง migration อยู่ใน files_to_touch ด้วยกัน
    for e in entries:
        if _TEST_FILENAME.search(e) and _MIGRATION_PATH.search(e):
            return []
        # เทสต์ที่ชื่อมันเองบอกว่าตรวจ migration (เช่น migration.test.mjs) ก็นับ
        m = _TEST_FILENAME.search(e)
        if m and "migration" in m.group(0).lower():
            return []

    return [f"files_to_touch สั่งให้สร้างไฟล์ migration ({migrations[0][:110]}) "
            f"แต่ schema_changes ว่าง — Hermes เป็นสเตจเดียวที่รันไฟล์ schema และมันอ่านจาก "
            f"schema_changes เท่านั้น ไฟล์นี้จึงจะถูก commit ลงรีโปโดยไม่มีสเตจไหนรันหรือตรวจมันเลย "
            f"เลือกทางใดทางหนึ่ง: (1) ประกาศ schema_changes ให้ Hermes apply จริง หรือ "
            f"(2) เพิ่มไฟล์เทสต์ที่อ่าน migration นั้นแล้วเทียบกับโครงสร้างที่โค้ดใช้ ลงใน files_to_touch "
            f"(ตั้งชื่อให้มีคำว่า migration เพื่อให้ด่านนี้เห็น) — "
            f"ถ้าเลื่อน backend จริงออกไปการ์ดหลัง ทาง (2) คือทางที่ถูก"]


@_logged("design")
def review_design(issue_key: str, pre_ui: bool = False) -> dict:
    """Review the published Design Contract against the Jira requirement.

    `pre_ui` = the publish-time check Prometheus runs on his own contract, BEFORE Iris has had
    her turn (prometheus `_themis_verdict`). There a UI card without a `ui` section is not a gap
    — the chain hands the card to Iris next (`on_design_ready_review` → ui.requested) — while a
    `ui` section with no mockup on the branch IS one: Prometheus wrote what is Iris's. Found
    6 Nov 2026 on ONODE-24, the first [WEB] card after review.ui: the publish-time review said
    "UI card without a `ui` section", so Prometheus fabricated one (source: "iris", a mockup path
    that did not exist) and looped against the next refusal until max steps; Iris never ran.
    The chain's gate 1 (`pre_ui=False`, after Iris) still requires the section."""
    issue_key = issue_key.strip().upper()
    settings.CURRENT_AGENT_NAME = "Themis"
    contract = get_design_contract(issue_key)
    from core.gate_verdicts import seen as _seen
    _seen(contract)

    if not contract:
        return _result("design", {"verdict": "REJECT",
                                  "gaps": ["no Design Contract published (Prometheus must publish first)"],
                                  "summary": "no contract"})
    gaps = [f"contract missing/empty section: {k}" for k in REQUIRED_KEYS
            if not contract.get(k) and not _empty_is_declared(contract, k)]
    we = contract.get("worked_examples") or []
    if isinstance(we, list) and len(we) < MIN_WORKED_EXAMPLES:
        gaps.append(f"only {len(we)} worked_examples (need >= {MIN_WORKED_EXAMPLES})")
    # A 3xx has no body worth asserting — its contract is the Location header. PLRS-86 declared
    # three auth redirects as `body.detail = "redirect to /web/login?next=/web/profile"`, which is
    # a DESCRIPTION of the behaviour written into a field that means a literal delivered string.
    # The test designer copies that field verbatim, so four cases went out asking a robot to find
    # that English sentence inside an empty body — unpassable however correct the app is.
    for e in contract.get("error_contract") or []:
        if not isinstance(e, dict):
            continue
        status = e.get("status")
        body = e.get("body") if isinstance(e.get("body"), dict) else {}
        if isinstance(status, int) and 300 <= status < 400 and "body" in e:
            # ANY body on a redirect, the empty one included. PLRS-87 declared
            # body={"detail": ""} — the empty string slipped a truthiness check here, then the
            # test-design coverage gate read it as a required (303, "") case, which no row can
            # ever satisfy, and Athena burned her round against an unwritable demand.
            gaps.append(
                f"error_contract entry '{str(e.get('condition'))[:70]}' answers {status} with "
                f"a `body` ({body!r}). A redirect carries no body at all: declare "
                f"\"location\": \"<path>\" and drop the `body` key entirely — even an empty "
                f"detail becomes an unwritable coverage demand downstream.")

    # review.ui (5 Nov 2026): a card people meet through a screen carries Iris's `ui` section, and it
    # is checked against the rest of the contract and against the mockup on git — every declared
    # error shown by a state, every testID in the mockup. Athena's rule 4a had pointed at this
    # section for a month while nobody produced it (ONODE-14 shipped with none).
    from core import ui_contract as _uc
    if _uc.is_ui_card(contract, issue_key):
        if not isinstance(contract.get("ui"), dict) or not contract.get("ui"):
            if not pre_ui:   # at publish time Iris has not run yet — the chain sends her next
                gaps.append("UI card without a `ui` section — Iris designs the screens first (ui.requested)")
        else:
            from core.contract_store import ui_mockup_from_git
            html = ui_mockup_from_git(issue_key)
            if pre_ui and html is None:
                gaps.append("`ui` section written before Iris ran — no mockup is on the card's branch. "
                            "Drop the `ui` key entirely (do not fake source=\"iris\"): Iris adds the ui "
                            "section AND the mockup after you publish; your job is the API and the "
                            "errors she builds the screen from.")
            else:
                gaps += [f"ui: {g}" for g in _uc.validate_ui(contract)]
                if html is None:
                    gaps.append(f"ui.mockup {contract['ui'].get('mockup')} is not on the card's branch")
                else:
                    gaps += [f"mockup: {g}" for g in _uc.validate_mockup(html, contract["ui"])]
                    # the design checks (7 Nov 2026): tokens, contrast, the project's system unchanged
                    from core.design_system import design_system_from_git, validate_design
                    try:
                        _dsys = design_system_from_git(issue_key)
                    except Exception:  # noqa: BLE001
                        _dsys = None
                    gaps += [f"design: {g}" for g in validate_design(html, (_dsys or {}).get("tokens_css"))]

    # review.blocked_by_evidence (13 Nov 2026): a card that says it waits on something points at it,
    # and the pointer opens — a contract can reach the KB without Prometheus's save gate
    from core.blocked_by import problems as _blocked_problems
    gaps += _blocked_problems(contract)
    # review.declared_keys_created (26 Dec 2026): a foreign key the rules declare is created by a
    # statement — ONODE-95 shipped only the DROP, and gate 3's reviewer saw it in 1 replay of 3
    from core.declared_constraints import problems as _fk_problems
    gaps += _fk_problems(contract)
    # review.changeset_generated (29 Dec 2026, OLY-54): files_to_touch may not ask for the card's
    # changeset to be written by hand — it is generated, and the developer's DoD refuses a hand edit
    # (ONODE-104's first design: "the sync triggers written by hand in this file")
    try:
        from core.migrations import declared as _mg_declared, hand_written_changeset as _hand_written
        gaps += _hand_written(contract, _mg_declared(issue_key))
    except ValueError:
        pass                     # an unknown migrations tool is the deploy's to report, loudly

    if gaps:
        return _result("design", {"verdict": "REJECT", "gaps": gaps, "summary": "failed structural gate"})

    # A contract can reach the KB without passing Prometheus's save gate (an older publish, a
    # hand-edited record), so the reviewer re-checks the oracle is real rather than a lookup table
    # keyed on its own examples — an oracle that agrees by construction proves nothing downstream.
    # `inherited` frees an error from this card's tests, so it is re-derived here, never trusted:
    # a contract can reach the KB without Prometheus's save (24 Dec 2026, choice A)
    if isinstance(contract.get("inherited"), dict) and contract["inherited"]:
        try:
            from core.contract_store import delivered_contracts as _dc
            from core.test_obligations import inherited_errors as _inh
            proven = _inh(contract, {k: c for k, c, _t in _dc(issue_key)})
        except Exception:  # noqa: BLE001
            proven = {}
        bad = {i: k for i, k in contract["inherited"].items() if proven.get(i) != k}
        if bad:
            return _result("design", {"verdict": "REJECT", "gaps": [
                f"`inherited` names errors no delivered card declares unchanged: {bad} — an inherited error "
                f"must say 'unchanged' and name a delivered card whose contract carries the same status and "
                f"detail; it is derived at save, never written by hand."],
                "summary": "inherited errors not verifiable"})
    try:   # the same closed column vocabularies Prometheus's save gate exempts (ONODE-94)
        from core.migrations import check_vocabulary as _vocab
        _vocabulary = _vocab(str(contract.get("ticket") or issue_key or "").strip().upper())
    except Exception:  # noqa: BLE001
        _vocabulary = set()
    fake = lookup_table_oracle(contract, _vocabulary)
    if fake:
        return _result("design", {"verdict": "REJECT", "gaps": [
            f"rules_code is a LOOKUP TABLE, not a computation: it branches on the example input "
            f"value(s) {fake['keys']} and returns answers spelled out verbatim in the source "
            f"({fake['answers']}). Seen at: "
            f"{'; '.join((fake.get('key_lines') or []) + (fake.get('answer_lines') or [])) or 'n/a'}. "
            f"Put the DB state the rule reads into every example's `input` as "
            f"explicit keys and DERIVE the answer from it."],
            "summary": "fake oracle — rules_code looks its answers up instead of computing them"})

    # A contract that REUSES a delivered endpoint must extend it, not redefine it. Every other gate
    # here judges the contract against ITSELF (structure, oracle, its own examples), so a contract
    # that is perfectly self-consistent but describes a different endpoint sharing the same URL
    # passes them all — PLRS-55 renamed every field of POST /bookings and flipped its status from
    # SOFT_LOCKED to CONFIRMED, and this reviewer APPROVED it. The earlier contract is the oracle.
    from core.contract_compat import check_endpoint_compat
    from core.contract_store import delivered_contracts
    # priors = what the project's origin/main holds — the SAME set Prometheus's save gate reads
    incompat = check_endpoint_compat(contract, {k: c for k, c, _t in delivered_contracts(issue_key)})
    if incompat:
        return _result("design", {"verdict": "REJECT", "gaps": incompat,
                                  "summary": "breaks an endpoint that already ships — the contract "
                                             "redefines a delivered response instead of extending it"})

    requirement = _requirement(issue_key)

    # Deterministic completeness gate — every literal the CARD quotes must be in the contract.
    # This exists because the LLM advisor demonstrably cannot see this class of gap: given a
    # PLRS-76 contract with the 'ลองดู' button, the 'เริ่มใหม่ทั้งหมด' reset and the step fields
    # deleted, it returned APPROVE and its summary asserted "reset button POSTs to /sandbox/reset"
    # — a requirement that was no longer in the document it had just read. A reviewer that can
    # hallucinate coverage cannot be the thing that checks for missing coverage.
    from agents.prometheus.agent import _check_card_literals
    _issue = get_jira_issue(issue_key)
    card_desc = _issue.get("description", "") if isinstance(_issue, dict) else ""
    literal_gaps = _check_card_literals(contract, card_desc)
    if literal_gaps:
        return _result("design", {"verdict": "REJECT", "gaps": literal_gaps,
                                  "summary": "the contract drops literals the card specifies — "
                                             "it delivers less than was asked for"})

    # Deterministic gate — a file nothing in the pipeline will ever run.
    orphan = _unapplied_migration_gap(contract)
    if orphan:
        return _result("design", {"verdict": "REJECT", "gaps": orphan,
                                  "summary": "the contract ships a migration no stage executes and "
                                             "no test reads — it would be believed, never checked"})

    # deterministic numeric gate — execute rules_code vs the requirement's own truth
    ran, failures, verified = _rules_as_code_gate(contract, requirement)
    if failures:
        return _result("design", {"verdict": "REJECT", "gaps": failures,
                                  "summary": "rules-as-code check failed — rules_code disagrees "
                                             "with the requirement's examples/boundaries"})

    # Structural + rules-as-code checks are the DECISION and they passed → APPROVE.
    # The LLM runs only as an ADVISOR: it may surface qualitative concerns, but it can
    # NOT hard-block. A judge weak enough to false-reject proven-correct work (or invent
    # boundaries that aren't in the spec) does more harm blocking than good — so, exactly
    # like Hermes's go/no-go gate, the deterministic facts decide and the model advises.
    note = ""
    if ran:
        evidence = "\n".join(f"  ✓ {v}" for v in verified) or "  ✓ (no numeric inputs to probe)"
        note = ("\n\n[MACHINE-VERIFIED] contract.rules_code was EXECUTED on these inputs and every "
                f"result matches the requirement's examples and tier table:\n{evidence}\n"
                "Value/tier/cashback correctness and boundary coverage are PROVEN — do not comment on "
                "them. Raise a note ONLY for a genuine qualitative gap: a missing error_contract case, "
                "an endpoint-shape mismatch, a whole behaviour dropped from the requirement, or a prose "
                "hazard ignored in edge_cases.")
    from core.untrusted import fence as _fence   # tool.untrusted_fenced: the judge reads the card as data
    ctx = (f"REQUIREMENT:\n{_fence(requirement, 'jira card', issue_key)}\n\n"
           f"DESIGN CONTRACT (JSON):\n{_contract_text(contract)}{note}")

    advice = _judge(_skill("20-design-review.md"), ctx)
    approved = {"verdict": "APPROVE", "gaps": [],
                "summary": "structure + rules-as-code verified" +
                           (f"; advisory: {advice['summary']}" if advice["verdict"] != "APPROVE"
                            and advice.get("summary") else "")}
    res = _result("design", approved)
    res["_advice"] = advice   # recorded as the LLM advisor's own verdict (core/gate_verdicts), then dropped
    if advice["verdict"] != "APPROVE" and advice.get("gaps"):  # keep concerns as non-blocking notes
        res["advisory"] = advice["gaps"]
        logger.info(f"Themis[design] advisory (non-blocking): {advice['gaps']}")
    return res


def _contract_text(contract) -> str:
    """The Design Contract as an LLM reviewer reads it: whole, up to THEMIS_CONTRACT_CAP. Gate 1 cut it
    at 6,000 and gate 3 at 4,000 characters (OLY-60): 45 and 51 of the 51 delivered ONODE contracts
    were longer, so the deciding gate-3 reviewer judged diffs against a contract it never finished
    reading. A cut, when the cap is reached, says it is the pipeline's, not the contract's."""
    text = json.dumps(contract, ensure_ascii=False)
    cap = settings.THEMIS_CONTRACT_CAP
    if len(text) <= cap:
        return text
    return (text[:cap] + f"\n[… the pipeline cut this view at {cap:,} of {len(text):,} characters; the "
                         f"contract itself is complete — do not report it as truncated]")


# --- checkpoint 2: test design ----------------------------------------------

def _fetch_test_cases(issue_key: str) -> list:
    from core.tools.neo4j_ops import get_neo4j_driver
    q = ("MATCH (tc:TestCase)-[:VALIDATES]->(:Ticket {id: $k}) "
         "RETURN tc.tc_id AS id, tc.title AS title ORDER BY tc.tc_id")
    driver = get_neo4j_driver()
    try:
        with driver.session() as s:
            return [{"id": r["id"], "title": r["title"]} for r in s.run(q, k=issue_key)]
    except Exception as e:
        logger.warning(f"fetch test cases failed for {issue_key}: {e}")
        return []
    finally:
        driver.close()


def _no_acceptance_layer(contract) -> bool:
    """True when the contract DECIDES its test layers (`test_layers`) and none of its obligations
    is at the acceptance layer — the card gives QA nothing to prove, so no row is the right count."""
    if not contract or not contract.get("test_layers"):
        return False
    from core.test_obligations import obligations
    return not any(o.acceptance for o in obligations(contract))


def _validate_saved_csv(issue_key: str, contract: dict = None) -> tuple:
    """Gate-2 evidence: run Athena's CURRENT row validators over the CSV she saved on disk.
    Returns (errors, rows). Missing file / unreadable → ([], []) — evidence unavailable is not
    a rejection (the save-time gates already ran); only real validator errors block.
    `contract` enables the error-path checks, which need the declared status+detail to match."""
    import csv as _csv
    # Athena's workspace = {qa-repo-name}_Athena — derive from QA_REPO_URL directly (Themis's own
    # AGENT_WORKSPACE would resolve with agent name "Themis" / the dev repo).
    qa_repo = settings.QA_REPO_URL.split("@")[-1].split("/")[-1].replace(".git", "")
    path = os.path.join(settings.BASE_WORKSPACE_DIR, f"{qa_repo}_Athena",
                        "test_designs", f"{issue_key}.csv")
    if not os.path.isfile(path):
        return [], []
    try:
        with open(path, encoding="utf-8") as f:
            rows = list(_csv.DictReader(f))
    except (OSError, UnicodeDecodeError) as e:
        return [f"saved CSV unreadable: {e}"], []
    if not rows:
        # a card whose contract DECIDES no acceptance obligation may leave its file with the header
        # only (ONODE-80, 19 Dec 2026: its one row retired); for any other card no row is a gap
        if _no_acceptance_layer(contract):
            return [], []
        return [f"saved CSV at {path} has no data rows"], []
    return _row_validator_errors(issue_key, rows, contract), rows


def _athena_csv_path(key: str) -> str:
    """The CSV of `key` on Athena's disk (her branch) — her workspace is {qa-repo}_Athena."""
    qa_repo = settings.QA_REPO_URL.split("@")[-1].split("/")[-1].replace(".git", "")
    return os.path.join(settings.BASE_WORKSPACE_DIR, f"{qa_repo}_Athena", "test_designs", f"{key}.csv")


def _row_validator_errors(issue_key: str, rows: list, contract: dict = None) -> list:
    """Athena's CURRENT row validators over `rows` of test_designs/<issue_key>.csv, judged
    against THAT card's contract. [] when the validators themselves cannot run."""
    try:
        from agents.athena.agent import (_acceptance_errors, _validate_covers,
                                         _validate_error_contract, _validate_error_coverage,
                                         _validate_parallel_safe, _validate_row_schema,
                                         _validate_no_schema_change,
                                         _validate_rows, _validate_constraint_rows,
                                         _validate_mock_paths)
        errors = list(_validate_rows(rows)) + list(_validate_row_schema(f"{issue_key}.csv", rows))
        # the same acceptance-layer rules Athena's save enforces — two gates that disagree leave
        # the designer no CSV that passes both (ONODE-10)
        errors += list(_validate_covers(f"{issue_key}.csv", rows, contract))
        errors += list(_validate_parallel_safe(rows))
        errors += list(_validate_no_schema_change(rows))
        errors += list(_validate_constraint_rows(rows, contract))
        errors += list(_validate_mock_paths(f"{issue_key}.csv", rows, contract))
        # The error-path checks were missing here, so the reviewer never saw them: a CSV that
        # covers NO declared error (PLRS-22 — seven cases, all Positive) reached APPROVE because
        # coverage was left to the advisory LLM, which by design cannot block. Both checks are
        # deterministic against the contract's own status+detail, so they belong in the evidence
        # pass alongside the others.
        contract_errors = (contract or {}).get("error_contract") or []
        if contract_errors:
            errors += list(_validate_error_contract(rows, contract_errors, contract))
            errors += list(_validate_error_coverage(rows, _acceptance_errors(contract, contract_errors)))
    except Exception as e:  # validator infra must never fake a rejection
        logger.warning(f"gate-2 CSV validation unavailable: {e}")
        return []
    return errors


def _validate_amend_scope(issue_key: str, contract: dict) -> list:
    """review.amend_scope (6 Nov 2026): every CSV the test-design branch carries — the card's own
    and each card its contract's `modifies.cards` names — changed ONLY the rows a contract
    declares, and an amended row of another card still passes THAT card's validators (its
    error_contract, its Covers). Why: ONODE-23's UNIQUE txn_id turned ONODE-12's and ONODE-16's
    delivered suites red; the only way to amend them was a revision round per card, and each was
    refused because the other was still red. Now the changing card's own Athena amends them, in
    this PR, and the reviewer checks the blast radius file by file. Fails OPEN when origin/main
    cannot be read (no baseline is not evidence of a rewrite)."""
    import csv as _csv
    from core.amend_scope import allowed_cases, cross_cards
    from core.artifact_diff import check_amend_scope, delivered_rows, diff_by_key, rows_by_case_id
    errors = []
    try:
        from agents.athena.agent import _without_covers
    except Exception:  # noqa: BLE001
        return errors
    ws = os.path.dirname(os.path.dirname(_athena_csv_path(issue_key)))
    targets = [(issue_key, None)] + sorted(cross_cards(contract).items())
    for key, declared_ids in targets:
        path = _athena_csv_path(key)
        if not os.path.isfile(path):
            if declared_ids:
                errors.append(f"{key}: the contract amends {declared_ids} but test_designs/{key}.csv "
                              f"is not on the test-design branch")
            continue
        try:
            with open(path, encoding="utf-8") as f:
                rows = list(_csv.DictReader(f))
        except (OSError, UnicodeDecodeError) as e:
            errors.append(f"{key}: saved CSV unreadable: {e}")
            continue
        prev, found = delivered_rows(ws, f"test_designs/{key}.csv")
        d = (diff_by_key(rows_by_case_id(_without_covers(prev)), rows_by_case_id(_without_covers(rows)))
             if found else None)
        if declared_ids:   # another card's rows: still that card's contract that judges them —
            # and only what the AMENDMENT introduced. ONODE-29's first live cross-card round
            # (7 Nov 2026): the whole ONODE-8 file re-validated under today's rules refused the round
            # on 23 legacy rows nobody touched; the first fix judged the changed rows ALONE, and the
            # file-level Covers check then said every other ONODE-16 id was uncovered (r8, three
            # rounds). The validators run over the whole file, twice — the branch's and the
            # delivered one — and an error the delivered file already had is not the amendment's.
            other = get_design_contract(key) if isinstance(get_design_contract(key), dict) else None
            from core.artifact_diff import delta_errors
            errors += [f"{key}: {e}" for e in delta_errors(lambda rs: _row_validator_errors(key, rs, other),
                                                            prev if found else None, rows)]
        if d is None:
            continue
        allowed = allowed_cases(key, issue_key, get_design_contract)
        errors += [f"{key}: {p}" for p in check_amend_scope(d, allowed)]
        unchanged = [tc for tc in (declared_ids or [])
                     if tc not in d["modified"] and tc not in d["added"] and tc not in d["removed"]]
        if unchanged:
            # Unchanged on this branch is fine when the amendment is ALREADY on origin/main (ONODE-29
            # r15 — ONODE-16's rows were amended and merged in an earlier round, the declaration
            # stayed, and the unchanged rows refused the round). It is a gap when nobody ever made
            # it: ONODE-60 (16 Nov 2026) declared ONODE-12 TC-004, Athena left the row as delivered,
            # this check said "not a gap", and the missing amendment "showed up red in the suite" —
            # after the merge, as an APP DEFECT sent to a developer who could only refuse it.
            # The record decides: has a commit of THIS card touched that file on origin/main?
            amended = _amended_on_main(ws, key, issue_key)
            if amended is False:
                errors.append(
                    f"{key}: the contract declares {unchanged} in modifies.cards and "
                    f"test_designs/{key}.csv still has them as delivered — no commit of {issue_key} has "
                    f"touched that file on origin/main and this branch does not change them. Amend exactly "
                    f"those rows in test_designs/{key}.csv to what {issue_key}'s contract now makes true "
                    f"(that save is allowed by modifies.cards), in this same branch.")
            else:
                logger.info(f"ℹ️ {key}: {unchanged} declared in modifies.cards and unchanged vs origin/main — "
                            + ("already amended on origin/main by this card" if amended
                               else "git could not say whether it was delivered") + "; not a gap")
    return errors


def _amended_on_main(ws: str, file_key: str, changing_key: str):
    """True when a commit whose subject names `changing_key` has touched test_designs/<file_key>.csv
    on origin/main, False when none has, None when git cannot say (never a refusal by itself)."""
    from core.amend_scope import csv_amended_on_main
    return csv_amended_on_main(ws, file_key, changing_key, fetch=True)


@_logged("tests")
def review_tests(issue_key: str) -> dict:
    """Review Athena's test cases against the Design Contract (boundaries, errors, examples)."""
    issue_key = issue_key.strip().upper()
    settings.CURRENT_AGENT_NAME = "Themis"
    contract = get_design_contract(issue_key)
    cases = _fetch_test_cases(issue_key)
    from core.gate_verdicts import seen as _seen
    _seen(cases)

    if not contract:
        return _result("tests", {"verdict": "REJECT", "gaps": ["no Design Contract to check tests against"],
                                 "summary": "no contract"})
    # A test-maintenance card (ONODE-38, 8 Nov 2026: make the txn_id ONODE-8/ONODE-12's mocks hand
    # out each test's own) has no acceptance obligation and no CSV of its own — its deliverable is
    # other cards' amended rows, which the amend-scope pass below judges file by file. The minimum
    # applies to a card that has its own acceptance layer.
    from core.amend_scope import cross_cards as _cross_cards
    from core.test_obligations import obligations as _obligations
    from core.amend_scope import is_maintenance_card
    maintenance_only = is_maintenance_card(contract)
    # The minimum is a floor for a contract that says nothing about its layers. A contract with
    # obligation ids says exactly what QA must prove: when it has ONE acceptance id, one row is the
    # whole acceptance layer, and Athena's own gate refuses a row that cites anything else.
    # ONODE-69 (16 Nov 2026: a refactor — the app stops creating its tables — whose only QA-visible
    # obligation is "the API behaves as before") saved 1 row, then 2; this check answered "need >=
    # 3" three times with identical gaps and the chain stopped for a person. Coverage of every
    # acceptance id is judged below (the Covers rules); the count never outranks it.
    _acc = [o for o in _obligations(contract) if o.acceptance]
    need = min(MIN_TEST_CASES, len(_acc)) if _acc else MIN_TEST_CASES
    # a contract that sets its layers and puts NOTHING at acceptance asks QA for no row at all
    # (ONODE-80, 19 Dec 2026: a dependency bump; its one stray row retired, "need >= 3" refused it)
    if _no_acceptance_layer(contract):
        need = 0
    if len(cases) < need and not maintenance_only:
        return _result("tests", {"verdict": "REJECT",
                                 "gaps": [f"only {len(cases)} test case(s) synced for {issue_key} "
                                          f"(need >= {need}) — Athena must design + sync tests first"],
                                 "summary": "too few test cases"})

    # EVIDENCE PASS (deterministic → allowed to hard-block): re-run Athena's own row validators
    # on the CSV she actually saved. Not redundant with save-time gates — the rule set evolves
    # per card (the SQL-in-URL rule was born AFTER a CSV had already passed save on PLRS-24, and
    # gate 2 approved it seeing only case TITLES). Re-checking here means every CSV meets
    # TODAY's rules before Hephaestus builds against it.
    csv_errors, checked_rows = _validate_saved_csv(issue_key, contract)
    if csv_errors:
        return _result("tests", {
            "verdict": "REJECT",
            "gaps": [f"machine validation of the saved CSV failed ({len(csv_errors)} error(s)); "
                     f"first: {csv_errors[0][:300]}"] + [e[:200] for e in csv_errors[1:5]],
            "summary": f"saved CSV fails current row validators ({len(csv_errors)} errors)"})
    # review.amend_scope: the blast radius of EVERY CSV on the branch, own and other cards'
    scope_errors = _validate_amend_scope(issue_key, contract)
    if scope_errors:
        return _result("tests", {
            "verdict": "REJECT",
            "gaps": [f"amend scope: {len(scope_errors)} problem(s); first: {scope_errors[0][:300]}"]
                    + [e[:200] for e in scope_errors[1:5]],
            "summary": f"delivered test cases changed outside what the contracts declare ({len(scope_errors)})"})

    # Coverage completeness stays a judgement call. The LLM ADVISES on it but can NOT hard-block:
    # a flaky judge that false-rejects real coverage is worse than none (same pattern as
    # review_design). It now sees the actual Steps/Expected — titles alone hid PLRS-24's broken
    # query strings from it entirely.
    advice = _judge(_skill("30-test-review.md"), _test_review_context(contract, checked_rows, cases))
    approved = {"verdict": "APPROVE", "gaps": [],
                "summary": f"{len(cases)} test cases present & synced" +
                           (f"; advisory: {advice['summary']}" if advice["verdict"] != "APPROVE"
                            and advice.get("summary") else "")}
    res = _result("tests", approved)
    res["_advice"] = advice   # recorded as the LLM advisor's own verdict (core/gate_verdicts), then dropped
    if advice["verdict"] != "APPROVE" and advice.get("gaps"):  # non-blocking coverage notes
        res["advisory"] = advice["gaps"]
        logger.info(f"Themis[tests] advisory (non-blocking): {advice['gaps']}")
        # review.rows_agree_with_contract: a note that names a ROW of this CSV goes to the test
        # designer (the chain decides once per card, under the project's policy) — until 18 Nov 2026
        # it stopped here, in a log, and ONODE-66's TC-006 cost a QA round to find again.
        from core.advisor_notes import row_notes as _row_notes
        res["row_notes"] = _row_notes(advice["gaps"], checked_rows)
    return res


# --- checkpoint 3: code ------------------------------------------------------

# --- checkpoint 3 deterministic layer (SCRUM-56) ----------------------------
# The contract's LITERAL strings are the one thing about code a validator can judge without
# understanding it: every error detail and html anchor is asserted VERBATIM downstream (deploy
# smoke, Athena's cases, the robot suite) — code that paraphrases one is red across the board
# however good it looks. Endpoint surface is deliberately NOT checked here: router prefixes make
# a static path check guess-y, and Hermes's _surface_check probes the LIVE app at deploy.

# every code extension a stack's toolchain counts as source (core/toolchain) + markup. Until
# 2 Nov 2026 this was (.py .html .jinja .jinja2 .js): on a TypeScript repo (ONODE) every contract
# string lived in a .ts file the gate never opened, so it would report each one as MISSING.
from core.toolchain import _SOURCE_EXTS as _CODE_EXTS  # noqa: E402
_GATE3_EXTS = tuple(dict.fromkeys(_CODE_EXTS + (".html", ".jinja", ".jinja2")))
_GATE3_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "site-packages",
                    "dist", "coverage"}
# black splits long strings into implicit concatenation ("No driver " "linked…") — collapse the
# quote juxtaposition and all whitespace runs before searching, or every wrapped string false-fails
_QUOTE_JUXT_RE = re.compile(r"[\"']\s*[\"']")
_WS_RUN_RE = re.compile(r"\s+")
_PLACEHOLDER_RE = re.compile(r"\{[^{}]*\}")


def _hephaestus_workspace() -> str:
    """The checkout under review (Hephaestus's). CURRENT_AGENT_NAME is thread-local and this
    save/restore stays on one thread, so Themis's identity is intact afterwards."""
    prev = settings.CURRENT_AGENT_NAME
    try:
        settings.CURRENT_AGENT_NAME = "Hephaestus"
        return settings.AGENT_WORKSPACE
    finally:
        settings.CURRENT_AGENT_NAME = prev


_TAG_RE = re.compile(r"<[^>]+>")


def _workspace_haystack(ws: str) -> list:
    """[(relpath, normalized_source)] for every reviewable file, vendor trees skipped.

    Markup files get a SECOND, tag-stripped entry: the contract's anchors describe RENDERED text,
    and a tag in the middle of a sentence (`ลองจองจากหน้า <a href=…>sandbox</a> ก่อน`) is invisible
    on the page but breaks a source-verbatim search (found live on PLRS-89). The raw entry stays
    too — `value="13.75"`-style anchors live inside the tags the stripped view removes."""
    out = []
    for root, dirs, files in os.walk(ws):
        dirs[:] = [d for d in dirs if d not in _GATE3_SKIP_DIRS]
        for f in files:
            if not f.endswith(_GATE3_EXTS):
                continue
            p = os.path.join(root, f)
            try:
                if os.path.getsize(p) > 2_000_000:
                    continue
                with open(p, encoding="utf-8", errors="ignore") as fh:
                    text = fh.read()
            except OSError:
                continue
            rel = os.path.relpath(p, ws)
            out.append((rel, _WS_RUN_RE.sub(" ", _QUOTE_JUXT_RE.sub("", text))))
            if f.endswith((".html", ".jinja", ".jinja2")):
                out.append((rel, _WS_RUN_RE.sub(" ", _TAG_RE.sub(" ", text))))
    return out


def _searchable_fragment(literal: str):
    """What we can honestly search for. A placeholder ({name}) renders dynamically, so use the
    longest literal fragment around it; nothing >= 6 chars left → unverifiable → None."""
    if not isinstance(literal, str) or not literal.strip():
        return None
    if _PLACEHOLDER_RE.search(literal):
        best = max((f.strip() for f in _PLACEHOLDER_RE.split(literal)), key=len, default="")
        return best if len(best) >= 6 else None
    return literal.strip()


def _contract_literals(contract: dict) -> list:
    """(kind, string) pairs the shipped code must contain verbatim."""
    lits = []
    for e in contract.get("error_contract") or []:
        if isinstance(e, dict) and isinstance(e.get("body"), dict):
            d = e["body"].get("detail")
            if isinstance(d, str) and d.strip():
                lits.append(("error detail", d))

    def _anchors(node):
        if not isinstance(node, dict):
            return []
        got = node.get("html_contains")
        if not got and isinstance(node.get("body"), dict):
            got = node["body"].get("html_contains")
        if isinstance(got, str):
            got = [got]
        return [a for a in got or [] if isinstance(a, str) and a.strip()]

    nodes = [contract.get("success")]
    nodes += [ep.get("success") for ep in contract.get("endpoints") or [] if isinstance(ep, dict)]
    nodes += [w.get("expected") for w in contract.get("worked_examples") or [] if isinstance(w, dict)]
    seen = set()
    for node in nodes:
        for a in _anchors(node):
            if a not in seen:
                seen.add(a)
                lits.append(("html anchor", a))
    return lits


def _data_borne(contract: dict) -> str:
    """The contract's own DATA (seeds + example inputs), as one searchable string. An anchor that
    is really seeded/echoed data ('Central Plaza' — a lot name from the example's input) renders
    from the DB or the request, so the CODE is not required to contain it (PLRS-49 false reject)."""
    parts = [json.dumps(contract.get("setup") or "", ensure_ascii=False),
             json.dumps(contract.get("teardown") or "", ensure_ascii=False)]
    for w in contract.get("worked_examples") or []:
        if isinstance(w, dict) and "input" in w:
            parts.append(json.dumps(w["input"], ensure_ascii=False))
    return " ".join(parts)


def _dynamic_render_hit(norm: str, hay: list):
    """Second chance for anchors whose middle/edge is rendered at runtime: `ลานจอด: 3` ships as
    `ลานจอด: {{ n }}`, `start_at must be an ISO…` as f'{field} must be…'. Accept the LONGEST
    prefix or suffix (>= 6 chars) found in any file. Deliberately biased to false-PASS: a gate
    REJECT must be certain, and whatever slips through still faces the LLM, the deploy smoke and
    the robot suite. Returns (path, matched_fragment) or (None, None)."""
    for k in range(len(norm) - 1, 5, -1):
        pre, suf = norm[:k], norm[-k:]
        for path, text in hay:
            if pre in text:
                return path, pre
            if suf in text:
                return path, suf
    return None, None


def _code_rules_gate(contract: dict, workspace: str = None):
    """Deterministic gate-3 layer. Returns (ran, gaps, verified).
    ran=False → could not check (no workspace / nothing literal in the contract) — fall through
    to the LLM alone, never block on our own infrastructure (same fail-open as schema_gate)."""
    ws = workspace or _hephaestus_workspace()
    if not ws or not os.path.isdir(ws):
        return False, [], []
    lits = _contract_literals(contract)
    if not lits:
        return False, [], []
    hay = _workspace_haystack(ws)
    if not hay:
        return False, [], []
    data = _data_borne(contract)
    gaps, verified = [], []
    for kind, lit in lits:
        frag = _searchable_fragment(lit)
        if frag is None:
            continue  # all-placeholder — nothing literal to hold the code to
        norm = _WS_RUN_RE.sub(" ", frag)
        hit = next((path for path, text in hay if norm in text), None)
        if hit is not None:
            verified.append(f"{kind} {frag[:60]!r} found in {hit}")
            continue
        if norm in data:
            verified.append(f"{kind} {frag[:60]!r} is the contract's own seeded/echoed data — "
                            f"rendered from the DB/request, not required in code")
            continue
        if len(norm) < 6:
            # '3/10'-style occupancy counters: fully rendered at runtime, nothing searchable —
            # skipping (not gapping) keeps the REJECT trustworthy; the smoke/robot assert it live
            verified.append(f"{kind} {frag!r} NOT verified — too short/dynamic for a static "
                            f"search, the LLM review and the deploy smoke own this one")
            continue
        path, part = _dynamic_render_hit(norm, hay)
        if path is not None:
            verified.append(f"{kind} {frag[:60]!r} matched up to a dynamic part "
                            f"({part[:40]!r} in {path})")
            continue
        gaps.append(
            f"{kind} must ship VERBATIM but appears nowhere in the code: {lit!r}"
            + (f" (searched for its literal fragment {frag!r})" if frag != lit else "")
            + ". The deploy smoke, Athena's cases and the robot suite all assert this exact "
              "string — a paraphrase goes red across the board. Emit it exactly as the "
              "contract spells it.")
    return True, gaps, verified


@_logged("code")
def review_code(issue_key: str, changes: str) -> dict:
    """Review a code change (diff / summary of edited files) against the Design Contract."""
    issue_key = issue_key.strip().upper()
    settings.CURRENT_AGENT_NAME = "Themis"
    contract = get_design_contract(issue_key)
    from core.gate_verdicts import seen as _seen
    _seen(changes)

    if not contract:
        return _result("code", {"verdict": "REJECT", "gaps": ["no Design Contract to check code against"],
                                "summary": "no contract"})
    if not (changes or "").strip():
        return _result("code", {"verdict": "REJECT", "gaps": ["no code change provided to review"],
                                "summary": "empty change"})

    # A TEST-MAINTENANCE card's app-repo PR is its contract: what it delivers (other cards' QA rows and
    # specs) is written by Athena and Artemis in the QA repo, before and after this merge. ONODE-96
    # (24 Dec 2026): the LLM reviewer looked for test_designs/ONODE-16.csv in the app diff, did not
    # find it, rejected, and the chain handed the card to a person. Decided by the machine: contract
    # files (and tests) only = approve; any source file = reject, named.
    try:
        from core.amend_scope import is_maintenance_card as _maint
        _is_maint = _maint(contract)
    except Exception:  # noqa: BLE001
        _is_maint = False
    import re as _rm
    from core.contract_store import contract_dir_rel as _cdr
    changed = _rm.findall(r"^diff --git a/(\S+) b/", changes, _rm.M)
    contract_files = [f for f in changed if f.startswith(_cdr() + "/")]
    test_files = [f for f in changed if f not in contract_files and _is_test_path(f)]
    if _is_maint and changed:
        other = [f for f in changed if f not in contract_files and f not in test_files]
        if other:
            return _result("code", {"verdict": "REJECT", "gaps": [
                f"a test-maintenance card changes no application file, but this diff touches {other[:8]} — "
                f"its deliverable is other cards' QA rows and specs, amended in the QA repo"],
                "summary": "maintenance card with application changes"})
        return _result("code", {"verdict": "APPROVE", "gaps": [], "summary": (
            f"test-maintenance card: this PR carries its contract{' and tests ' + str(test_files[:4]) if test_files else ''}; "
            f"the rows and specs it amends live in the QA repo (Athena's save, Artemis's round) — machine-verified, "
            f"no application file changed")})
    # rules-as-code first: literal strings are checkable without an LLM, and a missing one is a
    # certain downstream red — REJECT deterministically, with the exact string to emit.
    ran, gaps, verified = _code_rules_gate(contract)
    if ran and gaps:
        return _result("code", {"verdict": "REJECT", "gaps": gaps,
                                "summary": "rules-as-code: contract literals missing from the code"})

    machine = ""
    if verified:
        machine = ("MACHINE-VERIFIED ALREADY (do not spend judgement re-checking these):\n- "
                   + "\n- ".join(verified[:20]) + "\n\n")
    # cap via the same knob as the code.ready event — an honest reviewer REJECTs a diff it cannot
    # fully see, so a hardcoded 6000 turned every real [WEB] diff into "cannot verify" (PLRS-103)
    # a contract-only diff is a design revision of code an earlier PR delivered — say so in
    # words the reviewer cannot miss (ONODE-12 round 3: rejected as "implements nothing", and the
    # developer "fixed" it by reverting the contract)
    import re as _re
    from core.contract_store import contract_dir_rel
    changed = _re.findall(r"^diff --git a/(\S+) b/", changes, _re.M)
    scope = ""
    contract_files = [f for f in changed if f.startswith(contract_dir_rel() + "/")]
    test_files = [f for f in changed if f not in contract_files and _is_test_path(f)]
    if changed and all(f.startswith(contract_dir_rel() + "/") for f in changed):
        scope = ("SCOPE: this change revises ONLY the design contract "
                 f"({', '.join(changed[:4])}); the code it describes is already on the branch from an "
                 "earlier PR. Judge that code against the REVISED contract.\n\n")
    elif contract_files and len(contract_files) + len(test_files) == len(changed) and _card_merged_before(issue_key):
        # ONODE-31 r2 (8 Nov 2026): a revision that moved E13 to unit came with one new unit test;
        # the note above did not fire (not ONLY the contract), and gate 3 rejected the round for
        # "source changes not shown" — source PR #49/#50 had merged an hour earlier.
        scope = ("SCOPE: this change revises the design contract and tests only "
                 f"({', '.join(changed[:6])}); this card's source was DELIVERED by an earlier merged PR "
                 "and is on main, so it is not in this diff by design. Judge the contract change and the "
                 "tests against the REVISED contract; do not ask for source changes that already "
                 "shipped.\n\n")
    elif changed and _card_merged_before(issue_key):
        # ONODE-53 r5 (9 Nov 2026): a follow-up round that only hid the buy button on success was
        # rejected for "does not implement the danger-soft alert / success-soft card" — the restyle
        # had merged in PR #69 two rounds before, so it was on main and not in this diff.
        scope = ("SCOPE: this is a FOLLOW-UP round on a card whose earlier PR(s) already MERGED — the rest of "
                 "the card's code is on main and not in this diff by design. Judge what THIS diff changes "
                 "against the contract (does it break or contradict anything, does it do what the round was "
                 "sent back for); never reject it for behaviour that is simply absent from the diff.\n\n")
    # A revision that changes only how the contract is TESTED (layers, the rows it declares, the
    # id map) — no rule, example, error or endpoint — asks nothing of the delivered code, and an
    # LLM shown a contract-only diff keeps answering "the code is not in the diff" (ONODE-23,
    # 8 Nov 2026: E11 → unit + TC-014/TC-015 declared, rejected twice). Decided by the machine.
    keys = _contract_change_keys(issue_key) if contract_files and len(contract_files) + len(test_files) == len(changed) else None
    if keys is not None and keys and keys <= BOOKKEEPING_KEYS:
        return _result("code", {"verdict": "APPROVE", "gaps": [],
                                "summary": f"bookkeeping revision of delivered code — only {sorted(keys)} changed "
                                           f"(machine-verified against origin/main); no behaviour to review"})
    ctx = (f"DESIGN CONTRACT (JSON):\n{_contract_text(contract)}\n\n"
           f"{scope}{machine}CODE CHANGE:\n{changes[:settings.THEMIS_GATE3_DIFF_CAP]}")
    return _result("code", dict(_judge(_skill("40-code-review.md"), ctx), engine="llm"))


# contract keys that say how the contract is TESTED, never what the code does
BOOKKEEPING_KEYS = frozenset({"test_layers", "modifies", "obligation_ids", "notes"})


def _contract_change_keys(issue_key: str):
    """The top-level contract keys the card's branch changes against origin/main, read in the
    developer's clone (where gate 3's diff comes from). None when either side cannot be read."""
    import subprocess
    try:
        from core.contract_store import contract_dir_rel
        ws = settings.workspace_for("Hephaestus", issue_key)
        rel = f"{contract_dir_rel()}/{issue_key}.json"
        from core.tools.git_ops import fetch_origin
        fetch_origin(ws, timeout=60)
        old = subprocess.run(["git", "show", f"origin/main:{rel}"], cwd=ws, capture_output=True,
                             text=True, encoding="utf-8", timeout=30)
        new = subprocess.run(["git", "show", f"HEAD:{rel}"], cwd=ws, capture_output=True,
                             text=True, encoding="utf-8", timeout=30)
        if old.returncode != 0 or new.returncode != 0:
            return None
        a, b = json.loads(old.stdout), json.loads(new.stdout)
    except Exception:  # noqa: BLE001 — unreadable = the reviewer decides, as before
        return None
    return {k for k in set(a) | set(b) if a.get(k) != b.get(k)}


def _is_test_path(path: str) -> bool:
    p = str(path or "").replace("\\", "/").lower()
    name = p.rsplit("/", 1)[-1]
    return (p.startswith(("tests/", "test/")) or "/tests/" in p or "/__tests__/" in p
            or ".test." in name or ".spec." in name or name.startswith("test_"))


def _card_merged_before(issue_key: str) -> bool:
    """Has an earlier Hephaestus PR for this card already merged? (fail-closed: unknown = no)"""
    try:
        from a2a.choreography import _card_code_merged
        return _card_code_merged(str(issue_key or "").strip().upper())
    except Exception:  # noqa: BLE001
        return False


def needs_ui(issue_key: str) -> bool:
    """A UI card whose published contract has no `ui` section yet — Iris goes before gate 1."""
    from core import ui_contract as _uc
    contract = get_design_contract(issue_key) or {}
    if not contract:
        return False
    return _uc.is_ui_card(contract, issue_key) and not (isinstance(contract.get("ui"), dict) and contract["ui"])


# --- card status: Themis moves the card, because Themis is the one who holds the verdict ------

CARD_STATUS = {"building": "In Progress",   # gate 1 passed: Athena + Hephaestus start
               "review": "In Review",       # a PR exists and gate 3 looked at it
               "done": "Done"}              # QA green on the deployed, merged code


def card_readiness(issue_key: str, post: bool = True) -> dict:
    """Gate 0 — is the card ready to be designed? (core/card_ready.py, OLY-47, 15 Nov 2026)

    Runs before Prometheus on a card's FIRST design round only: a revision, an Aegis fix card and a
    card whose contract is already published were ready once by definition. No LLM, no token spent.
    enforce = the chain does not start and the card gets a comment saying what to add; advisory =
    the comment, and the chain goes on; off = nothing. Jira not answering never blocks.
    {ready, mode, missing, open_questions, comment}"""
    from core.card_ready import check, report
    from core.policy import mode_for
    mode = mode_for("review.card_ready", issue_key)
    if mode == "off":
        return {"ready": True, "mode": mode, "missing": [], "open_questions": [], "comment": ""}
    try:
        from core.tools.jira_ops import _jira_api
        status, body = _jira_api("GET", f"{settings.JIRA_URL}/rest/api/3/issue/{issue_key}"
                                        f"?fields=summary,description,issuetype")
        if status != 200 or not isinstance(body, dict):
            logger.warning(f"🚦 {issue_key}: card readiness skipped — Jira answered {status}")
            return {"ready": True, "mode": mode, "missing": [], "open_questions": [], "comment": ""}
        f = body.get("fields") or {}
        from core.tools.jira_ops import _adf_to_text
        from core.roles import declared_project
        cfg = (declared_project(issue_key) or {}).get("card_ready") or {}
        res = check(f.get("summary") or "", _adf_to_text(f.get("description")) if f.get("description") else "",
                    (f.get("issuetype") or {}).get("name", ""), cfg)
    except Exception as e:  # noqa: BLE001 — gate 0 is advice about the card, never a crash of the chain
        logger.warning(f"🚦 {issue_key}: card readiness skipped — {e}")
        return {"ready": True, "mode": mode, "missing": [], "open_questions": [], "comment": ""}
    comment = report(issue_key, res)
    if not res["ready"]:
        from core.guard_fires import fired   # OLY-52
        fired("review.card_ready", "block" if mode == "enforce" else "advisory", key=issue_key)
    from core import gate_verdicts as _gv   # OLY-51: gate 0's verdict, on the card text it read
    _gv.record(issue_key, "gate0", bool(res["ready"]), "code", check="card-ready", blocking=mode == "enforce",
               reasons=list(res["missing"]) + list(res["open_questions"]),
               artifact=f"{f.get('summary') or ''}\n{f.get('description') or ''}", mode=mode)
    if comment and post:
        try:
            from core.tools.jira_ops import add_issue_comment
            add_issue_comment(issue_key, comment if mode == "enforce" else
                              comment.replace("Olympus ยังไม่เริ่ม chain (ยังไม่ได้ใช้ token)",
                                              "chain เดินต่อ (โหมด advisory)", 1))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"🚦 {issue_key}: readiness comment not posted — {e}")
    return {"ready": res["ready"] or mode != "enforce", "mode": mode, "missing": res["missing"],
            "open_questions": res["open_questions"], "comment": comment}


def advance_card(issue_key: str, stage: str) -> dict:
    """Move the Jira card to the status the chain has reached, then refresh the KB's copy of it.

    Found 5 Nov 2026: every ONODE card delivered since 2 Nov — merged, deployed, QA green — still
    read "To Do". Nothing in the chain had ever moved a card, and the status sync copied the stale
    board into the KB every 30 minutes, so Apollo answered "what is done?" from a board on which
    nothing was. Best-effort: a Jira hiccup is logged and never fails a gate; the daemon's status
    sync catches the KB up later either way."""
    from core.tools.jira_ops import transition_issue, design_subtask_key
    status = CARD_STATUS[stage]
    try:
        res = transition_issue(issue_key, status)
    except Exception as e:  # noqa: BLE001 — the verdict is the record; the board is a view of it
        res = {"success": False, "error": str(e)[:200]}
    if not res.get("success"):
        print(f"⚠️ {issue_key}: card not moved to {status}: {res.get('error')}")
        return res
    if not res.get("unchanged"):
        print(f"📌 {issue_key}: {res.get('from')} → {res['to']}")
        refresh_kb_status(issue_key)
    # the Design Contract subtask is Prometheus's deliverable; gate 1 PASS means it is done —
    # every stage past gate 1 closes it, so a card entering the chain later still gets it right
    try:
        sub = design_subtask_key(issue_key)
        if sub:
            sres = transition_issue(sub, "Done")
            if sres.get("success") and not sres.get("unchanged"):
                print(f"📌 {sub} (design subtask): {sres.get('from')} → Done")
                refresh_kb_status(sub)
            elif not sres.get("success"):
                print(f"⚠️ {sub}: design subtask not closed: {sres.get('error')}")
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ {issue_key}: design subtask lookup failed: {str(e)[:120]}")
    return res


def refresh_kb_status(issue_key: str) -> None:
    try:
        from tools.sync_ticket_status import refresh_one
        print(f"   KB: {refresh_one(issue_key)}")
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ {issue_key}: KB status not refreshed ({str(e)[:120]}); the daemon's sync will")


# --- runner entrypoint ------------------------------------------------------

def run_themis_task(task: str) -> str:
    """CLI/runner entry — defaults to a design review of the ticket key found in `task`."""
    import re
    settings.CURRENT_AGENT_NAME = "Themis"
    m = re.search(TICKET_KEY, (task or "").upper())
    if not m:
        return "Error: no Jira ticket key found in the task."
    res = review_design(m.group(0))
    return json.dumps(res, ensure_ascii=False, indent=2)
