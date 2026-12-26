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
resumable as it is: the same context leads to the same dead end. Only `halted` rounds resume.
But a finished round CAN be continued with something NEW to say — `follow_up="…"` (5 Nov 2026,
ONODE-14: Artemis finished twice on a visual-regression round that two repo changes outside his
reach had broken — Maestro's screenshot folder, then `.gitignore`; each fix meant a fresh job that
spent ten turns re-reading what the last one knew). With a follow-up the thread reopens at its
last turn: the whole history, plus one user message carrying the news; the stall counters reset;
the step budget is `max_steps` more from where it stopped. The finished thread therefore keeps
its LAST state in full (one checkpoint, not a tombstone) — `continue_state` is what the
follow-up is appended to.
LangGraph is used WITHOUT LangChain chat models — a turn calls query_qwen exactly as before, so
the parser, the history recorder and the token cap are untouched.

Checkpoints: logs/checkpoints/<agent>.sqlite (CHECKPOINT_DIR relocates, LOOP_CHECKPOINT=0 turns
it off — the loop then runs exactly as before, without resume). A checkpoint is the WHOLE
state at every turn, so finished threads are pruned to a tombstone (SOB2-12's first live round
left 28 of them, 11.7 MB, for 26 turns).
"""
import os

COMMON_KEYS = ("step", "max_steps", "job_id", "done", "result", "halted", "guard_state")

# per-round stall counters an agent keeps in its state — a continued round starts them over
# (the verdict they produced is in the history; the follow-up is the reason to try again)
CONTINUE_RESET = ("no_action_turns", "consecutive_write_rejects", "consecutive_save_rejects",
                  "repeated_rejections", "consecutive_test_failures", "read_only_streak",
                  "same_read_repeats", "dod_rejects", "refused_reads_in_a_row", "budget_warned",
                  "final_result")


def follow_up_message(text: str, ended: str = "") -> dict:
    """The one user message a continued round starts with."""
    head = "📨 FOLLOW-UP from the person running this pipeline"
    if ended:
        head += f" (your previous round ended: {str(ended)[:300]})"
    return {"role": "user", "content":
            f"{head}:\n\n{text.strip()}\n\n"
            "Continue from where you stopped — your workspace and branch are as you left them and "
            "everything you read is still in this conversation. If the message says the repository "
            "changed, refresh the workspace first (git_setup_workspace resumes your branch and "
            "brings main in); otherwise act on the message directly and finish with task_complete."}


def continue_state(saved: dict, follow_up: str, max_steps: int) -> dict:
    """The state patch that reopens a finished thread: done cleared, the follow-up appended to the
    history, stall counters reset, `max_steps` more steps from where it stopped."""
    patch = {"done": False, "result": None, "halted": None,
             "max_steps": int(saved.get("step") or 0) + int(max_steps),
             "history": list(saved.get("history") or []) + [follow_up_message(follow_up, saved.get("result"))]}
    for k in CONTINUE_RESET:
        if k in saved:
            v = saved[k]
            patch[k] = False if isinstance(v, bool) else (0 if isinstance(v, int) else None)
    return patch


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


def build_graph(turn, state_keys, extra_keys=(), checkpointer=None, agent: str = "", job_id: str = ""):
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
        before = list(st.get("history") or [])     # a turn may append to the list in place
        try:
            out = turn(st)
            if agent:
                # a refusal the loop itself gave (no tool ran) gets the same REM recall as a tool's
                guard_runtime.recall_unframed(agent, before, (out or {}).get("history") or [])
        finally:
            guard_runtime.unbind(prev)
        out = dict(out)
        out["guard_state"] = gs
        if agent:
            # every refusal this turn produced goes into the project's lesson log (core/lessons)
            try:
                from core import lessons
                lessons.observe(agent, before, out.get("history") or [])
            except Exception:  # noqa: BLE001 — a log that cannot be written never stops a round
                pass
            # …and what the turn's tools answered goes into the record of what worked (core/worked)
            try:
                from core import worked
                worked.observe(agent, job_id, before, out.get("history") or [])
            except Exception:  # noqa: BLE001
                pass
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


def with_lessons(agent: str, task: str, start: dict) -> dict:
    """A FRESH round's first user message carries what this project's earlier rounds were refused
    for (core/lessons, OLY-47) and what its finished rounds read and ran (core/worked). Here, for
    every loop agent at once — four agents build their system prompt at import, before the card is
    known, so a prompt-level brief would never reach them. A resumed or continued round already
    has its own history and gets nothing."""
    try:
        import re as _re
        from core import lessons
        key = ""
        try:
            from core.agent_context import get_issue_key
            key = get_issue_key() or ""
        except Exception:  # noqa: BLE001
            pass
        if not key:
            m = _re.search(r"\b[A-Z][A-Z0-9]+-\d+\b", str(task or ""))
            key = m.group(0) if m else ""
        text = lessons.brief(agent, key)
        try:
            from core import worked
            did = worked.brief(agent, key)
        except Exception:  # noqa: BLE001
            did = ""
        hist = list(start.get("history") or [])
        i = next((n for n, m in enumerate(hist) if m.get("role") == "user"), None)
        if not (text or did) or i is None:
            return start
        # memory is a record of OTHER rounds, fenced (26 Dec 2026, arXiv 2612.40629): it may quote
        # card text, and a shared fix crosses projects
        from core.untrusted import fence_memory
        text = fence_memory(text, "refusal lessons", key, agent) if text else ""
        did = fence_memory(did, "finished rounds", key, agent) if did else ""
        hist[i] = dict(hist[i], content="\n\n".join(
            t for t in (str(hist[i].get("content") or ""), text, did) if t))
        name = lessons.who(agent)
        if text:
            print(f"📚 {name}: {text.count(chr(10) + chr(10)) - 1} lesson(s) from earlier {key.split('-')[0]} rounds (fenced)")
        if did:
            print(f"🧭 {name}: what {key.split('-')[0]}'s finished rounds read and ran ({len(did)} chars)")
        return dict(start, history=hist)
    except Exception:  # noqa: BLE001 — advice; failing to build it never stops a round
        return start


def run_loop(agent: str, job_id: str, max_steps: int, task: str, state_keys, initial_state,
             turn, resume: bool = False, resume_hint: str = "", extra_keys=(),
             follow_up: str = "") -> dict:
    """Drive the loop; returns the final state, or {"refused": <message>} when a resume cannot
    proceed. The caller reads `done`/`result`/`halted` and runs its own post-loop code.
    `follow_up` (with resume=True) continues a FINISHED job: its last state + one user message."""
    checkpointer = make_checkpointer(agent)
    graph = build_graph(turn, state_keys, extra_keys, checkpointer, agent=agent, job_id=job_id)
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
        elif saved.get("done") and follow_up and follow_up.strip():
            if not saved.get("history"):
                print(f"❌ job {job_id} ended before 5 Nov 2026 — only its verdict was kept, nothing to continue")
                return {"refused": (f"❌ Cannot continue {job_id}: its history was not kept "
                                    f"(verdict: {str(saved.get('result'))[:160]}). Start a new job instead.")}
            print(f"📨 CONTINUING job {job_id} after it ended at step {saved.get('step')} "
                  f"({str(saved.get('result'))[:120]}) — follow-up: {follow_up.strip()[:200]}")
            graph.update_state(cfg, continue_state(saved, follow_up, max_steps), as_node="turn")
            cfg = graph_config(job_id, int(saved.get("step") or 0) + max_steps)
        elif saved.get("done"):
            print(f"❌ job {job_id} already ended as determined: {str(saved.get('result'))[:200]}")
            return {"refused": (f"❌ Cannot resume {job_id}: that round ended on its own verdict "
                                f"({str(saved.get('result'))[:160]}). Start a new job, or continue "
                                f"this one with follow_up=\"<what changed>\" (--say on the CLI).")}
        elif follow_up and follow_up.strip():
            # a job that stopped WITHOUT a verdict (halted, or out of steps) continued with news:
            # the same reopening as a finished one — history + one message, `max_steps` more
            # steps from where it stopped. ONODE-29 (7 Nov 2026): Athena's round ended on
            # max_steps, the follow-up kept the old budget, and the continuation ended at once.
            print(f"📨 CONTINUING job {job_id} after it stopped at step {saved.get('step')} "
                  f"({saved.get('halted') or 'max_steps'}) — follow-up: {follow_up.strip()[:200]}")
            graph.update_state(cfg, continue_state(saved, follow_up, max_steps), as_node="turn")
            cfg = graph_config(job_id, int(saved.get("step") or 0) + max_steps)
        else:
            stopped = saved.get("halted") or "max_steps"
            # a plain resume of a job that ran OUT of steps gets `max_steps` more; a halted one
            # keeps the budget it had (it still has steps left)
            budget = max_steps if int(saved.get("step") or 0) < max_steps else int(saved.get("step") or 0) + max_steps
            print(f"⏯️ RESUMING job {job_id} at step {saved['step'] + 1} (stopped because: {stopped}; "
                  f"budget {budget})")
            # as_node="turn": the routing edge re-evaluates from the restored state, so a
            # thread that reached END (halted / out of steps) can continue.
            graph.update_state(cfg, {"halted": None, "max_steps": budget}, as_node="turn")
            cfg = graph_config(job_id, budget)
    else:
        start = initial_state(task, job_id, max_steps)

    if start is not None:
        start = with_lessons(agent, task, start)
    final = dict(graph.invoke(start, cfg))
    try:        # the round's verdict closes its entry in the record of what worked (core/worked)
        from core import worked
        worked.round_end(agent, job_id, final)
    except Exception:  # noqa: BLE001 — a record that cannot be written never fails a round
        pass
    if final.get("done"):
        # A finished round's checkpoints are the whole history at EVERY turn. Keep only the last
        # one — the full final state — so a plain resume=True is still refused with the verdict,
        # and a resume with a follow_up continues from exactly here (continue_state).
        if checkpointer is not None:
            try:
                checkpointer.delete_thread(job_id)
                graph.update_state(cfg, dict(final, done=True, halted=None), as_node="turn")
            except Exception as e:  # noqa: BLE001
                print(f"⚠️ checkpoint cleanup skipped: {e}")
    elif final.get("halted"):
        print(f"⏸️ HALTED at step {final['step']}: {final['halted']}\n"
              f"   resumable: {resume_hint or f'job_id={job_id!r}, resume=True'}")
    return final
