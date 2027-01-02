"""Is this round still going anywhere?

A round can burn its whole step budget while looking busy: the agent edits a file, runs the
tests, reads the same failure, edits again. Every existing stop condition is about a STREAK —
consecutive write rejections, consecutive test failures — so a single passing run in between
resets the counter and the round runs to exhaustion.

PLRS-86 spent 75 steps that way. `test_profile_shows_own_vehicles_only` failed four separate
times, on an assertion that could never pass (it looked for a plate that is the add-form's own
placeholder, so it is on every user's page). Nothing stopped it, for two reasons worth keeping
apart:

  - the existing detector looked for the words "FAILURES"/"ERRORS" in the output. Neither
    appears in what `pytest -v` hands back through the tool, so the counter never incremented
    once in 28,000 lines of log;
  - even had it fired, "consecutive" is the wrong shape. What matters is that the SAME failure
    came back, whatever happened in between.

So identity, not streaks. A signature names WHICH tests failed and what they asserted; seeing
one four times means the last three edits were aimed at the wrong thing, and the honest thing
to do is end the round and say so.
"""
import re

# Both numbers are measured against the 104 rounds in logs/hephaestus, not chosen by feel.
#
# WARN at 4: three edits have already been aimed at this failure and none moved it. Warning is
# free — it ends no round — and it lands at the moment the agent is about to spend the rest of
# its budget re-aiming. A hard stop here would have killed 4 of 20 rounds that went on to
# SUCCEED, which is the more expensive mistake: a card gets two rounds, so a wrongly-killed
# round costs half the card's chances.
#
# STOP at 8: on that same archive, zero successful rounds ever repeat one failure eight times,
# while 14 doomed rounds do — and are cut short by 237 result-blocks in total.
WARN_LIMIT = 4
STOP_LIMIT = 8
DEFAULT_LIMIT = STOP_LIMIT

# A pytest id, not a word that happens to follow "ERROR". The agent's own logging prints lines
# beginning with ERROR all round long, and matching those made the tracker fire on `LOG:` —
# stopping rounds for a signature that had nothing to do with any test. An id must look like
# one: a path with `::`, or at least a .py file.
_FAILED_TEST = re.compile(r"^(?:FAILED|ERROR)\s+(\S+\.py(?:::\S+)?)", re.M)
# Robot's console prints `FAIL: <Suite>.<TC-nnn_Name>` — require the dotted case name.
_ROBOT_FAIL = re.compile(r"^FAIL:\s*(\S+\.TC-\d+\S*)", re.M)
# vitest names a failing test `FAIL  tests/x.test.ts > suite > name`, jest `● Suite › name` —
# the same per-test identity pytest prints, so a Node round that keeps re-failing one test is
# seen exactly like a Python one (2 Nov 2026; before, only the bare count was read)
_JS_FAIL = re.compile(r"^\s*FAIL\s+(\S+\.(?:test|spec)\.[cm]?[jt]sx?\s*>.*\S)\s*$", re.M)
_JEST_FAIL = re.compile(r"^\s*●\s+(.+›.*\S)\s*$", re.M)
_COUNTS = re.compile(r"\b(\d+)\s+(?:failed|failures)\b", re.I)
_ASSERT = re.compile(r"^E\s+(\w*(?:Error|Exception)\b.*|assert .*)$", re.M)


def failure_signatures(output: str) -> list:
    """Every failure the output names, each as its own stable signature.

    ONE PER FAILING TEST, deliberately — not one for the run. The stuck test is usually stuck
    while its neighbours get fixed around it, so a signature covering "the set that failed"
    changes every time the set shrinks and the repeat disappears. PLRS-86's
    test_profile_shows_own_vehicles_only failed four times across four different sets; counted
    per set it looks like three unrelated situations, counted per test it is one test nobody is
    fixing.

    Built from the identities pytest and Robot already print, never from timings, paths or
    counts, which differ run to run and would make every repeat look new.
    """
    if not output:
        return []
    text = re.sub(r"\[[0-9;]*[A-Za-z]", "", str(output))   # colour codes hide the ids

    ids = (_FAILED_TEST.findall(text) or _ROBOT_FAIL.findall(text)
           or _JS_FAIL.findall(text) or _JEST_FAIL.findall(text))
    if ids:
        return ["test:" + i.strip() for i in sorted(set(i.strip() for i in ids))[:12]]

    # No per-test lines survived (truncated output, a bare "1 failed"). Fall back to the
    # assertion text, which is what the agent is actually reading.
    asserts = _ASSERT.findall(text)
    if asserts:
        return ["assert:" + a.strip()[:120] for a in sorted(set(asserts))[:4]]

    counts = _COUNTS.findall(text)
    if counts and any(int(c) > 0 for c in counts):
        return ["count:" + ",".join(counts)]
    return []


def failure_signature(output: str) -> str | None:
    """The whole-run signature — kept for callers that want one string."""
    sigs = failure_signatures(output)
    return "|".join(sigs) if sigs else None


class ProgressTracker:
    """Counts how often each failure signature comes back within one round."""

    def __init__(self, warn_limit: int = WARN_LIMIT, stop_limit: int = STOP_LIMIT):
        self.warn_limit = warn_limit
        self.stop_limit = stop_limit
        self.seen = {}
        self.warned = set()
        self.last = []

    def to_state(self) -> dict:
        """Plain data for a checkpoint — the sets/dicts a tracker holds, nothing else."""
        return {"warn_limit": self.warn_limit, "stop_limit": self.stop_limit,
                "seen": dict(self.seen), "warned": sorted(self.warned), "last": list(self.last)}

    @classmethod
    def from_state(cls, d: dict):
        p = cls(d.get("warn_limit", WARN_LIMIT), d.get("stop_limit", STOP_LIMIT))
        p.seen = dict(d.get("seen", {}))
        p.warned = set(d.get("warned", []))
        p.last = list(d.get("last", []))
        return p

    def record(self, output: str):
        """Feed a command result. Returns None, ("warn", msg) or ("stop", msg).

        A run with no failure clears nothing on purpose: a round that alternates green and red
        on the SAME test is not progressing either, and that alternation is exactly what let
        PLRS-86 run to exhaustion past a counter that only understood streaks.
        """
        sigs = failure_signatures(output)
        self.last = sigs
        for sig in sigs:
            self.seen[sig] = self.seen.get(sig, 0) + 1
        for sig in sigs:
            n = self.seen[sig]
            if n >= self.stop_limit:
                return "stop", (
                    f"❌ FAILED: `{sig}` has failed {n} times this round. The {n - 1} edits "
                    f"since the first one did not move it, so the DIAGNOSIS is wrong rather "
                    f"than the fix — ending the round for finalize instead of spending the "
                    f"rest of the budget re-aiming at the same target.")
        for sig in sigs:
            n = self.seen[sig]
            if n >= self.warn_limit and sig not in self.warned:
                self.warned.add(sig)
                return "warn", (
                    f"\n\n🔁 NO PROGRESS — `{sig}` has now failed {n} times. Your last "
                    f"{n - 1} edits did not move it, which almost never means the fix was "
                    f"nearly right.\n"
                    f"👉 Ask whether this assertion CAN pass at all. Re-read what the test "
                    f"asserts and what the code actually produces — the value it looks for may "
                    f"be present (or absent) for a reason that has nothing to do with the "
                    f"behaviour under test: a placeholder in the template, a fixture shared "
                    f"with another case, a string that appears on every page.\n"
                    f"👉 If the test is wrong, fix the TEST and say so. If you cannot make it "
                    f"pass honestly, call task_complete and report what the code really does — "
                    f"that is a finding, not a failure.")
        return None


class RepeatedCallGuard:
    """The same call answered the same way, again: the round is standing still.

    ProgressTracker above counts repeated FAILURES. This counts repeated NON-EVENTS — a call
    that succeeds, changes nothing, and gets made again. SCRUM-37 (25 Aug) lost an Athena round
    to `git_pull` returning, fourteen times, a success message whose own text reads "This is
    NORMAL and is not an error to retry. Carry on with the actual work." Advice inside a result
    cannot stop a model that is not reading results; a mechanism can.

    Used by the agent loops: record every (action, args, result). On the `limit`-th identical
    triple the guard returns a directive AND the caller skips the execution — repeating a call
    whose answer is already known cannot produce a new answer, only a smaller step budget.
    """

    def __init__(self, limit: int = 3):
        self.limit = limit
        self.seen = {}
        self.last = {}    # "action|args" -> the last real answer that call got

    def to_state(self) -> dict:
        """Plain-JSON form for the loop checkpoint (core/loop_graph.py)."""
        return {"limit": self.limit, "seen": dict(self.seen), "last": dict(self.last)}

    @classmethod
    def from_state(cls, d: dict):
        g = cls(int((d or {}).get("limit", 3)))
        g.seen = dict((d or {}).get("seen") or {})
        g.last = dict((d or {}).get("last") or {})
        return g

    @staticmethod
    def _sig(action, args, result) -> str:
        import json as _json
        import hashlib as _hl
        # the WHOLE args, hashed: a detached CSV / file body rides in args["content"], and a cut at
        # 300 chars made two saves of DIFFERENT content one call (ONODE-12: Athena's 4th corrected
        # CSV was skipped as a repeat of three earlier, different ones)
        # A command that grows by repeating its own clause is the same call (OLY-67, ONODE-110 1 Jan
        # 2027: each of ~25 run_commands was the last plus one more identical `console.log(...)`, each
        # answered one more `null`; no two were identical and the round ended at step 52). Repeated
        # clauses of a command, and repeated lines of an answer, count once.
        if isinstance(args, dict) and isinstance(args.get("command"), str):
            args = {**args, "command": "; ".join(dict.fromkeys(
                c.strip() for c in args["command"].split(";") if c.strip()))}
        try:
            raw = _json.dumps(args, sort_keys=True, ensure_ascii=False)
        except Exception:
            raw = str(args)
        a = _hl.sha1(raw.encode("utf-8", "replace")).hexdigest()[:16]
        lines = [ln for i, ln in enumerate(str(result or "").splitlines())
                 if i == 0 or ln != str(result or "").splitlines()[i - 1]]
        # ผลลัพธ์ยาวๆ ต่างกันแค่ timestamp/ตัวเลขเล็กน้อยไม่ควรนับเป็นคนละอย่าง — ตัดหัวมาพอ
        return f"{action}|{a}|{' '.join(' '.join(lines).split())[:200]}"

    def record(self, action: str, args: dict, result) -> str:
        """คืนข้อความสั่งการเมื่อ call เดิม+ผลเดิมซ้ำถึงเพดาน ไม่งั้นคืน '' """
        sig = self._sig(action, args, result)
        self.seen[sig] = self.seen.get(sig, 0) + 1
        self.last[sig.rsplit("|", 1)[0]] = str(result or "")[:1500]
        n = self.seen[sig]
        if n < self.limit:
            return ""
        return (f"🔁 STOP REPEATING `{action}` — you have made this exact call {n} times and it "
                f"returned the same answer every time. It will keep returning that answer; the "
                f"state you are waiting for is not going to change by asking again.\n"
                f"👉 Take the next REAL step of the task with what you already know. If you "
                f"believe you are blocked, say so via your completion action and name what is "
                f"missing — do not spend the rest of the round on this call.")

    # Calls that change the workspace. After one succeeds, every read and run made before it may
    # answer differently, so they are forgotten (2 Jan 2027, DECO-86: Hephaestus rewrote
    # tests/_probe.mjs and ran `node tests/_probe.mjs` again — "NOT RUN, already ran 3 times" —
    # and, twice, wrote a new probe file under another name to get past it). A write repeated
    # with the same content is still a repeat: writes keep their own count.
    WRITES = frozenset({"write_file", "append_file", "edit_file", "replace_function", "move_functions",
                        "delete_file", "git_commit", "git_pull", "git_setup_workspace",
                        "save_test_design", "save_design_contract", "revise_design_contract",
                        "save_ui_contract"})

    def workspace_changed(self) -> None:
        """Forget every call that is not a write: the files they read or ran have changed."""
        keep = {s for s in self.seen if s.split("|", 1)[0] in self.WRITES}
        self.seen = {s: n for s, n in self.seen.items() if s in keep}
        self.last = {k: v for k, v in self.last.items() if k.split("|", 1)[0] in self.WRITES}

    def skip_message(self, action: str, args: dict) -> str:
        """What a SKIPPED call hands back — never empty. ONODE-12: the skip returned record()'s
        below-the-limit "" and Athena saw four blank results, which read as a broken tool."""
        prefix = self._sig(action, args, "").rsplit("|", 1)[0]
        n = sum(c for s, c in self.seen.items() if s.startswith(prefix + "|"))
        last = self.last.get(prefix, "")
        return (f"🔁 NOT RUN — `{action}` with exactly these arguments has already run {n} times; "
                f"running it again cannot give a different answer.\n"
                + (f"Its last answer was:\n{last}\n" if last else "")
                + "👉 Change what you send (fix what that answer names) or take the next real step. "
                  "If you are blocked, say so via your completion action and name what is missing.")

    def would_repeat(self, action: str, args: dict, result_hint: str = "") -> bool:
        """เคยเจอ (action,args) นี้แล้วถึงเพดานหรือยัง — ใช้ตัดสินว่าจะข้ามการรันซ้ำไหม"""
        prefix = self._sig(action, args, result_hint).rsplit("|", 1)[0] + "|"
        return sum(c for s, c in self.seen.items() if s.startswith(prefix)) >= self.limit
