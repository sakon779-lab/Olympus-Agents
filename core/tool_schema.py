"""Native tool-calling — step 2 of the LangChain move (2 Nov 2026).

In text mode an agent writes {"action": …, "args": …} as text and core/parser.py digs it out —
which is exactly where model switches broke (DSML markup, inline code in JSON). In native mode
the provider receives real tool schemas (LangChain `bind_tools`) and returns structured tool
calls. The adapter in core/llm_langchain.py turns that tool call back into the same one-line
`{"action": …, "args": …}` text, so the loop, the parser, the guardrail runner and the history
recorder do not change at all: native mode changes how the model SPEAKS, not what the loop hears.

Switch per agent: `<AGENT>_TOOL_MODE=native` (default `text`). It needs `LLM_CLIENT=langchain`
(the default) — the requests path has no tool binding, so native silently stays text there.

The schemas come from the code, never from a hand-written list:
  - which tools: core/roles.effective_tools(agent, stack) — the role and the active stack decide,
    the same set refuse_undeclared_tool enforces — plus task_complete
  - their parameters: the Python signature of TOOLS[name] (annotation → JSON type, no default →
    required, plus any name in fn.schema_required), description = TOOL_SCHEMAS[name]["description"] when the agent has one, else the
    first line of the docstring
"""
import inspect
import os
from typing import Any, Dict, List, Optional

_JSON = {str: "string", int: "integer", float: "number", bool: "boolean", dict: "object",
         list: "array"}

TASK_COMPLETE = {
    "type": "function",
    "function": {
        "name": "task_complete",
        "description": "End the task. Put the final answer or the delivery report in `summary`.",
        "parameters": {"type": "object", "properties": {"summary": {"type": "string"}},
                       "required": ["summary"]},
    },
}


def tool_mode(agent: str) -> str:
    """`<AGENT>_TOOL_MODE`: the process env first, then `.env` — a plain process (run_fullchain,
    an MCP job child) never has `.env` in os.environ; only pydantic reads it (the EMBEDDING_NUM_GPU
    lesson, 5 Nov 2026). Anything but "native" is text."""
    from core.config import env_value
    v = (env_value(f"{(agent or '').upper()}_TOOL_MODE") or "text").strip().lower()
    return v if v in ("text", "native") else "text"


def _param_schema(p: inspect.Parameter) -> Dict[str, Any]:
    ann = p.annotation
    if ann is inspect.Parameter.empty and p.default not in (inspect.Parameter.empty, None):
        ann = type(p.default)
    if ann is inspect.Parameter.empty and p.default is None:
        # `body=None`, `find=None`: the code takes an object, a list, a string or a number there.
        # Typed "string", a provider that follows the schema sends an object AS TEXT — Ares's
        # probe would post '{"vehicle": "car"}' as a raw string where the attack was a JSON body.
        return {}
    origin = getattr(ann, "__origin__", None)
    t = _JSON.get(ann) or _JSON.get(origin) or "string"
    # an array says what it holds (anything): several providers refuse an array with no `items`
    return {"type": t, "items": {}} if t == "array" else {"type": t}


def function_schema(name: str, fn, description: str = "") -> Dict[str, Any]:
    props, required = {}, []
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        params = []
    for p in params:
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD) or p.name in ("self", "cls"):
            continue
        props[p.name] = _param_schema(p)
        if p.default is inspect.Parameter.empty:
            required.append(p.name)
    # a tool may require a keyword its signature defaults (to refuse it with a reason in text
    # mode, where nothing enforces the schema): fn.schema_required = ("attacker", ...)
    required += [n for n in getattr(fn, "schema_required", ()) if n in props and n not in required]
    if not description:
        doc = inspect.getdoc(fn) or ""
        description = doc.strip().splitlines()[0] if doc.strip() else name
    return {"type": "function",
            "function": {"name": name, "description": description[:1000],
                         "parameters": {"type": "object", "properties": props, "required": required}}}


def schemas_for(agent: str, tools: Dict[str, Any], tool_docs: Optional[Dict[str, Dict]] = None,
                stack: str = None) -> List[Dict[str, Any]]:
    """OpenAI-format tool schemas for every tool the role grants under `stack`, + task_complete."""
    from core.roles import effective_tools, stack_for
    if stack is None:
        stack = stack_for(agent)
    out = []
    for name in effective_tools(agent, stack):
        fn = tools.get(name)
        if fn is None:
            continue
        desc = str(((tool_docs or {}).get(name) or {}).get("description") or "")
        out.append(function_schema(name, fn, desc))
    out.append(TASK_COMPLETE)
    return out


def native_tools(agent: str, tools: Dict[str, Any], tool_docs: Optional[Dict[str, Dict]] = None):
    """The schemas to bind when this agent runs in native mode, else None (text mode)."""
    return schemas_for(agent, tools, tool_docs) if tool_mode(agent) == "native" else None
