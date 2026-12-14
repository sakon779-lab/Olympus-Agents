# -*- coding: utf-8 -*-
"""A red-team round that did not attack is never read as "nothing found" (16 Nov 2026, ONODE-58).

ONODE-58's chain ended "🔴 ONODE-58: Ares exited 0, 0 new finding(s)" and the card went Done. Ares
had sent ONE probe: his third reply was a tool call with its `invoke name=…` line missing, the loop
answered "No action JSON found", he sent the same reply twice more and the round ended "Stalled".
Reading every recorded round back (28 rounds, 1,565 replies):

  * 8 rounds ended stalled — four of them after 0–3 probes (ONODE-32, 38, 46, 58) — and each read
    as a clean result, because the chain counted new rows in the findings file and nothing else;
  * 25 unreadable replies were a LONG VALUE typed out ("very long strings" is in the playbook and
    typing was the only way to send one) and cut at the output limit;
  * 40 were tool-call markup with no tool name — nothing can translate that, but the loop's
    answer never said so;
  * and a finding confirmed three times on ONODE-29 was refused four times and lost, because the
    JSON repair rewrote the quotes of a valid SQL string (evals/test_parser_dsml.py §9).

What this proves, with no LLM and no network:
  1. a long value is described — {{repeat:A:5000}} — in a probe, a stub and a recorded step
  2. every round leaves a record, and the record says whether it was an attack
  3. the real loop: an unreadable reply is answered with WHAT was unreadable; a stalled round is
     recorded as stalled; native tool mode sends the schemas
  4. the chain retries a round that did not attack, then says so on the card — never "0 findings"
  5. the nightly sweep says NOT SWEPT and is not a clean night

Run: python evals/test_ares_round.py
"""
import json
import os
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="ares_round_")
os.environ["LESSONS_DIR"] = TMP
os.environ["LOOP_CHECKPOINT"] = "0"
os.environ["RECORD_HISTORY"] = "0"
# text mode is what this eval drives unless a section says otherwise — said in the process env,
# which wins over the machine's .env (where Ares runs native since 16 Nov 2026)
os.environ["ARES_TOOL_MODE"] = "text"

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Ares"
import requests  # noqa: E402
import a2a.choreography as ch  # noqa: E402
import agents.ares.agent as aa  # noqa: E402
import core.roles as roles  # noqa: E402
import core.security_probe as sp  # noqa: E402
from core.parser import why_no_action  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail != "":
            print("        " + str(detail)[:900])


class _R:
    status_code, text, headers = 200, '{"ok": true}', {}


ORIG = {"request": requests.request, "put": requests.put, "findings_path": sp.findings_path,
        "declared": roles.declared_project, "run": ch.run_agent_process, "query": aa.query_qwen_with_retry,
        "load": sp.load_findings}
sp.findings_path = lambda: os.path.join(TMP, "findings.jsonl")
roles.declared_project = lambda key: {"security": {"targets": ["http://localhost:8006"]}}
SENT, PUTS = [], []
requests.request = lambda m, u, **k: SENT.append((m, u, k)) or _R()
requests.put = lambda u, json=None, timeout=None: PUTS.append((u.rsplit("/", 1)[-1], json)) or _R()
TARGETS = {"base": "http://localhost:8006", "mock": "http://m", "db": None}

try:
    print("== 1. a long value is described, never typed ==")
    check("{{repeat:A:5000}} becomes the value, wherever it sits",
          sp.expand_payload({"plate": "{{repeat:A:5000}}", "n": [1, "x{{repeat:ab:3}}y"], "keep": "as is"})
          == {"plate": "A" * 5000, "n": [1, "xabababy"], "keep": "as is"})
    s = sp.Session("ZZR-1", targets=TARGETS)
    s.request("POST", "/passes/{{repeat:0:300}}", {"plate": "{{repeat:A:5000}}"}, headers={"X-Pad": "{{repeat:z:40}}"})
    m, u, k = SENT[-1]
    check("the request carries it: path, body and header",
          u.endswith("/passes/" + "0" * 300) and k["json"] == {"plate": "A" * 5000}
          and k["headers"]["X-Pad"] == "z" * 40, (u[-20:], str(k)[:200]))
    s.arm("POST", "/charge", 200, {"status": "SUCCESS", "txn_id": "{{repeat:T:64600}}"})
    check("a stub's answer too (the gateway handing back a 64,600-character txn_id — 4 Nov, typed out and cut)",
          json.loads(PUTS[-1][1]["httpResponse"]["body"])["txn_id"] == "T" * 64600)
    os.environ["ARES_MAX_PAYLOAD"] = "1000"
    import importlib
    cap = sp.MAX_PAYLOAD
    sp.MAX_PAYLOAD = 1000
    try:
        s.request("POST", "/passes", {"plate": "{{repeat:A:5000}}"})
        check("over ARES_MAX_PAYLOAD is refused, not sent", False)
    except sp.Refused as e:
        check("over ARES_MAX_PAYLOAD is refused, not sent", "ARES_MAX_PAYLOAD" in str(e), e)
    sp.MAX_PAYLOAD = cap
    os.environ.pop("ARES_MAX_PAYLOAD")
    check("the token itself is not a payload to look for in the answer",
          sp.payload_needles("/passes", {"plate": "{{repeat:<:50}}", "x": "<b>hi</b>"}) == ["<b>hi</b>"])
    SENT.clear()
    verdict, transcript = sp.replay([{"request": {"method": "POST", "path": "/passes",
                                                  "body": {"plate": "{{repeat:A:300}}"}},
                                      "expect": {"status": 200}}], s)
    check("a recorded step replays with the value built again — the finding stores the token, not the run",
          verdict == sp.OPEN and SENT and SENT[-1][2]["json"] == {"plate": "A" * 300}, (verdict, transcript))
    check("Ares is told: the tool text and the reply to a cut answer both name it",
          "{{repeat:A:5000}}" in aa.SYSTEM_PROMPT and "{{repeat:A:5000}}" in aa._LONG_VALUE_HINT)

    print("\n== 2. every round leaves a record, and the record says whether it was an attack ==")
    check("no record at all (the process died) is a gap", "no record" in sp.round_gap(None))
    row = sp.record_round("ZZR-1", "j1", sp.STALLED, 1, 5, [], "❌ Stalled: 3 turns with no action JSON")
    check("ONODE-58: stalled after 1 probe — not an attack, and it says why",
          "stalled after 1 probe" in sp.round_gap(row) and "Stalled" in sp.round_gap(row), sp.round_gap(row))
    check("…and the newest record for the card is found again",
          sp.last_round("ZZR-1")["job_id"] == "j1" and sp.last_round("ZZR-2") is None
          and sp.last_round("ZZR-1", after=len(sp.rounds())) is None)
    check("finished after 34 probes, nothing found — an attack that found nothing",
          sp.round_gap(sp.record_round("ZZR-1", "j2", sp.FINISHED, 34, 40, [])) == "")
    check("out of steps after 31 probes is an attack too (ONODE-8 r1)",
          sp.round_gap(sp.record_round("ZZR-1", "j3", sp.OUT_OF_STEPS, 31, 60, [])) == "")
    g = sp.round_gap(sp.record_round("ZZR-1", "j4", sp.FINISHED, 2, 4, []))
    check("task_complete after 2 probes is not an attack (ARES_MIN_PROBES)", "only 2 probe" in g, g)
    check("a round that recorded a finding attacked, however it ended",
          sp.round_gap(sp.record_round("ZZR-1", "j5", sp.STALLED, 33, 40, ["SEC-ZZR-1-1"])) == "")
    check("a refused round (no target) says the reason",
          "no target declared" in sp.round_gap(sp.record_round("ZZR-1", "j6", sp.REFUSED, 0, 0, [], "no target declared")))

    print("\n== 2b. every row says what the round was asked to do (OLY-49) ==")
    check("a person's `python run_ares.py` (nothing set) is a card attack",
          sp.record_round("ZZR-1", "k1", sp.FINISHED, 9, 9, [])["kind"] == "card")
    os.environ["ARES_ROUND_KIND"] = "vuln-proof"
    try:
        check("the process that starts Ares names the kind through ARES_ROUND_KIND",
              sp.record_round("ZZR-1", "k2", sp.FINISHED, 5, 11, [])["kind"] == "vuln-proof")
    finally:
        os.environ.pop("ARES_ROUND_KIND")
    check("the kind is written to rounds.jsonl, older rows without it still read",
          [r.get("kind") for r in sp.rounds() if r.get("job_id") in ("k1", "k2")] == ["card", "vuln-proof"]
          and all("kind" not in r or r["kind"] in sp.ROUND_KINDS for r in sp.rounds()))
    import subprocess as _sub
    seen_env, real_run = {}, _sub.run
    _sub.run = lambda cmd, **kw: seen_env.update(kw.get("env") or {}) or type("R", (), {"returncode": 0})()
    try:
        ch.run_agent_process("run_ares.py", "ZZR-1", 1, "zzr_kind.log", kind="nightly")
        check("run_agent_process(kind=) puts it in the child's environment",
              seen_env.get("ARES_ROUND_KIND") == "nightly", seen_env.get("ARES_ROUND_KIND"))
        seen_env.clear()
        ch.run_agent_process("run_aegis.py", "SEC-ZZR-1-1", 1, "zzr_kind.log")
        check("…and nothing when no kind is given (Aegis)", "ARES_ROUND_KIND" not in seen_env)
    finally:
        _sub.run = real_run
        try:
            os.remove(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(ch.__file__))),
                                   "logs", "security", "zzr_kind.log"))
        except OSError:
            pass
    kinds = []
    ch.red_team_round("ZZR-1", "ZZR-1", 1, "x.log", run=lambda *a, **k: kinds.append(k.get("kind")) or 0)
    ch.red_team_round("ZZR-1", "ZZR-1", 1, "x.log", run=lambda *a, **k: kinds.append(k.get("kind")) or 0,
                      kind="nightly")
    check("the chain's round is a card attack, the nightly says nightly", kinds == ["card", "nightly"], kinds)
    import inspect
    import tools.security_nightly as _sn
    import tools.vuln_prove as _vp
    check("the nightly sweep and the dependency proof name their kind",
          'kind="nightly"' in inspect.getsource(_sn.sweep) and 'kind="vuln-proof"' in inspect.getsource(_vp.main))

    print("\n== 3. the real loop ==")
    D, E = "<｜｜DSML｜｜ ", "</｜｜DSML｜｜ "
    NAMELESS = (f"No pass with id 1. Let me create one.\n\n{D}calls>\n"                       # ONODE-58, verbatim shape
                f"{D}parameter name=\"args\" string=\"false\">{{\"method\": \"POST\", \"path\": \"/passes\", "
                f"\"body\": {{\"vehicle\": \"car\", \"months\": 6, \"plate\": \"ARES58A\"}}}}{E}parameter>\n"
                f"{E}invoke>\n{E}calls>")
    LONG = ('I will test a long numeric id.\n\n{\n  "action": "probe",\n  "args": { "method": "GET", "path": "/passes/'
            + "0" * 24000)                                                                    # ONODE-8 r3: cut at the cap
    probe = lambda p, rep=1: json.dumps({"action": "probe", "args": {"method": "GET", "path": p, "repeat": rep}})
    SEEN = []

    def scripted(replies):
        it = iter(replies)

        def q(history, **kw):
            SEEN.append((list(history), kw))
            return next(it)
        aa.query_qwen_with_retry = q

    SEEN.clear()
    scripted([probe("/passes/1"), NAMELESS, probe("/passes/2", 5),
              json.dumps({"action": "task_complete", "args": {"summary": "held"}})])
    out = aa.run_ares_task("Attack ZZR-7: the card's endpoints.", job_id="ares_a")
    said = SEEN[2][0][-1]["content"]          # what the loop answered the nameless call with
    check("a tool call with no tool name is answered with exactly that — not 'no action JSON found'",
          "NO tool name" in said and '{"action": "<tool name>", "args": {…}}' in said, said)
    check("…and the round goes on and finishes", out.startswith("held") and "ARES ROUND: finished · probes 6" in out
          and "NOT A CLEAN RESULT" not in out, out[-300:])
    check("…leaving a record that reads as an attack",
          sp.last_round("ZZR-7")["outcome"] == sp.FINISHED and sp.round_gap(sp.last_round("ZZR-7")) == "")

    SEEN.clear()
    scripted([LONG, LONG, LONG])
    out = aa.run_ares_task("Attack ZZR-8: the card's endpoints.", job_id="ares_b")
    said = SEEN[1][0][-1]["content"]
    check("a reply cut inside a long value is told so, with the way to send one",
          "CUT at the output limit" in said and "{{repeat:A:5000}}" in said, said)
    check("…the second time it also says the round is about to end with nothing recorded",
          "2 in a row" in SEEN[2][0][-1]["content"], SEEN[2][0][-1]["content"][-200:])
    kept = [m["content"] for m in SEEN[2][0] if m["role"] == "assistant"]
    check("…and the history keeps the reply FOLDED, not 24,000 zeros twice over",
          kept and all(len(c) < 600 and "× 24000" in c for c in kept), [len(c) for c in kept])
    row = sp.last_round("ZZR-8")
    check("three unreadable replies = a round recorded as STALLED with 0 probes",
          row["outcome"] == sp.STALLED and row["probes"] == 0 and "stalled after 0 probe" in sp.round_gap(row), row)
    check("…and what the process prints says it is NOT a clean result",
          "ARES ROUND: stalled · probes 0 · findings 0" in out and "NOT A CLEAN RESULT" in out, out[-400:])

    SEEN.clear()
    scripted([json.dumps({"action": "task_complete", "args": {"summary": "nothing to attack"}})])
    out = aa.run_ares_task("Attack ZZR-9: the card's endpoints.", job_id="ares_c")
    check("a round that finishes without attacking is not clean either",
          "NOT A CLEAN RESULT" in out and "only 0 probe" in out, out[-300:])
    check("text mode by default: the turn sends no tool schemas, the prompt asks for JSON",
          SEEN[0][1].get("tools") is None and aa._PROTOCOL_TEXT in aa.SYSTEM_PROMPT)
    os.environ["ARES_TOOL_MODE"] = "native"
    try:
        SEEN.clear()
        scripted([json.dumps({"action": "task_complete", "args": {"summary": "x"}})])
        aa.run_ares_task("Attack ZZR-9: again.", job_id="ares_d")
        tools = SEEN[0][1].get("tools") or []
        names = [t["function"]["name"] for t in tools]
        check("ARES_TOOL_MODE=native: the turn binds the role's tools + task_complete",
              sorted(names) == sorted(list(aa.TOOLS) + ["task_complete"]), names)
        props = {t["function"]["name"]: t["function"]["parameters"]["properties"] for t in tools}
        check("…a body may be an object, a list or a string (typed 'string', an object would arrive as text)",
              props["probe"]["body"] == {} and props["arm_stub"]["body"] == {}
              and props["probe"]["headers"] == {"type": "object"}, props["probe"])
        check("…and `steps` is an array of anything", props["record_finding"]["steps"] == {"type": "array", "items": {}})
    finally:
        os.environ["ARES_TOOL_MODE"] = "text"
    check("the native prompt asks for a tool call and shows no JSON-in-text example",
          "tool-calling interface" in aa._PROTOCOL_NATIVE and '"action"' not in aa._PROTOCOL_NATIVE)

    from core import llm_langchain as ll

    class _Msg:
        content, tool_calls, additional_kwargs, usage_metadata = "", [], {}, {}
        invalid_tool_calls = [{"name": "probe", "args": '{"method": "GET", "path": "/passes/' + "0" * 900,
                               "error": "Function probe arguments: not valid JSON"}]

    class _LLM:
        def bind_tools(self, tools):
            return self

        def invoke(self, messages):
            return _Msg()
    text, _u, _t = ll._chat_native(_LLM(), [], {}, "m", [{}])
    check("native: a tool call whose arguments are not JSON is SAID, not returned as an empty reply",
          "[tool call not readable: probe" in text and "× 900" in text, text)
    check("…and the loop's answer to it is about the arguments, with the way to send a long value",
          "not valid JSON" in why_no_action(text, aa._LONG_VALUE_HINT)
          and "{{repeat:A:5000}}" in why_no_action(text, aa._LONG_VALUE_HINT))

    print("\n== 4. the chain: a round that did not attack is retried, then said on the card ==")
    import core.tools.jira_ops as jo
    NOTES, RUNS = [], []
    orig_comment = jo.add_issue_comment
    jo.add_issue_comment = lambda key, body: NOTES.append((key, body)) or True
    sp.load_findings = lambda: []
    plan = []

    def fake_run(script, arg, cap, log, **_):
        RUNS.append(log)
        outcome, probes = plan.pop(0)
        if outcome:
            sp.record_round(arg, f"job{len(RUNS)}", outcome, probes, probes + 3, [], "❌ Stalled: 3 turns with no action JSON")
        return 0                                   # run_ares.py's exit code said nothing — that was the bug
    ch.run_agent_process = fake_run
    ev = {"type": "tests.passed", "payload": {"issue_key": "ZZC-1"}}
    plan[:] = [(sp.FINISHED, 34)]
    ch.on_tests_passed_ares(ev)
    check("an attack that found nothing: one round, no comment", RUNS == ["ares_ZZC-1.log"] and not NOTES, (RUNS, NOTES))
    RUNS.clear()
    plan[:] = [(sp.STALLED, 1), (sp.FINISHED, 22)]
    ch.on_tests_passed_ares(ev)
    check("ONODE-58: stalled after 1 probe → run once more, in its own log; the retry attacked → no comment",
          RUNS == ["ares_ZZC-1.log", "ares_ZZC-1_try2.log"] and not NOTES, (RUNS, NOTES))
    RUNS.clear()
    plan[:] = [(sp.STALLED, 1), (sp.STALLED, 0)]
    ch.on_tests_passed_ares(ev)
    check("both tries stalled → the card says the red team did NOT attack, with the reason and the way to re-run",
          len(RUNS) == 2 and len(NOTES) == 1 and NOTES[0][0] == "ZZC-1" and "did NOT attack" in NOTES[0][1]
          and "stalled after 0 probe" in NOTES[0][1] and "python run_ares.py ZZC-1" in NOTES[0][1], NOTES)
    RUNS.clear()
    NOTES.clear()
    plan[:] = [(None, 0), (None, 0)]
    ch.on_tests_passed_ares(ev)
    check("a process that died before writing a record is not a clean result either",
          len(NOTES) == 1 and "left no record" in NOTES[0][1], NOTES)

    print("\n== 5. the nightly sweep ==")
    import core.contract_store as cs
    import tools.security_nightly as sn
    orig_pp, orig_newest, orig_pol = cs.project_prefixes, sn._newest_card, sp.red_team_policy
    cs.project_prefixes = lambda: ["ZZN"]
    sn._newest_card = lambda prefix: "ZZN-4"
    sp.red_team_policy = lambda key: {"mode": "per-card", "auto_fix": False, "nightly_sweep": True}

    def night_run(script, arg, cap, log, **_):
        outcome, probes = plan.pop(0)
        sp.record_round("ZZN-4", "night", outcome, probes, probes, [], "")
        return 0
    try:
        plan[:] = [(sp.STALLED, 2)]
        rep = sn.sweep(sp, night_run, reachable=lambda card: True)
        check("a sweep that stalled is NOT SWEPT, and the night is not clean",
              rep["projects"]["ZZN"].startswith("NOT SWEPT via ZZN-4") and rep.get("not_swept") == ["ZZN"], rep)
        plan[:] = [(sp.OUT_OF_STEPS, 60)]
        rep = sn.sweep(sp, night_run, reachable=lambda card: True)
        check("a sweep that attacked reads as swept", rep["projects"]["ZZN"] == "swept via ZZN-4 (0 new)"
              and not rep.get("not_swept"), rep)
    finally:
        cs.project_prefixes, sn._newest_card, sp.red_team_policy = orig_pp, orig_newest, orig_pol
        jo.add_issue_comment = orig_comment
finally:
    requests.request, requests.put = ORIG["request"], ORIG["put"]
    sp.findings_path, sp.load_findings = ORIG["findings_path"], ORIG["load"]
    roles.declared_project = ORIG["declared"]
    ch.run_agent_process = ORIG["run"]
    aa.query_qwen_with_retry = ORIG["query"]

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
