# -*- coding: utf-8 -*-
"""Native tool-calling (LangChain bind_tools) — the contract, no network (2 Nov 2026).

  1. schemas come from the code: every tool the role grants under the active stack (and no
     other), + task_complete; parameters from the Python signature
  2. the adapter speaks a native tool call back as ONE {"action": …, "args": …} that the loop's
     own parser reads — including args full of quotes, newlines and braces (the exact content that
     broke text mode); several calls → the first only; no call → the prose, untouched
  3. query_qwen threads `tools` through to bind_tools; usage still lands in the shared writer
  4. the switch: <AGENT>_TOOL_MODE=native binds, anything else stays text
  5. the real Apollo loop runs end to end in native mode, unchanged (tools via run_tool)

    python evals/test_native_tools.py
"""
import contextlib
import io
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["RECORD_HISTORY"] = "0"
os.environ["RUN_TOKEN_CAP"] = "0"
os.environ["CHECKPOINT_DIR"] = tempfile.mkdtemp(prefix="native_eval_")
os.environ["LLM_CLIENT"] = "langchain"

import core.network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402
from core import roles as R  # noqa: E402
from core import tool_schema as TS  # noqa: E402
from core.parser import extract_all_jsons, sanitize_json_input  # noqa: E402
import core.llm_client as lc  # noqa: E402
import core.llm_langchain as ll  # noqa: E402
from langchain_core.messages import AIMessage  # noqa: E402

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, str(extra)[:300]))


print("== 1. schemas come from the role and the code ==")
import importlib  # noqa: E402
for agent in ("Apollo", "Athena", "Artemis", "Hephaestus", "Prometheus"):
    settings.CURRENT_AGENT_NAME = agent
    mod = importlib.import_module(f"agents.{agent.lower()}.agent")
    names = [s["function"]["name"] for s in TS.schemas_for(agent, mod.TOOLS, getattr(mod, "TOOL_SCHEMAS", None))]
    want = R.effective_tools(agent, R.stack_for(agent)) + ["task_complete"]
    check(f"{agent}: schema names == granted tools + task_complete", names == want,
          {"extra": sorted(set(names) - set(want)), "missing": sorted(set(want) - set(names))})
import agents.artemis.agent as aa  # noqa: E402
pw = [s["function"]["name"] for s in TS.schemas_for("Artemis", aa.TOOLS, stack="playwright")]
check("Artemis under playwright: no robot tools in the schema", "run_robot_test" not in pw
      and "search_robot_syntax" not in pw and "run_project_checks" in pw, pw)
import agents.apollo.agent as ap  # noqa: E402
guru = next(s for s in TS.schemas_for("Apollo", ap.TOOLS) if s["function"]["name"] == "ask_guru")["function"]
check("parameters from the signature (required = no default)",
      guru["parameters"]["required"] == ["question"] and set(guru["parameters"]["properties"]) == {"question", "project_key"},
      guru)
check("NEVER_GRANT never reaches a schema", not any(
    s["function"]["name"] in R.NEVER_GRANT for a in ("Apollo", "Artemis")
    for s in TS.schemas_for(a, {"browser_run_code_unsafe": lambda code: code, **ap.TOOLS})))

print("\n== 2. a native tool call comes back as the loop's own protocol ==")
# 6 Nov 2026: a call whose parameters arrive one level down ({"args": {...}}) is flattened
_env = ll._as_action_text("", [{"name": "read_file", "args": {"args": {"file_path": "x.ts"}}, "id": "e"}])
check("an {args: {...}} envelope in a native call is flattened",
      extract_all_jsons(_env) == [{"action": "read_file", "args": {"file_path": "x.ts"}}], _env)
_env = ll._as_action_text("", [{"name": "run_project_checks", "args": {"args": {}}, "id": "e2"}])
check("...and an empty one too", extract_all_jsons(_env) == [{"action": "run_project_checks", "args": {}}], _env)
CODE = 'def f(x):\n    return {"a": "b\\"q", \'k\': [1, 2]}  # LAST_CODE_BLOCK?\n'
for label, calls, content in (
        ("plain args", [{"name": "ask_guru", "args": {"question": "what is PLRS-50?"}, "id": "1"}], ""),
        ("code full of quotes/braces/newlines",
         [{"name": "write_file", "args": {"file_path": "src/a.py", "content": CODE}, "id": "1"}], "I'll write it."),
):
    text = ll._as_action_text(content, calls)
    parsed = extract_all_jsons(sanitize_json_input(text))
    check(f"{label}: the loop's parser reads exactly the call",
          parsed and parsed[0].get("action") == calls[0]["name"] and parsed[0].get("args") == calls[0]["args"],
          (text[:200], parsed[:1]))
two = ll._as_action_text("", [{"name": "a", "args": {}, "id": "1"}, {"name": "b", "args": {}, "id": "2"}])
check("several calls → only the first (one action per turn)", len(extract_all_jsons(two)) == 1
      and extract_all_jsons(two)[0]["action"] == "a", two)

print("\n== 3-4. query_qwen threads tools to bind_tools; the switch decides ==")
BOUND, MSGS = [], []


class FakeBound:
    def __init__(self, reply):
        self.reply = reply

    def invoke(self, messages):
        MSGS.append(messages)
        return self.reply


class FakeModel:
    def __init__(self, replies):
        self.replies = list(replies)

    def bind_tools(self, tools):
        BOUND.append([t["function"]["name"] for t in tools])
        return FakeBound(self.replies.pop(0))

    def stream(self, messages):          # text mode must not be used in these checks
        raise AssertionError("stream() called in native mode")


recorded = []
lc._record_usage = lambda cfg, model, provider, i, o, td, ed, cached_in=None: recorded.append((i, o, cached_in))
os.environ["APOLLO_PROVIDER"] = "deepseek"
os.environ["APOLLO_BASE_URL"] = "https://api.deepseek.com/v1"
os.environ["APOLLO_API_KEY"] = "sk-test-not-real"
os.environ["APOLLO_MODEL"] = "deepseek-v4-flash"
reply = AIMessage(content="", tool_calls=[{"name": "ask_database_analyst", "args": {"question": "count"}, "id": "c1"}],
                  usage_metadata={"input_tokens": 900, "output_tokens": 20, "total_tokens": 920,
                                  "input_token_details": {"cache_read": 850}})
ll._make_model = lambda *a, **k: FakeModel([reply])
schemas = TS.schemas_for("Apollo", ap.TOOLS)
with contextlib.redirect_stdout(io.StringIO()):
    out = lc.query_qwen([{"role": "user", "content": "how many?"}], agent="Apollo", think=False, tools=schemas)
check("tools reached bind_tools", BOUND and BOUND[-1] == [s["function"]["name"] for s in schemas], BOUND[-1:])
check("the reply is the action text", extract_all_jsons(out)[0] == {"action": "ask_database_analyst",
                                                                    "args": {"question": "count"}}, out)
check("usage (with cached tokens) went through the shared writer", recorded and recorded[-1] == (900, 20, 850),
      recorded[-1:])
os.environ.pop("APOLLO_TOOL_MODE", None)
check("default = text mode (no tools bound)", TS.native_tools("Apollo", ap.TOOLS) is None)
os.environ["APOLLO_TOOL_MODE"] = "native"
check("APOLLO_TOOL_MODE=native binds the schemas", isinstance(TS.native_tools("Apollo", ap.TOOLS), list))

print("\n== 5. the real Apollo loop, native mode, end to end ==")
settings.CURRENT_AGENT_NAME = "Apollo"
replies = [AIMessage(content="", tool_calls=[{"name": "ask_database_analyst", "args": {"question": "users?"}, "id": "1"}]),
           AIMessage(content="", tool_calls=[{"name": "task_complete", "args": {"summary": "42 users are registered."}, "id": "2"}])]
model = FakeModel(replies)
ll._make_model = lambda *a, **k: model
ran = []
ap.execute_tool_dynamic = lambda a, k: ran.append((a, k)) or {"success": True, "output": "SQL result: 42"}
with contextlib.redirect_stdout(io.StringIO()):
    result = ap.run_apollo_task("How many users are registered?", job_id="native_eval_apollo")
check("the tool ran through the loop", ran == [("ask_database_analyst", {"question": "users?"})], ran)
check("task_complete via a native call ends the round with its summary", result == "42 users are registered.", result)
check("the second turn saw the tool output in history",
      any("SQL result: 42" in str(m.get("content", "")) for m in MSGS[-1]), MSGS[-1][-1:])
os.environ.pop("APOLLO_TOOL_MODE", None)

print("\n== 6. the real Artemis loop, native mode, end to end (6 Nov 2026) ==")
# The file rides inside the call's `content`; no fenced block, no LAST_CODE_BLOCK. The loop's own
# path for inline content (`"content" in args`) takes it; the tests-must-pass hook still gates
# task_complete on a passing run; the prompt carries the native delivery section.
os.environ["ARTEMIS_TOOL_MODE"] = "native"
os.environ["ARTEMIS_STACK"] = "playwright"
os.environ["ARTEMIS_SKIP_DEPLOY_GATE"] = "true"   # no Hermes here; the gate is not what is measured
os.environ["ARTEMIS_SERVICE_X"] = "node_demo"      # the fake project X declares its QA folder this way
settings.CURRENT_AGENT_NAME = "Artemis"
ws = tempfile.mkdtemp(prefix="native_eval_artemis_")
settings.__class__.AGENT_WORKSPACE = property(lambda self: ws)
import agents.artemis.agent as aa  # noqa: E402
SPEC = ('import { test, expect } from "@playwright/test";\n'
        'test("TC-001 answers 200", async ({ request }) => {\n'
        '  const res = await request.get("/web/quote");\n  expect(res.status()).toBe(200);\n});\n')
replies = [AIMessage(content="", tool_calls=[{"name": "write_file", "args": {"file_path": "tests/node_demo/X-9.spec.ts", "content": SPEC}, "id": "1"}]),
           AIMessage(content="", tool_calls=[{"name": "run_project_checks", "args": {}, "id": "2"}]),
           AIMessage(content="", tool_calls=[{"name": "task_complete", "args": {"summary": "X-9 automated: 1 case, gates green."}, "id": "3"}])]
model = FakeModel(replies)
ll._make_model = lambda *a, **k: model
BOUND.clear()
ran = []


def fake_exec(action, args):
    ran.append((action, dict(args)))
    if action == "write_file":
        p = os.path.join(ws, args["file_path"])
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(args["content"])
        return {"success": True, "output": f"✅ File Written: {p}"}
    if action == "run_project_checks":
        return {"success": True, "output": "Repo gates: PASSED\n- node_demo-e2e: passed"}
    return {"success": True, "output": f"✅ {action} done"}


aa.execute_tool_dynamic = fake_exec
with contextlib.redirect_stdout(io.StringIO()):
    result = aa.run_artemis_task("Automate the test cases for ticket X-9 against the deployed QA env.",
                                 job_id="native_eval_artemis", max_steps=6)
check("the role's Playwright tools were bound (write_file, run_project_checks, propose_baselines; no run_robot_test)",
      BOUND and {"write_file", "run_project_checks", "propose_baselines", "task_complete"} <= set(BOUND[0])
      and "run_robot_test" not in BOUND[0], BOUND[:1])
check("write_file received the file through `content` — no Markdown block involved",
      any(a == "write_file" and k.get("content") == SPEC for a, k in ran), [a for a, _ in ran])
check("the file landed and the run finished on task_complete after a passing gate",
      os.path.exists(os.path.join(ws, "tests", "node_demo", "X-9.spec.ts")) and "X-9 automated" in str(result), result)
check("the native prompt carries the native delivery section and not the fenced-block rule",
      "CONTENT DELIVERY (native tool calls)" in aa.build_system_prompt("playwright")
      and "NEVER put file content inside the JSON" not in aa.build_system_prompt("playwright"))
check("text mode keeps the fenced-block rule (default prompt untouched)",
      "NEVER put file content inside the JSON" in aa.build_system_prompt("playwright", native=False)
      and "CONTENT DELIVERY (native tool calls)" not in aa.build_system_prompt("playwright", native=False))
os.environ.pop("ARTEMIS_TOOL_MODE", None)
os.environ.pop("ARTEMIS_STACK", None)

print()
print("%d passed, %d failed" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
