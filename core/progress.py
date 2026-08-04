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
    text = str(output)

    ids = _FAILED_TEST.findall(text) or _ROBOT_FAIL.findall(text)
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
