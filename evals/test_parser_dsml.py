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

if FAILURES:
    print(f"{len(FAILURES)} FAILED: {FAILURES}")
    sys.exit(1)
print("all passed")
