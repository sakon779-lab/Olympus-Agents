"""Cross-card amendments — the card that changes behaviour amends every delivered test it
breaks, in ITS OWN round, in ONE PR (6 Nov 2026).

Why. ONODE-23 added a UNIQUE txn_id. Its code merged and deployed; the delivered suites of
ONODE-12 and ONODE-16 went red on QA main (fixed 'txn_1' seeds collide, one seed inserted the
same txn_id twice). The only way to amend a delivered row was that card's OWN contract declaring
`modifies.cases`, so each broken card needed its own revision round — and each of those rounds
was refused by the tests-must-pass gate because the OTHER card's suite was still red. Two old
cards blocked each other, and the honest exit was a person publishing a green spec by hand.
The user's verdict: an agent working on a red branch is wrong in the first place.

Now the changing card's contract may declare

    "modifies": {"cases": ["TC-003"],                       # its own delivered rows (as before)
                 "cards": {"ONODE-12": ["TC-003", "TC-017"],   # other cards' delivered rows
                           "ONODE-16": ["TC-016"]}}

and the card's OWN agents do the work: Athena rewrites exactly those rows in the other cards'
CSVs (every other row byte-identical — `allowed_cases` is what her save gate and gate 2 check),
Artemis rewrites exactly those tests in the other cards' specs, and the whole suite is green on
her branch before anything is published. The declaration is discovered the only honest way — by
a run: a red that sits entirely in another card's untouched spec becomes ONE automatic design
revision of the changing card (`red_in_other_cards`, `revision_request`), bounded by
MAX_CROSS_CARD_REVISIONS in the choreography. Nothing here reads the network: callers hand in a
contract loader.
"""
import re

from core.ticket_key import TICKET_KEY, TICKET_KEY_RE

_CASE_ID = re.compile(r"^TC-\d{3,}$")
_SPEC_LINE = re.compile(
    rf"(?P<path>[\w./\\\-]*?(?P<key>{TICKET_KEY})\.(?:spec|test)\.[cm]?[jt]sx?):\d+(?::\d+)?"
    r"(?P<rest>[^\n]*)")
_TC_IN_LINE = re.compile(r"\b(TC-\d{3,})\b")


def _norm_key(key) -> str:
    return str(key or "").strip().upper()


def declared(contract) -> dict:
    """{"cases": [...own ids...], "cards": {KEY: [...ids...]}} — tolerant of a missing or odd
    `modifies` (an unreadable declaration is "nothing declared", the gates then refuse rewrites
    as before; `problems` is where the shape is judged loudly, at Prometheus's save)."""
    out = {"cases": [], "cards": {}}
    if not isinstance(contract, dict):
        return out
    mod = contract.get("modifies")
    if not isinstance(mod, dict):
        return out
    cases = mod.get("cases")
    if isinstance(cases, list):
        out["cases"] = [str(c).strip() for c in cases if str(c).strip()]
    cards = mod.get("cards")
    if isinstance(cards, dict):
        for key, ids in cards.items():
            if isinstance(ids, list):
                out["cards"][_norm_key(key)] = [str(c).strip() for c in ids if str(c).strip()]
    return out


def problems(contract, own_key=None) -> list:
    """Shape errors in `modifies` for Prometheus's save gate ([] = fine). A declaration that
    does not parse must not pass silently as "nothing declared": that is exactly how a card
    would believe it amended a suite it never touched."""
    errs = []
    if not isinstance(contract, dict):
        return errs
    mod = contract.get("modifies")
    if mod is None:
        return errs
    if not isinstance(mod, dict):
        return ["'modifies' must be an object: {\"cases\": [...], \"cards\": {\"<KEY>\": [...]}}"]
    for extra in sorted(set(mod) - {"cases", "cards", "unit_tests"}):
        errs.append(f"'modifies.{extra}' is not a known key (only 'cases', 'cards' and 'unit_tests')")
    # delivered tests of the PROJECT repo this card rewrites (core/contract_gap, 16 Nov 2026)
    from core.contract_gap import shape_problems as _unit_test_problems
    errs += _unit_test_problems(contract)
    cases = mod.get("cases")
    if cases is not None and (not isinstance(cases, list)
                              or any(not _CASE_ID.match(str(c).strip()) for c in cases)):
        errs.append("'modifies.cases' must be a list of CaseIDs like [\"TC-003\", \"TC-007\"]")
    cards = mod.get("cards")
    if cards is None:
        return errs
    if not isinstance(cards, dict):
        return errs + ["'modifies.cards' must be an object {\"<KEY>\": [\"TC-003\", ...]}: the "
                       "OTHER cards whose delivered test cases this card rewrites"]
    own = _norm_key(own_key)
    for key, ids in cards.items():
        k = _norm_key(key)
        if not TICKET_KEY_RE.fullmatch(k):
            errs.append(f"'modifies.cards' key {key!r} is not a Jira issue key")
            continue
        if own and k == own:
            errs.append(f"'modifies.cards' names this card itself ({k}) — its own rows go in "
                        f"'modifies.cases'")
        if not isinstance(ids, list) or not ids or any(not _CASE_ID.match(str(c).strip()) for c in ids):
            errs.append(f"'modifies.cards.{k}' must be a non-empty list of CaseIDs (the rows of "
                        f"test_designs/{k}.csv this card rewrites)")
    return errs


def cross_cards(contract) -> dict:
    """{KEY: [ids]} of the OTHER cards this contract amends ({} when none)."""
    return dict(declared(contract)["cards"])


def csv_amended_on_main(ws: str, file_key: str, changing_key: str, fetch: bool = False):
    """Has the CHANGING card's amendment of test_designs/<file_key>.csv reached origin/main?

    True when a commit whose subject names `changing_key` has touched that file there, False when
    none has, None when git cannot say (never a refusal by itself). The record decides, because a
    declared row "unchanged vs origin/main" is two different things: amended and merged in an
    earlier round (ONODE-29 r15), or never amended at all (ONODE-60, 16 Nov 2026 — the row stayed
    as delivered, the test was rewritten ahead of it, and main had a spec and a CSV saying
    opposite things under a green suite)."""
    import re
    import subprocess
    try:
        if fetch:
            from core.tools.git_ops import fetch_origin
            fetch_origin(ws, "main", timeout=45)
        r = subprocess.run(["git", "log", "origin/main", "--format=%s", "--", f"test_designs/{file_key}.csv"],
                           cwd=ws, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    pat = re.compile(rf"(?<![A-Z0-9]){re.escape(str(changing_key).upper())}(?![0-9])")
    return any(pat.search(line.upper()) for line in r.stdout.splitlines())


def allowed_cases(file_key, current_key, contract_of) -> list:
    """The CaseIDs a save of test_designs/<file_key>.csv may change or drop during
    <current_key>'s round: the file's own card's `modifies.cases` (its own revision, as before)
    plus whatever the CURRENT card's `modifies.cards[file_key]` declares. `contract_of(key)`
    returns a contract dict or None; a failing loader counts as "nothing declared" by it."""
    fk, ck = _norm_key(file_key), _norm_key(current_key)
    allowed = []

    def _load(key):
        try:
            c = contract_of(key)
        except Exception:  # noqa: BLE001 — an unreadable contract declares nothing
            return None
        return c if isinstance(c, dict) else None

    own = _load(fk) if fk else None
    allowed += declared(own)["cases"]
    # rows a QA run disputed were never green — the card's next rounds may correct them, and every
    # gate that asks this question (Athena's save, gate 2, Artemis's spec scope) hears the same answer
    allowed += disputed_for(fk)
    if ck and ck != fk:
        cur = _load(ck)
        allowed += declared(cur)["cards"].get(fk, [])
    seen, out = set(), []
    for a in allowed:
        if a not in seen:
            seen.add(a)
            out.append(a)
    return out


def is_maintenance_card(contract) -> bool:
    """A test-maintenance card: its deliverable is other cards' delivered tests (`modifies.cards`)
    and it has no HTTP surface of its own — every endpoint it declares is a SCRIPT (the CSVs it
    edits) or it declares none. ONE definition for the chain, gate 2 and Artemis's guards.

    8 Nov 2026: the first definition was "no acceptance obligation of its own"; ONODE-38's designer
    happened to put every rule at unit, ONODE-40's left its business rules at their default
    (acceptance) — and gate 2 refused it for having no CSV of its own."""
    if not isinstance(contract, dict) or not cross_cards(contract):
        return False
    eps = [e for e in contract.get("endpoints") or [] if isinstance(e, dict)]
    if all(str(e.get("method") or "").strip().upper() == "SCRIPT" for e in eps):
        return True
    # 24 Dec 2026 (ONODE-96, ONODE-97): the designer listed the HTTP endpoints the amended ROWS call
    # as the card's own, the card read as a code card, a developer was sent to the app repo and the
    # tester stopped for want of the card's own CSV. A card with no acceptance obligation of its own
    # whose every file to touch is a test design or a spec is test maintenance too.
    files = [str(f).strip().split()[0].replace("\\", "/") for f in contract.get("files_to_touch") or []
             if str(f).strip()]
    if not files or not all("test_designs/" in f or f.startswith("tests/") or "/tests/" in f for f in files):
        return False
    try:
        from core.test_obligations import obligations
        return not any(o.acceptance for o in obligations(contract))
    except Exception:  # noqa: BLE001
        return False


def _has_own_rows(contract) -> bool:
    """Does the card carry an acceptance obligation of its own (so a CSV of its own)?"""
    try:
        from core.test_obligations import obligations
        return any(o.acceptance for o in obligations(contract))
    except Exception:  # noqa: BLE001
        return True


def brief(contract, key, kind="design", service=None) -> str:
    """The first-message paragraph for Athena (`design`) or Artemis (`spec`) when the card
    amends other cards' delivered tests; "" when it does not (prompts stay byte-identical)."""
    cards = cross_cards(contract)
    if not cards:
        return ""
    key = _norm_key(key)
    lines = [f"\n\n## 🔁 THIS CARD AMENDS OTHER CARDS' DELIVERED TESTS ({key}'s contract, "
             f"`modifies.cards`)"]
    if kind == "spec":
        svc = service or "<service>"
        lines.append(
            "The rows below were already amended in those cards' CSVs (merged — read them). "
            "Rewrite EXACTLY those tests in the other cards' spec files, by CaseID, so they do what "
            "their amended rows say; every other test in those files stays byte-identical. Your "
            "own suite plus these amended tests must be green in ONE run before you publish — "
            "they ride in the same PR as your own spec. A test of another card that is NOT listed "
            "here is not yours to touch: if it is red, report it in task_complete.")
        for ck, ids in sorted(cards.items()):
            lines.append(f"- tests/{svc}/{ck}.spec.ts (rows in test_designs/{ck}.csv): "
                         + ", ".join(ids))
    else:
        lines.append(
            "Rewrite EXACTLY those rows in the other cards' CSVs (read each delivered CSV first, "
            "save it back under its own filename with only the listed CaseIDs changed — every "
            "other row byte-identical; the save gate refuses anything wider). Each row must still "
            "satisfy ITS card's contract (its error_contract, its Covers) AND this card's new rule. "
            + ("Save your own CSV as usual; all of them go in the same commit and PR." if _has_own_rows(contract)
               else f"This card has NO rows of its own — there is no test_designs/{key}.csv to read or write; "
                    f"save ONLY the files below, in one commit and PR, and open no other CSV."))
        for ck, ids in sorted(cards.items()):
            lines.append(f"- test_designs/{ck}.csv: " + ", ".join(ids))
    return "\n".join(lines)


def red_in_other_cards(gate_output, own_key, branch_files=()) -> dict:
    """{KEY: sorted ids} of the failing tests a gate's output names in OTHER cards' specs that
    this branch did not touch. The own card's failures and any file on the branch are the
    round's own business and are left out. A failing line with no CaseID is kept as "?" so a
    red file is never dropped for lack of a label."""
    own = _norm_key(own_key)
    touched = {str(p).replace("\\", "/").rsplit("/", 1)[-1].lower() for p in (branch_files or [])}
    text = str(gate_output or "")
    # The JSON report's failure list (`Failing tests (N, from the JSON report …)`, appended by
    # Artemis's run_project_checks) is the verdict when it is there. The runner's own text also
    # prints the FIRST attempt's error of a test that passed on retry — ONODE-35 (8 Nov 2026): a
    # worker crash on ONODE-29 TC-018, green on retry, was read as another card's red, spent the
    # card's one automatic cross-card revision and stranded three CSV disputes.
    i = text.find("Failing tests (")
    if i >= 0:
        text = text[i:]
    out = {}
    for m in _SPEC_LINE.finditer(text):
        key = _norm_key(m.group("key"))
        fname = m.group("path").replace("\\", "/").rsplit("/", 1)[-1].lower()
        if not key or key == own or fname in touched:
            continue
        ids = set(_TC_IN_LINE.findall(m.group("rest") or ""))
        out.setdefault(key, set()).update(ids or {"?"})
    for key in out:
        if len(out[key]) > 1:
            out[key].discard("?")
    return {k: sorted(v) for k, v in sorted(out.items())}


def failures_from_report(path: str) -> list:
    """`<file>:<line>:<col> › <suite> › <spec title>` for every test a Playwright JSON report marks
    unexpected — the FULL list. A gate's text report is truncated: ONODE-29 r4 (7 Nov 2026) named
    ONODE-8's 8 tests while the report held 146 failures across 9 cards (a rate limiter the QA
    compose never lifted), and the chain revised one card for an environment's red."""
    import json
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return []
    out = []

    def walk(suites, trail):
        for s in suites or []:
            if not isinstance(s, dict):
                continue
            here = trail + ([s.get("title")] if s.get("title") else [])
            for sp in s.get("specs") or []:
                tests = sp.get("tests") or []
                bad = any(t.get("status") == "unexpected" or
                          (not t.get("status") and any(r.get("status") not in ("passed", "skipped")
                                                        for r in t.get("results") or []))
                          for t in tests)
                if bad:
                    out.append(f"{sp.get('file')}:{sp.get('line')}:{sp.get('column')} › "
                               + " › ".join(str(t) for t in here + [sp.get("title") or ""]))
            walk(s.get("suites"), here)

    walk(d.get("suites"), [])
    return out


_FAILING_COUNT = re.compile(r"Failing tests \((\d+)")


def failing_count(gate_output) -> int:
    """The count the failure section of a gate report carries (0 when there is none)."""
    m = _FAILING_COUNT.search(str(gate_output or ""))
    return int(m.group(1)) if m else 0


def environment_red(every: dict, failing: int = 0) -> str:
    """A red across MANY cards at once is the environment — the deployment, its configuration, a
    shared dependency — not a behaviour change one card's contract can amend. Past
    OLYMPUS_RED_CARDS_MAX cards (2) or OLYMPUS_RED_TESTS_MAX tests (20) the red is named as such
    and the chain asks a person, instead of revising one card to rewrite everyone's tests."""
    import os
    max_cards = int(os.getenv("OLYMPUS_RED_CARDS_MAX", "2"))
    max_tests = int(os.getenv("OLYMPUS_RED_TESTS_MAX", "20"))
    n_tests = max(failing, sum(len(v) for v in (every or {}).values()))
    if len(every or {}) > max_cards or n_tests > max_tests:
        return (f"ENVIRONMENT RED: {n_tests} failing test(s) across {len(every)} card(s) "
                f"({', '.join(sorted(every))}) — the deployment or its configuration, not a "
                f"behaviour change one card's contract can amend")
    return ""


# ─────────────────────────────── one field changed everywhere = one behaviour (ONODE-88) ─────
# ONODE-88 (20 Dec 2026) masked the plate GET /passes/{id} answers. Ten delivered tests of six
# cards (8, 10, 12, 32, 58, 69) read a pass back and expected the plate in clear; every failure was
# the same one-line object diff, `- "plate": "ABC123"` / `+ "plate": "****23"`. Six cards is past
# OLYMPUS_RED_CARDS_MAX, so the red read as the ENVIRONMENT — and on the no-QA-work path nothing
# read it at all: the card was left with main red. A red whose every failing test differs in the
# SAME response field(s), each named by the card's own contract, is that card's behaviour change.
# A limiter or an outage differs in a STATUS (Expected 201 / Received 429) or a timeout — no field
# diff — and stays the environment.
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_DIFF_KEY = re.compile(r'^\s*[-+]\s+"([^"\n]+)"\s*:', re.MULTILINE)
SAME_CHANGE_MAX_FIELDS = 3


def failure_fields(path: str) -> list:
    """[(test title, frozenset of response fields its object diff changes)] for every failing test
    of a Playwright JSON report. A failure that is not an object diff gives an empty set."""
    import json
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return []
    out = []

    def walk(suites):
        for s in suites or []:
            if not isinstance(s, dict):
                continue
            for sp in s.get("specs") or []:
                for t in sp.get("tests") or []:
                    results = t.get("results") or []
                    bad = t.get("status") == "unexpected" or (
                        not t.get("status") and any(r.get("status") not in ("passed", "skipped")
                                                    for r in results))
                    if not bad:
                        continue
                    msg = next((str((r.get("error") or {}).get("message") or "") for r in results
                                if r.get("status") not in ("passed", "skipped")), "")
                    out.append((str(sp.get("title") or ""),
                                frozenset(_DIFF_KEY.findall(_ANSI.sub("", msg)))))
            walk(s.get("suites"))

    walk(d.get("suites"))
    return out


def same_change(paths, contract, added=None) -> list:
    """The response fields when EVERY failing test of these reports differs in exactly the same
    field(s) (at most SAME_CHANGE_MAX_FIELDS), each named in the card's contract AND — when the
    card's merged source is readable (`added`, card_added_source) — in a line that source ADDED.
    The contract alone is weak evidence: `plate` is in almost every ONODE contract. Else []."""
    rows = [r for p in (paths or []) for r in failure_fields(p)]
    if not rows:
        return []
    sets = {fields for _, fields in rows}
    if len(sets) != 1:
        return []
    fields = next(iter(sets))
    if not fields or len(fields) > SAME_CHANGE_MAX_FIELDS:
        return []
    import json
    text = json.dumps(contract or {}, ensure_ascii=False)
    for f in fields:
        word = re.compile(rf"(?<![\w-]){re.escape(f)}(?![\w-])")
        # the source must GIVE the field a value (`plate: maskTxnId(row.plate)`), not merely
        # mention it: ONODE-86 added `plate` to SQL and checks, ONODE-72 too, and neither
        # changes what GET /passes/{id} answers. A type annotation (`plate: string;`) is not a value.
        # an object key (`plate: …`, `"plate": …`) or a property write (`.plate = …`,
        # `["plate"] = …`) — never a local variable of the same name (`const plate = …`)
        e = re.escape(f)
        sets = re.compile(rf"(?:(?<![\w.-])['\"]?{e}['\"]?\s*:(?!:)|\.{e}\s*=(?!=)|\[['\"]{e}['\"]\]\s*=(?!=))\s*"
                          rf"(?!(?:string|number|boolean|null|undefined|any|unknown|Date)\b\s*[;,|)]?\s*$)\S",
                          re.MULTILINE)
        if not word.search(text) or (added is not None and not sets.search(added)):
            return []
    return sorted(fields)


_NOT_SOURCE = re.compile(r"(^|/)(tests?|__tests__|e2e|\.olympus|docs?|migrations|db/changelog)/|"
                         r"\.(test|spec)\.[cm]?[jt]sx?$|(^|/)test_[^/]*\.py$|\.(md|json|csv|ya?ml|sql)$",
                         re.IGNORECASE)


def card_added_source(key, base: str = "main"):
    """The source lines the card's commits on origin/<base> ADDED (tests, contracts, docs and data
    files left out), from the project's dev clone — None when it cannot be read (no clone, origin
    silent), "" when the card has no commit there."""
    import subprocess
    try:
        from core.contract_store import writer_workspace
        from core.tools.git_ops import fetch_origin
        ws = writer_workspace(key)
        import os
        if not os.path.isdir(os.path.join(ws, ".git")) or not fetch_origin(ws, base):
            return None
        k = re.escape(_norm_key(key))
        shas = subprocess.run(["git", "-C", ws, "log", f"origin/{base}", "--no-merges", "-E", "-i",
                               f"--grep={k}([^0-9]|$)", "--format=%H"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60).stdout.split()
        out, keep = [], False
        for sha in shas[:50]:
            diff = subprocess.run(["git", "-C", ws, "show", "--format=", "--unified=0", sha],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=60).stdout
            for line in diff.splitlines():
                if line.startswith("+++ "):
                    path = line[4:].strip()
                    path = path[2:] if path.startswith("b/") else path
                    keep = path != "/dev/null" and not _NOT_SOURCE.search(path)
                elif keep and line.startswith("+"):
                    out.append(line[1:])
        return "\n".join(out)
    except Exception:  # noqa: BLE001 — unreadable = no evidence either way
        return None


def format_same_change(fields, n: int) -> str:
    return (f"SAME CHANGE: every one of the {n} failing test(s) differs only in the response "
            f"field(s) {', '.join(fields)}, which this card's contract names — one behaviour this "
            f"card changed, not the environment")


def has_same_change(text) -> bool:
    return "SAME CHANGE:" in str(text or "")


def failures_section(workspace: str, since: float, contract=None, added=None) -> str:
    """Every failing test from the Playwright JSON reports a run under `workspace` wrote — the gate's
    text is truncated, and the red-elsewhere / environment-red judgement needs the whole list
    (7 Nov 2026) — plus the SAME CHANGE line when one field explains every failure."""
    import glob
    import os
    paths = []
    for path in sorted(glob.glob(os.path.join(workspace, "results", "playwright", "*.json"))):
        try:
            if os.path.getmtime(path) >= since:
                paths.append(path)
        except OSError:
            continue
    lines = [ln for p in paths for ln in failures_from_report(p)]
    if not lines:
        return ""
    out = (f"\nFailing tests ({len(lines)}, from the JSON report; the gate's text above is truncated):\n"
           + "\n".join(f"  {ln}" for ln in lines))
    fields = same_change(paths, contract, added) if contract else []
    if fields:
        out += "\n" + format_same_change(fields, len(lines))
    return out


def stack_unresponsive(out) -> bool:
    """The run's red is the stack NOT ANSWERING: the health check itself timed out, and timeouts are
    what the run reports. ONODE-46 (9 Nov 2026): for 13 minutes right after a deploy of three stacks
    no request reached the app (its log is empty for the window), 103 tests across 7 cards timed
    out — /health among them — and the same suite passed 228/228 in 12 s afterwards. An outage is
    waited out and re-run once, never read as anyone's red."""
    text = str(out or "")
    # the liveness spec failing at all means the stack is not up — whatever else is red with it
    return bool(re.search(r"health\.spec\.\w+:\d+", text))


def format_red(reds: dict) -> str:
    """One machine-readable line the chain parses back: `RED ELSEWHERE: ONODE-16: TC-016; …`"""
    if not reds:
        return ""
    return "RED ELSEWHERE: " + "; ".join(f"{k}: {', '.join(v)}" for k, v in sorted(reds.items()))


def format_disputes(disputes: list) -> str:
    """One line per disputed row, read back by the chain:
    `CSV DISPUTE: ONODE-8: TC-014 — the row expects '****n6'; the run shows '****_6' (…rule…)`."""
    out = []
    for d in disputes or []:
        line = (f"CSV DISPUTE: {d.get('card')}: {d.get('case_id')} — the row expects "
                f"{d.get('row_expects')!r}; the run shows {d.get('run_shows')!r}")
        if d.get("rule"):
            line += f" ({d['rule']})"
        out.append(line)
    return "\n".join(out)


def format_app_defects(defects: list) -> str:
    """One line per row the deployed app gets wrong, read back by the chain (ONODE-53, 9 Nov 2026):
    `APP DEFECT: ONODE-53: TC-012 — the row expects '…'; the app does '…'`."""
    return "\n".join(f"APP DEFECT: {d.get('card')}: {d.get('case_id')} — the row expects "
                     f"{d.get('row_expects')!r}; the app does {d.get('app_does')!r}" for d in defects or [])


def parse_app_defects(text) -> list:
    return [m.group(0).strip() for m in re.finditer(r"APP DEFECT:[^\n]+", str(text or ""))]


# A DEFECT THE DEVELOPER CONTESTS. Artemis's `report_app_defect` says "the row is right, the app
# is wrong"; until 16 Nov 2026 the developer had no way to answer "the app is right: the contract
# says so". ONODE-60: handed "TC-004 expects the txn_id stored as received" against a contract
# whose B2 says it is trimmed, Hephaestus changed nothing, wrote the reason in his summary (a
# sentence the chain cannot read), and the Definition of Done refused his task_complete three
# times. `contest_defect` records the contest against a NAMED contract obligation; the round ends
# with these lines and the chain sends each row to the test designer as a dispute.
def defect_cases(text) -> list:
    """[(CARD, CaseID)] named by the `APP DEFECT:` lines of a task, in order, no duplicates."""
    out = []
    for m in re.finditer(r"APP DEFECT:\s*([A-Za-z][A-Za-z0-9]*-\d+)\s*:\s*(TC-\d+)", str(text or "")):
        pair = (_norm_key(m.group(1)), m.group(2).upper())
        if pair not in out:
            out.append(pair)
    return out


def format_contests(rows) -> str:
    # the REASON is the argument the test designer must answer — never cut it short (24 Dec 2026,
    # ONODE-94: cut at 240 chars right before "TC-022 performs TWO gateway calls…", the designer read
    # only the rule, found her row "already says it", and the chain stopped for a person)
    return "\n".join(f"DEFECT CONTESTED: {r.get('card')}: {r.get('case_id')} — {r.get('rule_id')}: "
                     f"«{str(r.get('rule') or '').strip()[:240]}» — "
                     f"{' '.join(str(r.get('reason') or '').split())[:1200]}"
                     for r in rows or [])


def parse_contests(text) -> list:
    return [m.group(0).strip() for m in re.finditer(r"DEFECT CONTESTED:[^\n]+", str(text or ""))]


def contests_as_disputes(lines, contract_card="") -> list:
    """Each `DEFECT CONTESTED: <CARD>: <TC> — <rule>…` as the `CSV DISPUTE:` line Athena's round
    reads — the same door a row disputed by Artemis's run goes through."""
    out = []
    for line in lines or []:
        m = re.match(r"DEFECT CONTESTED:\s*([A-Za-z][A-Za-z0-9]*-\d+)\s*:\s*(TC-\d+)\s*[—-]\s*(.*)", line)
        if m:
            whose = f" of {contract_card}'s contract" if contract_card else " of the contract"
            out.append(f"CSV DISPUTE: {_norm_key(m.group(1))}: {m.group(2).upper()} — the developer contests the "
                       f"app defect reported on this row: rule{whose} {m.group(3).strip()}")
    return out


def parse_design_mismatch(text) -> list:
    """`DESIGN MISMATCH: …` lines from Artemis's summary (core/visual_review.design_mismatch_line)."""
    return [m.group(0).strip() for m in re.finditer(r"DESIGN MISMATCH:[^\n]+", str(text or ""))]


def parse_disputes(text) -> list:
    """The inverse of `format_disputes` — the lines themselves, [] when there are none."""
    return [m.group(0).strip() for m in re.finditer(r"CSV DISPUTE:[^\n]+", str(text or ""))]


def disputed_cases(text) -> dict:
    """{card: [CaseID, …]} named by the `CSV DISPUTE:` lines in a text (an Athena task)."""
    out = {}
    for line in parse_disputes(text):
        m = re.match(r"CSV DISPUTE:\s*([A-Za-z][A-Za-z0-9]*-\d+)\s*:\s*(TC-\d+)", line)
        if m:
            out.setdefault(_norm_key(m.group(1)), [])
            if m.group(2).upper() not in out[_norm_key(m.group(1))]:
                out[_norm_key(m.group(1))].append(m.group(2).upper())
    return out


def _disputed_file() -> str:
    import os
    return os.path.join(os.getenv("CHAIN_STATE_DIR") or os.path.join("logs", "chain"), "disputed_cases.json")


def _read_disputed() -> dict:
    import json, os
    path = _disputed_file()
    try:
        return json.load(open(path, encoding="utf-8")) if os.path.isfile(path) else {}
    except (OSError, ValueError):
        return {}


def record_disputed(by_card: dict) -> None:
    """Remember which rows a QA run disputed, per card, until that card's tests pass (ONODE-53,
    9 Nov 2026: Athena's save admitted the corrected rows, gate 2 refused them as delivered — a
    second list of the same truth; the store is read by `allowed_cases`, the one place both ask)."""
    import json, os
    if not by_card:
        return
    data = _read_disputed()
    for card, cases in by_card.items():
        k = _norm_key(card)
        data[k] = sorted(set(data.get(k) or []) | {str(c).strip().upper() for c in cases if str(c).strip()})
    try:
        os.makedirs(os.path.dirname(_disputed_file()), exist_ok=True)
        with open(_disputed_file(), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


def disputed_for(card) -> list:
    return list(_read_disputed().get(_norm_key(card)) or []) if card else []


def clear_disputed(card) -> None:
    import json
    data = _read_disputed()
    if data.pop(_norm_key(card), None) is not None:
        try:
            with open(_disputed_file(), "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
        except OSError:
            pass


def parse_red(text) -> dict:
    """The inverse of `format_red` — {} when the text carries no such line."""
    m = re.search(r"RED ELSEWHERE:\s*([^\n]+)", str(text or ""))
    if not m:
        return {}
    out = {}
    for part in m.group(1).split(";"):
        if ":" not in part:
            continue
        key, ids = part.split(":", 1)
        key = _norm_key(key)
        if TICKET_KEY_RE.fullmatch(key):
            out[key] = sorted(i.strip() for i in ids.split(",") if i.strip())
    return out


def revision_request(key, reds: dict) -> str:
    """The gap handed to Prometheus: declare `modifies.cards` for the suites this card's
    behaviour change turned red, so the card's own Athena and Artemis amend them."""
    key = _norm_key(key)
    named = "; ".join(f"{k}: {', '.join(v)}" for k, v in sorted(reds.items()))
    return (f"After {key}'s code was merged and deployed, the QA regression went RED in other "
            f"cards' delivered suites that {key}'s branch never touched — {named}. Those tests "
            f"encode behaviour {key} changed, so amending them is {key}'s own work, not theirs: "
            f"revise this contract to declare `\"modifies\": {{\"cards\": {{\"<KEY>\": [\"TC-…\"]}}}}` "
            f"naming exactly those CaseIDs — ADD them with `set`: cards already declared stay declared "
            f"(the patch merges card by card), so never re-list or drop them (a '?' means the failing test's id was not in the run's "
            f"output — read that card's spec and CSV to name it), and say in the contract what each "
            f"amended row must now expect under the new rule. No endpoint, error or schema change: "
            f"the code is already merged. Athena then rewrites those rows in the other cards' CSVs "
            f"and Artemis those tests in their specs, in this card's own round and PR.")


# ─────────────────────────────── rows a new required request header breaks (ONODE-42) ─────
# ONODE-42 (9 Nov 2026) made GET /passes/reconciliation answer 401 without X-Reconciliation-Token.
# Eight delivered rows of ONODE-16/29/32 call it with no header — every one would turn red, three
# cards at once, which the tests-must-pass hook reads as ENVIRONMENT RED and stops for a person.
# The run is too late to discover it; the contract is where the requirement is born, and the
# delivered CSVs on QA's main say exactly which rows call the endpoint without it.
_HEADER_ABSENT = re.compile(
    r"\b(X-[A-Za-z0-9][A-Za-z0-9-]*|Authorization)\b(?:\s+(?:request\s+)?header)?"
    r"(?:\s+(?:is|was))?\s+(?:absent|missing|not\s+sent|not\s+present|omitted)", re.IGNORECASE)


def _endpoint_re(method: str, path: str):
    parts = []
    for seg in str(path or "").strip().split("/"):
        if seg.startswith(":") or (seg.startswith("{") and seg.endswith("}")):
            parts.append(r"[^\s/?]+")
        else:
            parts.append(re.escape(seg))
    return re.compile(r"\b" + re.escape(str(method or "").upper()) + r"\s+" + "/".join(parts) + r"(?![\w/])")


def _endpoints(contract) -> list:
    return [(str(e.get("method") or "").upper(), str(e.get("path") or ""))
            for e in (contract or {}).get("endpoints") or []
            if isinstance(e, dict) and e.get("path") and str(e.get("method") or "").upper() not in ("", "SCRIPT")]


def required_headers(contract, delivered=None) -> dict:
    """{(method, path): {header, …}} — request headers this contract NEWLY requires on an endpoint:
    an `error_contract` condition says the header is absent/missing → an error, and no delivered
    contract of that endpoint required it already (then its rows already send it, or are the
    negative tests of it)."""
    eps = _endpoints(contract)
    if not eps:
        return {}
    out = {}
    for e in (contract or {}).get("error_contract") or []:
        if not isinstance(e, dict):
            continue
        cond = str(e.get("condition") or "")
        names = {m.group(1) for m in _HEADER_ABSENT.finditer(cond)}
        if not names:
            continue
        hit = [ep for ep in eps if ep[1] and ep[1] in cond] or (eps if len(eps) == 1 else [])
        for ep in hit:
            out.setdefault(ep, set()).update(names)
    for key, c in (delivered or {}).items():
        if not isinstance(c, dict) or str(key).upper() == str((contract or {}).get("ticket") or "").upper():
            continue
        for ep, names in list(out.items()):
            if ep in _endpoints(c):
                already = {n.lower() for n in required_headers({"endpoints": [{"method": ep[0], "path": ep[1]}],
                                                                "error_contract": c.get("error_contract")}).get(ep, set())}
                out[ep] = {n for n in names if n.lower() not in already}
    return {ep: names for ep, names in out.items() if names}


def rows_missing_header(contract, delivered, csv_rows: dict) -> dict:
    """{card: [CaseID]} — delivered rows that call an endpoint this contract newly guards with a
    header, do not send it, and are not declared (own card: modifies.cases; other cards:
    modifies.cards). `csv_rows` = {KEY: [row dicts]} from QA's origin/main."""
    req = required_headers(contract, delivered)
    if not req:
        return {}
    own = str((contract or {}).get("ticket") or "").upper()
    decl = declared(contract)
    out = {}
    for card, rows in (csv_rows or {}).items():
        card = _norm_key(card)
        done = set(decl["cases"] if card == own else decl["cards"].get(card, []))
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            case = str(row.get("CaseID") or "").strip()
            text = " ".join(str(row.get(k) or "") for k in ("Steps", "PreRequisites"))
            if not case or case in done:
                continue
            for (method, path), names in req.items():
                if _endpoint_re(method, path).search(text) and not any(n.lower() in text.lower() for n in names):
                    out.setdefault(card, []).append(case)
                    break
    return out


# ─────────────────────────────── rows a changed response field breaks (ONODE-88) ─────
# ONODE-88 (20 Dec 2026) masked the plate GET /passes/{id} answers. Ten delivered rows of six cards
# expected the plate in clear in that 200 body; nobody named them until the QA regression after the
# merge went red, and main stayed red for a round. The contract already said it — "plate: string
# (MASKED with maskTxnId — this card's only change)" against the delivered "plate: string" — and the
# delivered CSVs say which rows read that field in that answer. Re-worded descriptions are the norm
# (39 ONODE contracts re-state their bodies in new words 15 times), so a field counts as CHANGED only
# when its new description carries a transformation word the delivered one did not, and never when
# it says "unchanged".
_CHANGE_MARKER = re.compile(
    r"\b(mask\w*|redact\w*|hash\w*|truncat\w*|round(?:ed|s)?|encrypt\w*|obfuscat\w*|"
    r"no longer|instead|changed|replac\w*|this card)\b", re.IGNORECASE)


def body_fields(body) -> dict:
    """{field: description} of a prose body schema — `object of {id: number, plate: string (…), …}`.
    Nested braces/brackets stay inside their field; an unreadable body gives {}."""
    s = str(body or "")
    i = s.find("{")
    if i < 0:
        return {}
    depth, j = 0, len(s)
    for k in range(i, len(s)):
        if s[k] in "{[(":
            depth += 1
        elif s[k] in "}])":
            depth -= 1
            if depth == 0:
                j = k
                break
    parts, depth, cur = [], 0, ""
    for ch in s[i + 1:j]:
        if ch in "{[(":
            depth += 1
        elif ch in "}])":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    out = {}
    for p in parts:
        m = re.match(r"\s*['\"]?([A-Za-z_]\w*)['\"]?\s*:\s*(.*)$", p, re.S)
        if m:
            out[m.group(1)] = " ".join(m.group(2).split())
    return out


def _success_of(contract) -> dict:
    """{(METHOD, path): (status, {field: description})} for every HTTP endpoint with a body schema."""
    out = {}
    for e in (contract or {}).get("endpoints") or []:
        if not isinstance(e, dict) or not e.get("path"):
            continue
        method = str(e.get("method") or "").upper()
        if method in ("", "SCRIPT"):
            continue
        succ = e.get("success")
        if isinstance(succ, dict):
            status, body = succ.get("status") or 200, succ.get("body")
        else:
            status, body = 200, succ
        fields = body_fields(body)
        if fields:
            out[(method, str(e["path"]))] = (str(status), fields)
    return out


def _markers(text) -> set:
    return {m.group(1).lower()[:4] for m in _CHANGE_MARKER.finditer(str(text or ""))}


def changed_fields(contract, delivered) -> dict:
    """{(METHOD, path): {field: (delivered description, new description)}} — response fields of an
    endpoint that already SHIPS which this contract transforms. Compared with the NEWEST delivered
    contract of that endpoint (`delivered` is newest-first, as contract_store gives it)."""
    own = str((contract or {}).get("ticket") or "").upper()
    mine = _success_of(contract)
    out = {}
    for ep, (_status, fields) in mine.items():
        # every delivered description of the endpoint's body, newest first: a transformation one
        # of them already states is not this card's (ONODE-42 re-stated the reconciliation list
        # with "masked", which ONODE-29 had shipped; the newest before it just did not say so)
        olds = [_success_of(c).get(ep)[1] for key, c in (delivered or {}).items()
                if str(key).upper() != own and isinstance(c, dict) and _success_of(c).get(ep)]
        if not olds:
            continue
        for name, desc in fields.items():
            befores = [o[name] for o in olds if name in o]
            if not befores or "unchanged" in desc.lower() or desc.lower() == befores[0].lower():
                continue
            if _markers(desc) - set().union(*(_markers(b) for b in befores)):
                out.setdefault(ep, {})[name] = (befores[0], desc)
    return out


def _literal_paths(*contracts) -> set:
    return {str(e.get("path")) for c in contracts if isinstance(c, dict)
            for e in c.get("endpoints") or [] if isinstance(e, dict) and e.get("path")
            and "{" not in str(e.get("path")) and ":" not in str(e.get("path"))}


def rows_reading_changed_field(contract, delivered, csv_rows: dict) -> dict:
    """{card: [CaseID]} — delivered rows that call an endpoint whose response field this contract
    transforms, and expect that field in the endpoint's success answer, not yet declared (own card:
    modifies.cases; other cards: modifies.cards). A row that only reaches a sibling literal path
    (`/passes/reconciliation` for `/passes/{id}`), or names the field in another answer (a 201, a
    400 detail), is not one of them."""
    ch = changed_fields(contract, delivered)
    if not ch:
        return {}
    status_of = {ep: st for ep, (st, _f) in _success_of(contract).items()}
    literals = _literal_paths(contract, *(delivered or {}).values())
    own = str((contract or {}).get("ticket") or "").upper()
    decl = declared(contract)
    out = {}
    for card, rows in (csv_rows or {}).items():
        card = _norm_key(card)
        done = set(decl["cases"] if card == own else decl["cards"].get(card, []))
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            case = str(row.get("CaseID") or "").strip()
            if not case or case in done:
                continue
            calls = " ".join(str(row.get(k) or "") for k in ("Steps", "PreRequisites"))
            answers = str(row.get("ExpectedResult") or "").split("|")
            for (method, path), fields in ch.items():
                hits = [m.group(0).split(None, 1)[-1] for m in _endpoint_re(method, path).finditer(calls)]
                if not any(h not in literals for h in hits):
                    continue
                ok = [a for a in answers if re.match(rf"\s*HTTP\s+{re.escape(status_of.get((method, path), '200'))}\b", a)]
                if any(re.search(rf"(?<![\w-])['\"]?{re.escape(f)}['\"]?\s*[:=]", a) for a in ok for f in fields):
                    out.setdefault(card, []).append(case)
                    break
    return out


def no_own_suite(contract):
    """Why a card has no suite file of its OWN (`tests/<svc>/<KEY>.spec.ts`), or None when it may.

    26 Dec 2026 (ONODE-96): a test-maintenance card, whose whole work was ONODE-16's TC-015, got a
    placeholder `ONODE-96.spec.ts` "so the card has a spec of its own". Artemis has no verb to delete
    a file, spent ~25 turns trying to undo it, and shipped it as a second "TC-015" — a test with no row
    in any CSV, reported by the KB coverage check every round since. A suite file of the card's own
    is the twin of a CSV of its own: a card that expects no CSV gets no spec."""
    if not isinstance(contract, dict):
        return None
    if is_maintenance_card(contract):
        return "it is a test-maintenance card"
    try:
        from core.perf_budget import is_measurement_card
        if is_measurement_card(contract):
            return "it is a measure-only card (its work is the k6 script)"
    except Exception:  # noqa: BLE001
        pass
    if cross_cards(contract) and not _has_own_rows(contract):
        return "every obligation of its own is unit or inherited"
    return None
