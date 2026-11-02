"""The agent loop as a LangGraph graph — one runtime for every agent (1 Nov 2026).

Why: a round that stops for a reason that is NOT the round's own fault — LLM outage,
RUN_TOKEN_CAP, a crash, a kill — should resume from the turn it stopped at with the same history
and counters, instead of starting a fresh job that re-reads every file. Hephaestus piloted this
(05b048f, proven live on SOB2-12: halted at turn 7 by the token cap, resumed at turn 8); the
user then asked for every agent. This module is that pilot's scaffolding lifted out of
agents/hephaestus/agent.py so the five loops share ONE implementation of checkpoint / resume /
refuse / cleanup, and a fix lands in all of them.

How an agent plugs in (see any agents/<agent>/agent.py):
  _STATE_KEYS      the loop's local variables that must survive a turn (plain JSON values)
  _EXTRA_KEYS      state entries packed by hand (objects with to_state/from_state: progress…)
  _initial_state() the old pre-loop block, returning the first state dict
  _turn(st)        the old `for step in range(max_steps):` body, lifted VERBATIM, whose exits
                   became exceptions: `return X` → raise Done(X) · the LLM-error return →
                   raise Halt(msg) · an outer `continue` → raise Next()
  run_loop(...)    drives the graph: fresh or resume, prints the halt/resume lines, replaces a
                   finished thread by a small tombstone so a later resume is still refused

A round that ends on its own verdict (stalled, determined, done) is `done` and is NOT
resumable: the same context leads to the same dead end. Only `halted` rounds resume.
LangGraph is used WITHOUT LangChain chat models — a turn calls query_qwen exactly as before, so
the parser, the history recorder and the token cap are untouched.

Checkpoints: logs/checkpoints/<agent>.sqlite (CHECKPOINT_DIR relocates, LOOP_CHECKPOINT=0 turns
it off — the loop then runs exactly as before, without resume). A checkpoint is the WHOLE
state at every turn, so finished threads are pruned to a tombstone (SOB2-12's first live round
left 28 of them, 11.7 MB, for 26 turns).
"""
import os

COMMON_KEYS = ("step", "max_steps", "job_id", "done", "result", "halted", "guard_state")


class Done(BaseException):
    """The round finished or is determined; `value` is what the agent's run function returns."""

    def __init__(self, value=None):
        self.value = value


class Halt(BaseException):
    """The round stopped for an external reason — resumable."""


class Next(BaseException):
    """Outer-loop `continue`: nothing to execute this turn, go to the next."""


def checkpoint_path(agent: str) -> str:
    d = os.getenv("CHECKPOINT_DIR") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs", "checkpoints")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{agent.lower()}.sqlite")


def make_checkpointer(agent: str):
    """SqliteSaver on logs/checkpoints/<agent>.sqlite — LOOP_CHECKPOINT=0 turns it off.
    Fail-open: if the saver cannot be created the round still runs, just without resume."""
    if str(os.getenv("LOOP_CHECKPOINT", "1")).strip().lower() in ("0", "false", "no", ""):
        return None
    try:
        import sqlite3
        from langgraph.checkpoint.sqlite import SqliteSaver
        saver = SqliteSaver(sqlite3.connect(checkpoint_path(agent), check_same_thread=False))
        saver.setup()
        return saver
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ checkpointer unavailable ({e}) — running without resume support")
        return None


def build_graph(turn, state_keys, extra_keys=(), checkpointer=None):
    """One node = one turn; the edge loops until done / halted / out of steps.
    LangGraph drops state entries that are not in the schema, so every key is declared."""
    from typing import TypedDict
    from langgraph.graph import StateGraph, START, END

    keys = dict.fromkeys(tuple(state_keys) + tuple(extra_keys) + COMMON_KEYS)
    State = TypedDict("LoopState", {k: object for k in keys}, total=False)

    def route(st):
        if st.get("done") or st.get("halted") or st["step"] >= st["max_steps"]:
            return END
        return "turn"

    def node(st):
        # guardrails that run from the role file keep per-run state (core/guard_runtime); bind it
        # around the turn so it is checkpointed with everything else and survives a resume
        from core import guard_runtime
        gs = dict(st.get("guard_state") or {})
        prev = guard_runtime.bind(gs)
        try:
            out = turn(st)
        finally:
            guard_runtime.unbind(prev)
        out = dict(out)
        out["guard_state"] = gs
        return out

    g = StateGraph(State)
    g.add_node("turn", node)
    g.add_edge(START, "turn")
    g.add_conditional_edges("turn", route, {END: END, "turn": "turn"})
    return g.compile(checkpointer=checkpointer)


def graph_config(job_id: str, max_steps: int) -> dict:
    return {"configurable": {"thread_id": job_id}, "recursion_limit": max_steps + 50}


def checkpoint_state(agent: str, turn, state_keys, job_id: str, extra_keys=()) -> dict:
    """The saved state of a job (empty dict if none) — for tooling and evals."""
    cp = make_checkpointer(agent)
    if cp is None:
        return {}
    graph = build_graph(turn, state_keys, extra_keys, cp)
    snap = graph.get_state(graph_config(job_id, 0))
    return dict(snap.values or {})


def pack_locals(st: dict, local_vars: dict, state_keys, step: int, advance: bool) -> None:
    """The one place a turn writes its locals back into the state (called from `finally`).
    A halted turn did not happen — it is replayed on resume — so `step` does not advance."""
    for k in state_keys:
        st[k] = local_vars[k]
    st["step"] = step + (1 if advance else 0)


def run_loop(agent: str, job_id: str, max_steps: int, task: str, state_keys, initial_state,
             turn, resume: bool = False, resume_hint: str = "", extra_keys=()) -> dict:
    """Drive the loop; returns the final state, or {"refused": <message>} when a resume cannot
    proceed. The caller reads `done`/`result`/`halted` and runs its own post-loop code."""
    checkpointer = make_checkpointer(agent)
    graph = build_graph(turn, state_keys, extra_keys, checkpointer)
    cfg = graph_config(job_id, max_steps)
    start = None
    if resume:
        if checkpointer is None:
            print("❌ resume requested but checkpointing is off (LOOP_CHECKPOINT=0)")
            return {"refused": "❌ Cannot resume: checkpointing is disabled."}
        saved = dict(graph.get_state(cfg).values or {})
        if not saved:
            print(f"ℹ️ no checkpoint for job {job_id} — starting fresh")
            start = initial_state(task, job_id, max_steps)
        elif saved.get("done"):
            print(f"❌ job {job_id} already ended as determined: {str(saved.get('result'))[:200]}")
            return {"refused": (f"❌ Cannot resume {job_id}: that round ended on its own verdict "
                                f"({str(saved.get('result'))[:160]}). Start a new job instead.")}
        else:
            print(f"⏯️ RESUMING job {job_id} at step {saved['step'] + 1} "
                  f"(stopped because: {saved.get('halted') or 'max_steps'})")
            # as_node="turn": the routing edge re-evaluates from the restored state, so a
            # thread that reached END (halted / out of steps) can continue.
            graph.update_state(cfg, {"halted": None, "max_steps": max_steps}, as_node="turn")
    else:
        start = initial_state(task, job_id, max_steps)

    final = dict(graph.invoke(start, cfg))
    if final.get("done"):
        # A finished round refuses resume anyway, and its checkpoints are the whole history at
        # every turn. Replace the thread by one small tombstone (done + verdict) so a later
        # resume=True is still refused with the original verdict instead of starting over.
        if checkpointer is not None:
            try:
                checkpointer.delete_thread(job_id)
                graph.update_state(cfg, {"done": True, "result": final.get("result"),
                                         "step": final.get("step"), "halted": None,
                                         "max_steps": max_steps}, as_node="turn")
            except Exception as e:  # noqa: BLE001
                print(f"⚠️ checkpoint cleanup skipped: {e}")
    elif final.get("halted"):
        print(f"⏸️ HALTED at step {final['step']}: {final['halted']}\n"
              f"   resumable: {resume_hint or f'job_id={job_id!r}, resume=True'}")
    return final
