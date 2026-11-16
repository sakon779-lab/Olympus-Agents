# -*- coding: utf-8 -*-
"""DeepSeek's DSML tool-call markup → this pipeline's {"action", "args"} — every shape seen live.

  1. the proper shape: one <parameter> per argument, each closed
  2. the attribute shape: the value in string="…", closed by a bare tag (ONODE-10 Artemis)
  3. the RUN-ON shape (Ares on ONODE-14, 5 Nov 2026): a parameter's close tag fused with the next
     one's open tag — only the first parameter used to survive, and probe() ran without `path`
     five turns in a row
  4. nested JSON values stay JSON; the envelope {"action","args"} inside args is unwrapped

No LLM. Run: python evals/test_parser_dsml.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from core.parser import extract_all_jsons, sanitize_json_input  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:400])


def actions(text):
    return extract_all_jsons(sanitize_json_input(text))


D = "<｜｜DSML｜｜ "
E = "</｜｜DSML｜｜ "

print("== 1. the proper shape ==")
t = (f"Baseline.\n\n{D}calls>\n{D}invoke name=\"probe\">\n"
     f"{D}parameter name=\"method\" string=\"true\">POST{E}parameter>\n"
     f"{D}parameter name=\"path\" string=\"true\">/passes/quote{E}parameter>\n"
     f"{D}parameter name=\"body\" string=\"false\">{{\"vehicle\": \"car\", \"months\": 12}}{E}parameter>\n"
     f"{E}invoke>\n{E}calls>")
a = actions(t)
check("probe with method, path and a JSON body", a and a[0]["action"] == "probe"
      and a[0]["args"] == {"method": "POST", "path": "/passes/quote", "body": {"vehicle": "car", "months": 12}}, a)

print("\n== 3. the run-on shape (Ares, ONODE-14) ==")
t = (f"Now the edges.\n\n{D}calls>\n{D}invoke name=\"probe\">\n"
     f"{D}parameter name=\"method\" string=\"true\">POST{E}parameter name=\"path\" string=\"true\">/passes/quote"
     f"{E}parameter name=\"body\" string=\"false\">{{}}{E}parameter>\n{E}invoke>\n{E}calls>")
a = actions(t)
check("every parameter is recovered, not just the first", a and a[0]["action"] == "probe"
      and a[0]["args"] == {"method": "POST", "path": "/passes/quote", "body": {}}, a)
t2 = t.replace("POST", "GET").replace(">{}", ">")
a = actions(t2)
check("an empty run-on value is not an argument", a and a[0]["args"] == {"method": "GET", "path": "/passes/quote"}, a)
# ONODE-53 (10 Nov 2026): a value holding markup was cut at its first "<" — the XSS probe's body
# {"plate":"<b>x</b>"} arrived as the string '{"vehicle":"car","months":1,"plate":"' and the app said 415
t3 = (f"{D}calls>\n{D}invoke name=\"probe\">\n"
      f"{D}parameter name=\"method\" string=\"true\">POST{E}parameter name=\"path\" string=\"true\">/passes"
      f"{E}parameter name=\"body\" string=\"true\">{{\"vehicle\":\"car\",\"months\":1,\"plate\":\"<b>x</b>\"}}"
      f"{E}parameter name=\"stub\" string=\"true\">{{\"method\":\"POST\",\"path\":\"/charge\",\"status\":200}}"
      f"{E}parameter>\n{E}invoke>\n{E}calls>")
a = actions(t3)
check("a run-on value may hold markup: it ends at the next DSML tag, not the next '<'",
      a and a[0]["args"].get("body") == {"vehicle": "car", "months": 1, "plate": "<b>x</b>"}
      and a[0]["args"].get("stub", {}).get("path") == "/charge", a)
t4 = t3.replace(f"{D}parameter name=\"method\" string=\"true\">POST{E}parameter name=\"path\"",
                f"{D}parameter name=\"method\" string=\"true\">POST</b>{E}parameter name=\"path\"")
a = actions(t4)
check("...and the first run-on value too", a and a[0]["args"].get("method") == "POST</b>", a)

print("\n== 2. the attribute shape ==")
t = f"{D}calls>\n{D}invoke name=\"read_file\">\n{D}parameter name=\"file_path\" string=\"tests/x.spec.ts\"{E}>\n{E}invoke>\n{E}calls>"
a = actions(t)
check("the value in string= is the argument", a and a[0]["args"] == {"file_path": "tests/x.spec.ts"}, a)

print("\n== 3b. the open-quote shape (Artemis, ONODE-24) ==")
t = f"{D}calls>\n{D}invoke name=\"read_file\">\n{D}parameter name=\"file_path\" string=\"tests/node_demo/ONODE-15.spec.ts{E}parameter>\n{E}invoke>\n{E}calls>"
a = actions(t)
check("the value in an unclosed string= is the argument", a and a[0]["args"] == {"file_path": "tests/node_demo/ONODE-15.spec.ts"}, a)
t = f"{D}calls>\n{D}invoke name=\"read_file\">\n{D}parameter name=\"file_path\" string=\"true\">tests/x.spec.ts{E}parameter>\n{E}invoke>\n{E}calls>"
a = actions(t)
check("...and the proper shape is untouched by it", a and a[0]["args"] == {"file_path": "tests/x.spec.ts"}, a)

print("\n== 4. envelope unwrapped ==")
t = (f"{D}calls>\n{D}invoke name=\"get_jira_issue\">\n"
     f"{D}parameter name=\"args\" string=\"false\">{{\"issue_key\": \"ONODE-14\"}}{E}parameter>\n"
     f"{D}parameter name=\"action\" string=\"true\">get_jira_issue{E}parameter>\n{E}invoke>\n{E}calls>")
a = actions(t)
check("{action, args} inside the args is flattened", a and a[0] == {"action": "get_jira_issue", "args": {"issue_key": "ONODE-14"}}, a)

print("\n== 4b. the envelope AS the tags (Aegis, SEC-ONODE-16-2) ==")
t = (f"{D}calls>\n{D}invoke name=\"args\" string=\"false\">{{\"status\": \"open\"}}{E}parameter>\n"
     f"{D}parameter name=\"action\" string=\"true\">list_findings{E}parameter>\n{E}invoke>\n{E}calls>")
a = actions(t)
check("invoke named args + parameter named action -> the call", a and a[0] == {"action": "list_findings", "args": {"status": "open"}}, a)
t = (f"{D}calls>\n{D}invoke name=\"action\" string=\"true\">list_findings{E}parameter name=\"args\" "
     f"string=\"false\">{{\"issue_key\": \"SEC-ONODE-16\"}}{E}parameter>\n{E}invoke>\n{E}calls>")
a = actions(t)
check("...and the run-on variant", a and a[0] == {"action": "list_findings", "args": {"issue_key": "SEC-ONODE-16"}}, a)
t = f"{D}calls>\n{D}invoke name=\"args\" string=\"false\">{{broken{E}parameter>\n{D}parameter name=\"action\" string=\"true\">x{E}parameter>"
check("an unreadable args blob is not guessed", not actions(t), actions(t))

print("\n== 4c. the last closing brace dropped (Prometheus, ONODE-23) ==")
t = '{"action": "revise_design_contract", "args": {"changes": {"replace": {"W5": {"expected": {"price": 1500}}}}}'
a = actions(t)
check("one missing outer closer is restored", a and a[0]["args"]["changes"]["replace"]["W5"]["expected"]["price"] == 1500, a)
check("...and inside a fence", actions("```json\n" + t + "\n```"))
check("a reply cut mid-value is never repaired", not actions('{"action": "x", "args": {"content": "half a str'))
check("three missing closers is not a dropped brace", not actions('{"action": "x", "args": {"a": {"b": {"c": 1}'))
check("a well-formed action is unchanged", actions('{"action": "x", "args": {}}') == [{"action": "x", "args": {}}])

print()

# ONODE-32 (7 Nov 2026): the Python-literal repair rewrote true/false/null INSIDE strings too
from core.parser import _json_literals_to_python, sanitize_json_input as _sji  # noqa: E402
_t = '{"action": "revise_design_contract", "args": {"changes": {"append": {"notes": ["the card quotes PASSES_GET_TXN_ID_VISIBLE=false; nullable stays true"]}}, "flag": true}}'
check("valid JSON comes back as it is — strings untouched", json.loads(_sji(_t))["args"]["changes"]["append"]["notes"][0].endswith("=false; nullable stays true"))
check("python-style dict: literals converted outside strings only",
      _json_literals_to_python("{'a': 'x=false', 'b': false, 'c': null, 'd': 'nullable'}") == "{'a': 'x=false', 'b': False, 'c': None, 'd': 'nullable'}")
_py = "{'action': 'save', 'args': {'note': 'keep=false', 'ok': true}}"
check("a python-style action still parses, its string intact",
      json.loads(_sji(_py))["args"] == {"note": "keep=false", "ok": True})

print("\n== 9. the repair never touches an action that is already valid JSON (Ares, ONODE-29, 8 Nov 2026) ==")
# The finding was confirmed three times and refused four: the translated action was valid JSON and
# the single-quote repair rewrote the SQL's own quotes — `', '` became `" , '`. Replaying every
# recorded reply (9,710 across seven agents) the repair had destroyed 81 readable actions (Artemis
# 63, Ares 9, Hephaestus 7, Athena 2) and silently CHANGED 3 that then ran with other text.
SQL = "SELECT count(*) FROM passes WHERE plate IN ('W{{run}}', 'V{{run}}')"
AGG = "SELECT string_agg(outcome || ':' || coalesce(txn_id,'NULL'), ',') FROM payment_attempts WHERE reference = 'BL{{run}}'"
t = (f"The tool name is being corrupted in transmission. Let me try a minimal call.\n\n{D}calls>\n"
     f"{D}invoke name=\"record_finding\">\n{D}parameter name=\"args\" string=\"false\">"
     + json.dumps({"title": "Whitespace-padded txn_id bypasses the binding", "severity": "medium",
                   "steps": [{"sql": SQL, "expect": {"value": 2}, "evidence": True}]})
     + f"{E}parameter>\n{D}parameter name=\"action\" string=\"true\">record_finding{E}parameter>\n"
     f"{E}invoke>\n{E}calls>")
a = actions(t)
check("record_finding with a SQL list arrives, its quotes as written",
      a and a[0]["action"] == "record_finding" and a[0]["args"]["steps"][0]["sql"] == SQL, a or sanitize_json_input(t)[-300:])
t = "Count the audit rows.\n\n" + json.dumps({"action": "query_db", "args": {"sql": AGG}})
a = actions(t)
check("prose + a valid action: `':'` and `','` inside its string are not dict punctuation",
      a and a[0]["args"]["sql"] == AGG, a or sanitize_json_input(t)[-300:])
check("…and the action leaves the repair byte for byte",
      json.dumps({"action": "query_db", "args": {"sql": AGG}}) in sanitize_json_input(t))
t = "Saving.\n\n{'action': 'task_complete', 'summary': 'a, b'}"
a = actions(t)
check("a Python-style action in prose still reads as before",
      a == [{"action": "task_complete", "summary": "a, b"}], a)

print("\n== 10. an invoke that is never closed, in a block that is (Ares, ONODE-32 r2) ==")
t = (f"{D}calls>\n{D}invoke name=\"probe\">\n{D}parameter name=\"method\" string=\"true\">GET"
     f"{E}parameter name=\"path\" string=\"true\">/passes/6{E}parameter name=\"find\" string=\"true\">ab{E}>\n{E}calls>")
a = actions(t)
check("the named call is read — the block's own close ends it",
      a and a[0] == {"action": "probe", "args": {"method": "GET", "path": "/passes/6", "find": "ab"}}, a)
t = (f"{D}calls>\n{D}invoke name=\"query_db\">\n{D}parameter name=\"args\" string=\"false\">"
     f"{{\"sql\": \"SELECT id FROM passes WHERE status <> 'ACTIVE' LIMIT 20\"}}"
     f"{E}parameter name=\"action\" string=\"true\">query_db{E}>\n{E}calls>")
a = actions(t)
check("…with the envelope inside it too", a and a[0]["action"] == "query_db"
      and a[0]["args"] == {"sql": "SELECT id FROM passes WHERE status <> 'ACTIVE' LIMIT 20"}, a)
cut = (f"{D}calls>\n{D}invoke name=\"probe\">\n{D}parameter name=\"method\" string=\"true\">POST{E}parameter>\n"
       f"{D}parameter name=\"body\" string=\"true\">{{\"vehicle\":\"car\",\"plate\":\"" + "A" * 3000)
check("a reply with NEITHER close was cut at the output limit — never read as a call", actions(cut) == [], actions(cut))

print("\n== 11. what the loop tells the model about a reply it could not read ==")
from core.parser import shown_unreadable, why_no_action  # noqa: E402
nameless = (f"Let me create one.\n\n{D}calls>\n{D}parameter name=\"args\" string=\"false\">"
            f"{{\"method\": \"POST\", \"path\": \"/passes\"}}{E}parameter>\n{E}invoke>\n{E}calls>")
check("ONODE-58's shape (arguments, no `invoke name=`) is not a call — the tool is not guessed", actions(nameless) == [])
w = why_no_action(nameless)
check("…and the answer says the NAME was missing and shows the form to use",
      "NO tool name" in w and '{"action": "<tool name>", "args": {…}}' in w, w)
w = why_no_action(cut, long_value_hint="Write {{repeat:A:5000}} where the long value goes.")
check("a cut reply is told it was cut, on which character, and how to send a long value",
      "CUT at the output limit" in w and "'A'" in w and "{{repeat:A:5000}}" in w, w)
check("…without a hint the advice is a shorter value", "much shorter value" in why_no_action(cut))
check("unfinished markup (no closing `calls`) is said to be unfinished",
      "not finished" in why_no_action(f"{D}calls>\n{D}invoke name=\"probe\">\n{D}parameter name=\"path\" string=\"true\">/x"))
check("broken JSON is told it is not valid JSON",
      "not valid JSON" in why_no_action('{"action": "probe", "args": {"path": "/x"'))
check("prose alone gets the plain reminder", "text alone does nothing" in why_no_action("I think the limiter holds."))
f = shown_unreadable("path /passes/" + "0" * 24000 + " end")
check("a long run is folded for the history, the rest kept", len(f) < 80 and "× 24000" in f and f.endswith(" end"), f)

if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("all passed")
