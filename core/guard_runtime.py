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
import logging
import os
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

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
# ── a guard that cannot decide refuses (OLY-61, 30 Dec 2026) ───────────────────────────────────
# After arXiv 2612.22175: 16% of 2,639 public agent hook scripts fail OPEN, and 94 of 100 Bash hooks
# let a call through when fed malformed input. Olympus's own: a role file that did not parse made
# every hook of that agent vanish silently (`except: return []`), and a hook that raised took the
# whole round down (before) or lost a tool's result after it had run (after). Now:
#   * role.md present but unreadable → every tool of that agent is refused (a missing file is still
#     "not an Olympus agent": evals drive fake agents; the role eval keeps every real agent's file);
#   * a declared guard whose hook cannot be loaded → refuses (before) / is reported (after);
#   * a before_tool hook that raises or answers something that is not a verdict → Block, the tool
#     does not run;
#   * an after_tool hook that raises → the tool HAS run, so its result stays with a note saying it is
#     unchecked — except a platform invariant's (tool.untrusted_fenced), whose unchecked output is
#     withheld: card text that could not be fenced never reaches the model.
FAULT = "error"      # guard_fires outcome for a guard that failed to decide


def _role_file_present(agent: str) -> bool:
    try:
        from core.roles import role_path
        return os.path.isfile(role_path(agent))
    except Exception:  # noqa: BLE001
        return False


def _refusing_hook(gid: str, why: str):
    def hook(ctx):
        return Block(f"🛑 REFUSED (fail-closed): {why} — no tool runs until it is fixed. This is the "
                     f"platform's fault, not yours: report it in your summary.")
    hook.__name__ = f"refuse_{gid}"
    return hook


def _raising_hook(why: str):
    def hook(ctx):
        raise RuntimeError(why)
    return hook


def active_hooks(agent: str, point: str, stack: Optional[str]):
    """(guardrail id, hook function) for `point`, in role order, filtered by stack."""
    from core.guardrails import REGISTRY, applies, resolve
    from core.roles import load_role
    try:
        role = load_role(agent)
    except Exception as e:  # noqa: BLE001
        if not _role_file_present(agent):
            return []        # not an Olympus agent: nothing declared, nothing runs
        why = f"{agent}'s role file cannot be read ({type(e).__name__}: {str(e)[:160]})"
        return [("runtime.role_tools", _refusing_hook("runtime.role_tools", why))] \
            if point == "before_tool" else []
    out = []
    for gid in role.guardrails:
        g = REGISTRY.get(gid)
        if not g or agent not in g.sites or point not in g.hooks or not applies(g, stack):
            continue
        try:
            out.append((gid, resolve(g.hooks[point])))
        except Exception as e:  # noqa: BLE001
            why = f"guardrail {gid}'s {point} hook {g.hooks[point]} cannot be loaded ({type(e).__name__}: {e})"
            out.append((gid, _refusing_hook(gid, why) if point == "before_tool" else _raising_hook(why)))
    return out


def _mode(gid: str) -> str:
    try:
        from core.policy import mode_for
        return mode_for(gid)
    except Exception:  # noqa: BLE001 — policy unreadable = the guard enforces
        return "enforce"


def run_tool(agent: str, action: str, args: Dict[str, Any],
             execute: Callable[[str, Dict[str, Any]], Dict[str, Any]], **info) -> Dict[str, Any]:
    """before_tool hooks → the tool → after_tool hooks. Returns the tool's res_data; when a hook
    blocked it, {"success": False, "output": <message>, "blocked": True, "guardrail": <id>}.
    A refusal the round has already met once carries how earlier rounds got past it (_recall)."""
    return _recall(agent, action, _run_tool(agent, action, args, execute, **info))


JIT_AFTER = 2       # the Nth refusal of the same rule in a round is the struggle that earns the recall


def _recall(agent: str, action: str, res_data):
    """REM's gate (arXiv 2610.27377, NeurIPS 2026 CLEA workshop: inject a compact memory at the start,
    withhold the costly detail until the agent is seen struggling, evict it after one exposure —
    27.6% vs 24.9% resolved at 17% lower cost; dumping it all up front did not help). Olympus's
    compact memory is the lessons brief in a fresh round's first message; the detail is the record
    of how earlier rounds' accepted call differed from their last refused one (core/worked.fixes).
    The gate: this round meets the same rule for the JIT_AFTER-th time. Eviction: each rule's
    recall is shown once per round (kept in the guard state, so a resume remembers). ONODE-80
    (19 Dec 2026) sent the identical refused save three times. LESSONS_JIT=0 turns it off.

    The recall is then judged by what follows (S-Code, arXiv 2612.07455 — a shared Skill needs
    evaluators other than its publisher): the next call of the same action accepted = it helped,
    refused for the same rule again = it missed (core/worked.record_outcome; fixes() shares a fix that
    helped on other cards and stops showing one that keeps missing)."""
    import os
    try:
        if not isinstance(res_data, dict) or (os.getenv("LESSONS_JIT") or "1").strip().lower() in ("0", "false", "off", "no"):
            return res_data
        from core import lessons as L
        if not L.enabled():
            return res_data
        out = str(res_data.get("output") or "")
        refused = bool(res_data.get("blocked") or L._REFUSAL.match(out))
        jit = _state().setdefault("_recall", {"seen": {}, "shown": []})
        pending = jit.setdefault("pending", {})       # action -> the recall waiting for its verdict
        if not refused and action not in pending:
            return res_data
        from core import worked
        from core.agent_context import get_issue_key
        key = get_issue_key() or ""
        if not key:
            return res_data
        sigs = [sig for sig, _ in L.items(out)] if refused else []
        waiting = pending.get(action)
        if waiting and (not refused or waiting["sig"] in sigs):
            worked.record_outcome(agent, key, action, waiting["sig"], waiting["cards"], helped=not refused)
            pending.pop(action, None)
        if not refused:
            return res_data
        after = int(os.getenv("LESSONS_JIT_AFTER") or JIT_AFTER)
        note = ""
        asked = jit.setdefault("asked", [])
        for sig in sigs:
            k = f"{action}|{sig}"
            jit["seen"][k] = jit["seen"].get(k, 0) + 1
            if not note and jit["seen"][k] >= after and k not in jit["shown"] and k not in asked:
                asked.append(k)
                n, cards = worked.jit_recall(agent, key, action, sig)
                # every moment the gate opens is counted, shown or not: "the agent struggled and
                # the record had nothing to show" is REM's coverage gap (core.worked --recall)
                worked.record_recall(agent, key, action, sig, cards if n else [])
                if n:
                    note = n
                    jit["shown"].append(k)
                    pending[action] = {"sig": sig, "cards": cards}
        if note:
            from core.untrusted import fence_memory
            res_data = dict(res_data, output=out + "\n\n" + fence_memory(note, "recalled fixes", key, agent))
    except Exception:  # noqa: BLE001 — a memory that fails must never change what the tool answered
        return res_data
    return res_data


def recall_unframed(agent: str, before: list, after: list) -> bool:
    """The same recall for a refusal the LOOP gave before any tool ran ("🛑 ERROR: You used
    'LAST_CODE_BLOCK' but didn't write a Markdown block…") — it never passes through run_tool, so
    Hephaestus met that rule four times on ONODE-86 (20 Dec 2026) with nothing recalled. Called by
    the graph's turn node while the guard state is bound; appends the note to the turn's last
    message in place. True when a note was added."""
    try:
        if not agent or len(after or []) <= len(before or []) or len(after) < 2:
            return False
        a, u = after[-2], after[-1]
        if not (isinstance(a, dict) and isinstance(u, dict)
                and a.get("role") == "assistant" and u.get("role") == "user"):
            return False
        from core import lessons as L
        body = str(u.get("content") or "")
        if L._FRAME.match(body) or not L._REFUSAL.match(body):
            return False                  # a tool's answer: run_tool already judged it
        from core import worked
        action = worked._parse(a.get("content"))[0]
        if not action:
            return False
        res = _recall(agent, action, {"output": body})
        new = str((res or {}).get("output") or "")
        if new and new != body:
            after[-1] = dict(u, content=new)
            return True
    except Exception:  # noqa: BLE001 — a memory that fails never changes the round
        return False
    return False


def _run_tool(agent: str, action: str, args: Dict[str, Any],
              execute: Callable[[str, Dict[str, Any]], Dict[str, Any]], **info) -> Dict[str, Any]:
    from core.roles import stack_for
    from core.guard_fires import fired
    try:
        stack = stack_for(agent)
    except Exception:  # noqa: BLE001 — the stack is an input to the hooks, never a reason to skip them
        stack = None
    state = _state()
    notes = []
    for gid, hook in active_hooks(agent, "before_tool", stack):
        mode = _mode(gid)
        if mode == "off":
            continue
        try:
            verdict = hook(GuardCtx(agent, action, args, stack, state.setdefault(gid, {}), info))
        except Exception as e:  # noqa: BLE001 — a guard that cannot decide refuses (OLY-61)
            fired(gid, FAULT, agent=agent, detail=f"{action}: {type(e).__name__}")
            logger.warning(f"🛑 {agent}: guard {gid} raised on {action} — refused: {type(e).__name__}: {e}")
            return {"success": False, "blocked": True, "guardrail": gid, "guard_error": True,
                    "output": (f"🛑 REFUSED (fail-closed): guardrail {gid} could not check this call "
                               f"({type(e).__name__}: {str(e)[:200]}), so the tool was NOT run. Check the "
                               f"arguments you sent (types, required fields) and send the call again; if it "
                               f"keeps failing, report it in your summary — it is the platform's fault.")}
        if verdict is not None and not isinstance(verdict, (Block, Note)):
            fired(gid, FAULT, agent=agent, detail=f"{action}: verdict {type(verdict).__name__}")
            return {"success": False, "blocked": True, "guardrail": gid, "guard_error": True,
                    "output": (f"🛑 REFUSED (fail-closed): guardrail {gid} answered something that is not a "
                               f"verdict ({type(verdict).__name__}), so the tool was NOT run. Report it in "
                               f"your summary — it is the platform's fault.")}
        if isinstance(verdict, Note):
            if verdict.text:
                notes.append(verdict.text)
            continue
        if isinstance(verdict, Block):
            fired(gid, "advisory" if mode == "advisory" else "block", agent=agent, detail=action)  # OLY-52
            if mode == "advisory":       # the project chose to be told, not stopped
                notes.append(f"ℹ️ advisory ({gid}, project policy): {verdict.message}")
                continue
            return {"success": False, "output": verdict.message, "blocked": True, "guardrail": gid}
    from core.untrusted import unneutralize
    res_data = execute(action, unneutralize(args))   # OLY-62: a fenced file copied into an edit still matches
    raw = res_data.get("output") if isinstance(res_data, dict) else None
    if not isinstance(res_data, dict):     # a tool that answered a bare string is still an answer
        res_data = {"success": True, "output": "" if res_data is None else str(res_data)}
    # the fence wraps what the other after-hooks have already read and said (OLY-62): a hook that
    # reads "Repo gates: PASSED" at the start of the output must see the output, not the marker
    after = sorted(active_hooks(agent, "after_tool", stack), key=lambda gh: gh[0] == "tool.untrusted_fenced")
    for gid, hook in after:
        mode = _mode(gid)
        if mode == "off":
            continue
        try:
            verdict = hook(GuardCtx(agent, action, args, stack, state.setdefault(gid, {}), info, res_data))
        except Exception as e:  # noqa: BLE001 — the tool has run; say its result is unchecked (OLY-61)
            fired(gid, FAULT, agent=agent, detail=f"{action}: {type(e).__name__}")
            logger.warning(f"⚠️ {agent}: after-guard {gid} raised on {action}: {type(e).__name__}: {e}")
            from core.policy import INVARIANTS
            if gid in INVARIANTS:
                res_data = dict(res_data, success=False, guard_error=True,
                                output=(f"🛑 OUTPUT WITHHELD (fail-closed): {action} ran, but platform guardrail "
                                        f"{gid} could not check its answer ({type(e).__name__}), and an "
                                        f"unchecked answer of this kind is never shown. Report it in your "
                                        f"summary — it is the platform's fault."))
                raw = None
            else:
                notes.append(f"⚠️ guardrail {gid} could not check this result ({type(e).__name__}: "
                             f"{str(e)[:160]}) — the tool DID run; treat what it did as unchecked.")
            continue
        if isinstance(verdict, (Rewrite, Note)) and (not isinstance(verdict, Note) or verdict.text):
            fired(gid, "note" if isinstance(verdict, Note) else ("advisory" if mode == "advisory" else "rewrite"),
                  agent=agent, detail=action)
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
