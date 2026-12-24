# -*- coding: utf-8 -*-
"""tool.visual_design_fidelity — a new baseline follows the mockup's same state, and a screen that does
not is sent back to the developer (no LLM, no browser: the renderer and the VLM are stubbed).

ONODE-50 (9 Nov 2026): the error and the purchase result were plain run-on text where Iris's mockup has a
red-tinted box and a success card; the text review passed (every word was there) and the pictures were
merged as the reference. Checked live the same day: the three ONODE-50 pictures are refused with the right
differences, four ONODE-24 pictures that follow their mockup pass.

    python evals/test_design_fidelity.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILURES = []
os.environ["CHAIN_STATE_DIR"] = tempfile.mkdtemp(prefix="fid_chain_")  # dispute stores off the real logs/


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        FAILURES.append(name)


from core import visual_review as vr  # noqa: E402
import core.vlm_client as vlm  # noqa: E402
import core.design_system as ds  # noqa: E402

UI = {"screens": [{"id": "buy", "states": [
    {"name": "initial", "shows": ["ยืนยันซื้อ"]},
    {"name": "error:plate_required", "when": "X11", "via": "action", "shows": ["plate is required", "ยืนยันซื้อ"]},
    {"name": "success", "when": "B10", "via": "action", "shows": ["ซื้อสำเร็จ", "pass-101"]}]}]}
MOCK = ('<html><head></head><body><section data-state="initial">a</section>'
        '<section data-state="error:plate_required">b</section><section data-state="success">c</section></body></html>')

print("== 1. which state a picture shows ==")
check("by the row's Covers → the state's `when`", vr.state_for_case(UI, ["B10"]) == "success")
check("…else by the row's Screen shows texts (TC-013 covers B12, its state is tied to X11)",
      vr.state_for_case(UI, ["B12"], ["plate is required", "ยืนยันซื้อ"]) == "error:plate_required")
check("…nothing that fits → None (not judged)", vr.state_for_case(UI, ["E9"], ["nothing"]) is None)

print("\n== 2. the comparison, the VLM's JSON judged by code ==")
tmp = tempfile.mkdtemp(prefix="fid_")
shot = os.path.join(tmp, "ONODE-50-TC-018.png")
from PIL import Image  # noqa: E402
Image.new("RGB", (40, 30), (255, 255, 255)).save(shot)
rendered = []


def fake_render(html_path, png_path, width=1000, height=1400):
    rendered.append(open(html_path, encoding="utf-8").read())
    Image.new("RGB", (40, 30), (200, 255, 200)).save(png_path)
    return True


ds.render = fake_render
ANSWER = {"v": '{"matches": false, "differences": ["LEFT: success card / RIGHT: one run-on line"]}'}
vlm.describe_image = lambda data, prompt="": ANSWER["v"]
v = vr.design_fidelity(shot, MOCK, "success")
check("the mockup is rendered with only that state visible",
      rendered and 'data-state="success"]{display:block' in rendered[-1].replace(" ", "")
      and ':not([data-state="success"])' in rendered[-1])
check("a mismatch is ok=False with the differences", v["ok"] is False and "run-on" in v["differences"][0], v)
ANSWER["v"] = '{"matches": true, "differences": []}'
check("a match is ok=True", vr.design_fidelity(shot, MOCK, "success")["ok"] is True)
ANSWER["v"] = "I think they look similar."
check("an unreadable answer is ok=None — never a pass", vr.design_fidelity(shot, MOCK, "success")["ok"] is None)
check("a state the mockup does not have is not judged", vr.design_fidelity(shot, MOCK, "nope")["ok"] is None)

# ONODE-53 (9 Nov 2026): byte-identical pictures got different verdicts in one round — one read is a
# coin; the gate's answer is a majority of VISUAL_REVIEW_READS (3) reads, stopping when two agree
_MATCH = '{"matches": true, "differences": []}'
_MISS = '{"matches": false, "differences": ["LEFT: card / RIGHT: one line"]}'
_seq, _calls = [], []
vlm.describe_image = lambda data, prompt="": (_calls.append(1), _seq.pop(0) if _seq else _MATCH)[1]
_seq[:], _calls[:] = [_MATCH, _MATCH, _MISS], []
v = vr.design_fidelity(shot, MOCK, "success")
check("two reads agreeing settle it — the third is never asked", v["ok"] is True and len(_calls) == 2, (v, _calls))
_seq[:], _calls[:] = [_MATCH, _MISS, _MISS], []
v = vr.design_fidelity(shot, MOCK, "success")
check("a 1–2 split goes to the majority, with the majority's differences",
      v["ok"] is False and v["differences"] == ["LEFT: card / RIGHT: one line"] and len(_calls) == 3, (v, _calls))
_seq[:], _calls[:] = [_MATCH, "unreadable", _MISS], []
v = vr.design_fidelity(shot, MOCK, "success")
check("a reader that disagrees with itself (1–1, one unreadable) is ok=None — a person looks, never a pass",
      v["ok"] is None and "disagreed" in v["error"], v)
os.environ["VISUAL_REVIEW_READS"] = "1"
_seq[:], _calls[:] = [_MISS], []
check("VISUAL_REVIEW_READS=1 is one read, as before", vr.design_fidelity(shot, MOCK, "success")["ok"] is False and len(_calls) == 1)
os.environ.pop("VISUAL_REVIEW_READS")
vlm.describe_image = lambda data, prompt="": ANSWER["v"]

print("\n== 3. the machine line and its route ==")
ANSWER["v"] = '{"matches": false, "differences": ["LEFT: error box / RIGHT: plain text"]}'
dv = vr.review_design(tmp, ["ONODE-50-TC-018.png"], UI, MOCK, {"TC-018": ["B10"]})
line = vr.design_mismatch_line("ONODE-50", dv)
check("DESIGN MISMATCH names the card, the case, the state and the difference",
      line.startswith("DESIGN MISMATCH: ONODE-50: TC-018 (success)") and "plain text" in line, line)
from core.amend_scope import parse_design_mismatch  # noqa: E402
check("the chain parses it back from a summary", parse_design_mismatch("BLOCKED …\n" + line + "\nmore") == [line])

import a2a.choreography as ch  # noqa: E402
import agents.artemis.agent as ar  # noqa: E402
_orig = ar.run_artemis_task
ar.run_artemis_task = lambda task, **kw: "⛔ BLOCKED — the app does not follow its design.\n" + line
try:
    ch._DESIGN_MISMATCH_ROUNDS.clear()
    out = ch.on_deploy_done({"payload": {"issue_key": "ONODE-50"}})
    kinds = [e["type"] for e in out]
    rej = next((e for e in out if e["type"] == "code.rejected"), None)
    check("on_deploy_done: tests.failed + code.rejected to the developer, the differences and the mockup as gaps",
          kinds == ["tests.failed", "code.rejected"] and rej and line in rej["payload"]["gaps"]
          and any(".ui.html" in g for g in rej["payload"]["gaps"]), (kinds, rej))
    out = ch.on_deploy_done({"payload": {"issue_key": "ONODE-50"}})
    check("…once per card per process; the second time a person decides",
          [e["type"] for e in out] == ["tests.failed"], [e["type"] for e in out])
finally:
    ar.run_artemis_task = _orig

print("\n== 3b. a correct row the app fails goes to the developer (APP DEFECT, ONODE-53) ==")
from core.amend_scope import format_app_defects, parse_app_defects  # noqa: E402
dline = format_app_defects([{"card": "ONODE-53", "case_id": "TC-012", "row_expects": "Screen shows ['ราคา']",
                             "app_does": "textContent after innerHTML wipes the fields"}])
check("format/parse round-trip", parse_app_defects("x\n" + dline) == [dline], dline)
ar.run_artemis_task = lambda task, **kw: "⛔ red\n" + dline
try:
    ch._APP_DEFECT_ROUNDS.clear()
    out = ch.on_deploy_done({"payload": {"issue_key": "ONODE-53"}})
    rej = next((e for e in out if e["type"] == "code.rejected"), None)
    check("alone → tests.failed + code.rejected with the defect and the fake-DOM note",
          [e["type"] for e in out] == ["tests.failed", "code.rejected"] and dline in rej["payload"]["gaps"]
          and any("fake DOM" in g for g in rej["payload"]["gaps"]), out)
    check("…once per card per process", [e["type"] for e in ch.on_deploy_done({"payload": {"issue_key": "ONODE-53"}})]
          == ["tests.failed"])
    ch._APP_DEFECT_ROUNDS.clear()
    ch._CSV_DISPUTE_ROUNDS.clear()
    ar.run_artemis_task = lambda task, **kw: ("⛔ red\n" + dline + "\nCSV DISPUTE: ONODE-53: TC-009 — the row "
                                              "expects 'a'; the run shows 'b'")
    _pp = ch._persist_disputes
    ch._persist_disputes = lambda k, d: None
    try:
        out = ch.on_deploy_done({"payload": {"issue_key": "ONODE-53"}})
    finally:
        ch._persist_disputes = _pp
    check("with disputes → Athena first; the defect waits for the developer round her approval starts",
          [e["type"] for e in out] == ["tests.failed", "design.approved"] and ch._APP_DEFECTS.get("ONODE-53") == [dline],
          ([e["type"] for e in out], ch._APP_DEFECTS))
    ch._APP_DEFECTS.clear()
    check("…with a defect riding along, the round is NOT marked CSV-only", not ch._csv_only_rounds().get("ONODE-53"))

    # a dispute-only round: Athena corrects rows, the developer is not called (ONODE-53, 10 Nov 2026)
    ch._CSV_DISPUTE_ROUNDS.clear()
    ar.run_artemis_task = lambda task, **kw: ("⛔ red\nCSV DISPUTE: ONODE-53: TC-009 — the row expects 'a'; "
                                              "the run shows 'b'")
    _pp = ch._persist_disputes
    ch._persist_disputes = lambda k, d: None
    try:
        out = ch.on_deploy_done({"payload": {"issue_key": "ONODE-53"}})
    finally:
        ch._persist_disputes = _pp
    check("a dispute alone → Athena, and the round is marked CSV-only",
          [e["type"] for e in out] == ["tests.failed", "design.approved"] and ch._csv_only_rounds().get("ONODE-53"), out)
    import agents.hephaestus.agent as hp
    _hrun, _merged, _maint, _hdiff = hp.run_hephaestus_task, ch._card_code_merged, ch._maintenance_only, ch._hephaestus_diff
    called = []
    hp.run_hephaestus_task = lambda task, **kw: called.append(task) or "✅ done"
    ch._card_code_merged = lambda k: True
    ch._maintenance_only = lambda k: False
    try:
        out = ch.on_design_approved_hephaestus({"payload": {"issue_key": "ONODE-53"}})
        check("…its approval skips the developer: code.merged (already merged), no Hephaestus round",
              [e["type"] for e in out] == ["code.merged"] and out[0]["payload"].get("csv_only") and not called, (out, called))
        check("…and the mark is spent: the next hand-off runs him", not ch._csv_only_rounds().get("ONODE-53"))
        ch._mark_csv_only("ONODE-53")
        ch._card_code_merged = lambda k: False
        ch._hephaestus_diff = lambda k: ""
        ch.on_design_approved_hephaestus({"payload": {"issue_key": "ONODE-53"}})
        check("…but a card whose code is NOT merged yet still gets its developer round", len(called) == 1, called)
        # ONODE-97 (24 Dec 2026): a test-maintenance card's dispute round, contract PR merged
        ch._mark_csv_only("ONODE-53")
        ch._card_code_merged = lambda k: True
        ch._maintenance_only = lambda k: True
        _dcb = ch._deliver_contract_branch
        ch._deliver_contract_branch = lambda k, kind="maintenance": called.append("deliver") or []
        try:
            out = ch.on_design_approved_hephaestus({"payload": {"issue_key": "ONODE-53"}})
        finally:
            ch._deliver_contract_branch = _dcb
            ch._maintenance_only = lambda k: False
        check("…a maintenance card's CSV-only round goes on to deploy/QA, not to its merged contract PR",
              [e["type"] for e in out] == ["code.merged"] and "deliver" not in called, (out, called))
        ch._mark_csv_only("ONODE-53")
        _pt = __import__("agents.prometheus.agent", fromlist=["x"])
        _prun = _pt.run_prometheus_task
        _pt.run_prometheus_task = lambda task, **kw: "⛔ stub"
        # gate 0 reads (and on a refusal comments on) the real card: never from an eval
        import agents.themis.agent as _th
        _cr = _th.card_readiness
        _th.card_readiness = lambda k, post=True: {"ready": True, "missing": [], "open_questions": [], "mode": "off"}
        try:
            ch.on_design_requested({"payload": {"issue_key": "ONODE-53"}})
        finally:
            _pt.run_prometheus_task = _prun
            _th.card_readiness = _cr
        check("…and a design revision clears the mark (it may change code)", not ch._csv_only_rounds().get("ONODE-53"))
    finally:
        hp.run_hephaestus_task, ch._card_code_merged, ch._maintenance_only, ch._hephaestus_diff = _hrun, _merged, _maint, _hdiff
finally:
    ar.run_artemis_task = _orig

print("\n== 3c. a row that follows its design is not disputed; 'Execute SQL: None' runs nothing (ONODE-53) ==")
check("'Execute SQL: None' / 'None' / '—' are no SQL; a statement is",
      not any(ar._runs_sql(c) for c in ("Execute SQL: None", "Execute SQL: None.", "None", "execute sql — none", ""))
      and ar._runs_sql("Execute SQL: DELETE FROM passes WHERE plate = 'X'"))
import csv as _csv  # noqa: E402
_d = tempfile.mkdtemp(prefix="dispute_")
_p = os.path.join(_d, "ONODE-53.csv")
with open(_p, "w", encoding="utf-8", newline="") as _f:
    _w = _csv.DictWriter(_f, ["CaseID", "Steps", "ExpectedResult"])
    _w.writeheader()
    _w.writerow({"CaseID": "TC-012", "Steps": "Open GET /web/buy",
                 "ExpectedResult": "Screen shows ['ซื้อสำเร็จ', 'AB1234']; Screen hides ['ยืนยันซื้อ']"})
    _w.writerow({"CaseID": "TC-020", "Steps": "Open GET /web/buy",
                 "ExpectedResult": "Screen shows ['ซื้อสำเร็จ']; Screen hides ['ราคารวม']"})
_lc = ar._load_contract_for
ar._load_contract_for = lambda k: {"ui": {"screens": [{"states": [
    {"name": "success", "shows": ["ซื้อสำเร็จ", "AB1234"], "hides": ["ยืนยันซื้อ", "plate is required"]}]}]}}
try:
    check("a row whose shows/hides are the design's own state is the design — found",
          ar._row_is_the_design("ONODE-53", "TC-012", _p) == "success")
    check("…a row hiding a text the design does not hide is not",
          ar._row_is_the_design("ONODE-53", "TC-020", _p) == "")
finally:
    ar._load_contract_for = _lc

print("\n== 4. registered and declared ==")
from core.guardrails import REGISTRY  # noqa: E402
from core.roles import load_role  # noqa: E402
check("tool.visual_design_fidelity is registered and Artemis declares it",
      "tool.visual_design_fidelity" in REGISTRY and "tool.visual_design_fidelity" in load_role("Artemis").guardrails)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} failure(s): {FAILURES}")
    sys.exit(1)
print("✅ design fidelity checks passed")
