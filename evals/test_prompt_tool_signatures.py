# -*- coding: utf-8 -*-
"""Every tool signature a system prompt writes — `name(param, …)` — names parameters the tool's
Python function really has (no LLM, no network).

Prometheus's prompt said `get_design_contract(issue_key_or_path)` while the function took
`issue_key`; the model followed the prompt and lost a turn to "unexpected keyword argument" in
every round it read a contract — 7 times across ONODE-23/40/42 by 9 Nov 2026. The prompt is the
second list; this eval keeps it in step with the code.

    python evals/test_prompt_tool_signatures.py
"""
import importlib
import inspect
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("ROLE_CARD", "1")

FAILURES = []


def check(name, cond, detail=""):
    print(("  PASS " if cond else "  FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        FAILURES.append(name)


AGENTS = ["apollo", "athena", "artemis", "hephaestus", "prometheus", "themis", "hermes", "iris", "ares", "aegis"]
_SIG = re.compile(r"`([a-z_][a-z0-9_]*)\(([^`()]*)\)`")


def prompt_of(mod) -> str:
    texts = []
    for name in ("SYSTEM_PROMPT",):
        v = getattr(mod, name, None)
        if isinstance(v, str):
            texts.append(v)
    build = getattr(mod, "build_system_prompt", None)
    if callable(build):
        try:
            texts.append(build())
        except TypeError:
            pass
        except Exception:  # noqa: BLE001 — a stack that cannot be built here is another eval's job
            pass
    return "\n".join(texts)


def params_written(arglist: str) -> list:
    out = []
    for part in arglist.split(","):
        part = part.strip()
        if not part or part in ("...", "…") or part.startswith("*"):
            continue
        name = re.split(r"[=:\s]", part, 1)[0].strip()
        if re.fullmatch(r"[a-z_][a-z0-9_]*", name):
            out.append(name)
    return out


print("== the tool signatures each prompt writes match the functions ==")
checked = 0
for agent in AGENTS:
    try:
        from core.config import settings
        settings.CURRENT_AGENT_NAME = agent.capitalize()
        mod = importlib.import_module(f"agents.{agent}.agent")
    except Exception as e:  # noqa: BLE001
        print(f"  SKIP {agent}: {type(e).__name__}: {str(e)[:80]}")
        continue
    tools = getattr(mod, "TOOLS", None)
    if not isinstance(tools, dict):
        continue
    text = prompt_of(mod)
    for m in _SIG.finditer(text):
        tool, args = m.group(1), m.group(2)
        fn = tools.get(tool)
        if fn is None or not callable(fn):
            continue
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            continue
        if any(p.kind == p.VAR_KEYWORD for p in sig.parameters.values()):
            continue
        real = set(sig.parameters)
        wrong = [p for p in params_written(args) if p not in real]
        checked += 1
        check(f"{agent}: `{tool}({args[:50]})`", not wrong, f"not parameters of {tool}{sig}: {wrong}")
check("at least one signature was checked (the scan reads the prompts)", checked > 10, checked)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} failure(s)")
    sys.exit(1)
print(f"✅ all {checked} prompt tool signatures match their functions")
