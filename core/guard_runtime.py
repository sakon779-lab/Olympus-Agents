"""Guardrails executed FROM the role file — phase 2 (2 Nov 2026).

Phase 1 (core/guardrails.py) made every guardrail a registered, verified piece of code, but each
one still ran wherever it had been written: inline in a loop, so the role file only *described*
what refused the agent. Here the role file DECIDES. Every agent's single tool-dispatch site calls

    res_data = run_tool(agent, action, args, execute_tool_dynamic, step=…, max_steps=…)

and run_tool runs, in the order the role lists them, the hooks of the guardrails that

    1. the agent's role.md declares (`guardrails:`), and
    2. apply to the card's active stack (Guardrail.stacks)

Hook points (core/guard_hooks.py holds the implementations):
    before_tool(ctx) -> None | Block(message)       the tool does NOT run; message = its output
    after_tool(ctx)  -> None | Rewrite(output) | Note(text)

Per-run guard state (tests passed? lookups in a row? calls already answered?) lives in
`ctx.state` — one dict per guardrail, kept in the LangGraph state under `guard_state`
(core/loop_graph binds it around every turn), so a resumed round remembers it.

Not every guardrail moves: a guard is a hook when it sits on the tool boundary. Loop-level caps
(no-action, intervention, nothing-written) and the guards inside tools (write guards, git push)
already run where they must; their registry entries say `hooks={}` and stay where they are.
"""
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

_LOCAL = threading.local()


@dataclass
class Block:
    message: str


@dataclass
class Rewrite:
    output: str


@dataclass
class Note:
    text: str


@dataclass
class GuardCtx:
    agent: str
    action: str
    args: Dict[str, Any]
    stack: Optional[str]
    state: Dict[str, Any]                 # this guardrail's own per-run state
    info: Dict[str, Any] = field(default_factory=dict)   # step, max_steps, …
    result: Optional[Dict[str, Any]] = None              # after_tool: the tool's res_data


# ─────────────────────────────────────────────────────────────── per-run state binding
def bind(state: Dict[str, Any]):
    """Make `state` the guard state for this thread (core/loop_graph does it around a turn)."""
    prev = getattr(_LOCAL, "state", None)
    _LOCAL.state = state
    return prev


def unbind(prev):
    _LOCAL.state = prev


def _state() -> Dict[str, Any]:
    st = getattr(_LOCAL, "state", None)
    if st is None:                      # outside a graph (a direct call, an eval): a fresh run
        st = _LOCAL.state = {}
    return st


def reset():
    _LOCAL.state = {}


def guard_state(gid: str) -> Dict[str, Any]:
    """A copy of one guardrail's per-run state (e.g. completion.tests_must_pass → {"passed": …}) —
    for the loop's own verdict at task_complete, which must rest on evidence, not wording."""
    return dict(_state().get(gid) or {})


def run_state(name: str) -> Dict[str, Any]:
    """A MUTABLE per-run slot (kept in the graph state with the guard state, so it survives a
    resume) for a tool that records something the round's verdict reads — Artemis's CSV disputes."""
    return _state().setdefault(name, {})


# ─────────────────────────────────────────────────────────────── the runner
def active_hooks(agent: str, point: str, stack: Optional[str]):
    """(guardrail id, hook function) for `point`, in role order, filtered by stack."""
    from core.guardrails import REGISTRY, applies, resolve
    from core.roles import load_role
    try:
        role = load_role(agent)
    except Exception:  # noqa: BLE001 — no role file: nothing declared, nothing runs
        return []
    out = []
    for gid in role.guardrails:
        g = REGISTRY.get(gid)
        if not g or agent not in g.sites or point not in g.hooks or not applies(g, stack):
            continue
        out.append((gid, resolve(g.hooks[point])))
    return out


def run_tool(agent: str, action: str, args: Dict[str, Any],
             execute: Callable[[str, Dict[str, Any]], Dict[str, Any]], **info) -> Dict[str, Any]:
    """before_tool hooks → the tool → after_tool hooks. Returns the tool's res_data; when a hook
    blocked it, {"success": False, "output": <message>, "blocked": True, "guardrail": <id>}."""
    from core.roles import stack_for
    stack = stack_for(agent)
    state = _state()
    from core.policy import mode_for
    notes = []
    for gid, hook in active_hooks(agent, "before_tool", stack):
        mode = mode_for(gid)
        if mode == "off":
            continue
        verdict = hook(GuardCtx(agent, action, args, stack, state.setdefault(gid, {}), info))
        if isinstance(verdict, Block):
            if mode == "advisory":       # the project chose to be told, not stopped
                notes.append(f"ℹ️ advisory ({gid}, project policy): {verdict.message}")
                continue
            return {"success": False, "output": verdict.message, "blocked": True, "guardrail": gid}
    res_data = execute(action, args)
    raw = res_data.get("output") if isinstance(res_data, dict) else None
    for gid, hook in active_hooks(agent, "after_tool", stack):
        mode = mode_for(gid)
        if mode == "off":
            continue
        verdict = hook(GuardCtx(agent, action, args, stack, state.setdefault(gid, {}), info, res_data))
        if isinstance(verdict, Rewrite):
            if mode == "advisory":
                notes.append(f"ℹ️ advisory ({gid}, project policy): {verdict.output}")
            else:
                res_data = dict(res_data, output=verdict.output)
        elif isinstance(verdict, Note) and verdict.text:
            notes.append(verdict.text)
    if notes:
        res_data = dict(res_data, output=str(res_data.get("output", "")) + "\n\n" + "\n\n".join(notes))
    if isinstance(res_data, dict) and res_data.get("output") != raw and "raw_output" not in res_data:
        # the model reads `output`; code that PARSES the tool's answer reads this (Prometheus
        # literal_evals get_jira_issue's dict — a fence or a note would have silently emptied it)
        res_data = dict(res_data, raw_output=raw)
    return res_data
