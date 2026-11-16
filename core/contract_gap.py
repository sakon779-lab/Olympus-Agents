# -*- coding: utf-8 -*-
"""A developer who finds the contract and the delivered tests saying opposite things can say so.

ONODE-69 (16 Nov 2026): the card removes `ensureSchema()` and the `migrations/` folder. Six
delivered test files on origin/main read exactly those (`readFileSync('migrations/0002…')`, "server.ts
contains DROP CONSTRAINT …"); the same contract said every delivered test passes unedited. Hephaestus
ran the tests with the change in place, saw 136 delivered tests red, kept the old code — correctly, by
the shared rule "delivered tests are the spec; changing a delivered expectation needs the contract to
declare it" — and wrote the conflict into his summary. The Definition of Done refused him three times
for the obligations he could not prove and the round FAILED; the summary went nowhere.

Two things were missing, and both live here:

  * a CONTRACT had no way to declare that a delivered test of the project repo changes — only QA
    rows could be declared (`modifies.cases`, `modifies.cards`). Now `modifies.unit_tests`:
        {"tests/onode-31-audit.test.ts": "reads db/changelog/cards/ONODE-31.sql instead of server.ts"}
  * the DEVELOPER had no verb for "the contract contradicts what ships". Now `report_contract_gap`:
    the obligations he cannot meet + the delivered tests that pin the opposite. The evidence is
    opened, not believed: each id is an obligation of the contract, each file is a test on
    origin/main that a run of THIS round showed red. The round ends with nothing delivered and the
    chain hands the gap to the contract's author, once per card.

Nothing here reads the network; git is asked through callables (`main_reader` is the real one).
"""
import re

MARK = "CONTRACT GAP:"
NOTHING_DELIVERED = "↩️ CONTRACT GAP — nothing delivered"
MIN_REASON = 40
MAX_RED_FILES = 400

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_PATHISH = re.compile(r"[\w@.\-/\\:]+\.[A-Za-z]{1,6}\b")
# A line of a test runner's output that reports a FAILED FILE: the failure marker OPENS the line
# and the file follows it (pytest `FAILED path::name` / `ERROR path`, vitest/jest `FAIL  path > …`,
# `❯ path (9 tests | 5 failed)`, a trace line `❯ path:41:18`). Anchored, so it can be read off ANY
# test command's output — a passing line that merely contains the word (`✓ … returns ERROR when`)
# is not a failure, and a run piped through `tail` or `grep` (exit code 0) still shows its red.
_FAIL_LINE = re.compile(r"^\s*(?:FAIL|FAILED|ERROR|×|✗|✖|❯)\s+(\S.*)$")


def _norm(path) -> str:
    return str(path or "").strip().replace("\\", "/").lstrip("./")


# ── the contract's side: modifies.unit_tests ────────────────────────────────

def unit_tests_declared(contract) -> dict:
    """{path: what its expectation becomes} — the delivered tests of the PROJECT repo this card
    rewrites ({} when none, or when the declaration does not parse)."""
    mod = contract.get("modifies") if isinstance(contract, dict) else None
    ut = mod.get("unit_tests") if isinstance(mod, dict) else None
    if not isinstance(ut, dict):
        return {}
    return {_norm(p): str(why or "").strip() for p, why in ut.items() if _norm(p)}


def shape_problems(contract) -> list:
    """Shape errors of `modifies.unit_tests` ([] = fine, or not declared)."""
    mod = contract.get("modifies") if isinstance(contract, dict) else None
    if not isinstance(mod, dict) or mod.get("unit_tests") is None:
        return []
    ut = mod["unit_tests"]
    if not isinstance(ut, dict):
        return ["'modifies.unit_tests' must be an object {\"<test file path in the project repo>\": "
                "\"<what that test must assert after this card>\"} — the DELIVERED tests this card rewrites"]
    errs = []
    for path, why in ut.items():
        p = str(path or "").strip()
        if not p or re.match(r"^([A-Za-z]:|/|\\)", p) or ".." in p.replace("\\", "/").split("/"):
            errs.append(f"'modifies.unit_tests' key {path!r} must be a path relative to the project repo's root")
        if len(str(why or "").strip()) < 15:
            errs.append(f"'modifies.unit_tests.{p}' must say what that test asserts after this card "
                        f"(a sentence the developer can follow) — got {str(why)[:40]!r}")
    return errs


def declared_problems(contract, on_main, is_test) -> list:
    """Each declared file is a test that ships: `on_main(path)` True/False/None (None = git could
    not answer, which is not a refusal) and `is_test(path)`."""
    errs = []
    for path in unit_tests_declared(contract):
        if is_test is not None and not is_test(path):
            errs.append(f"'modifies.unit_tests' names {path}, which is not a test file of this project — "
                        f"a source file needs no declaration, the developer changes it as the card says")
            continue
        there = on_main(path) if on_main is not None else None
        if there is False:
            errs.append(f"'modifies.unit_tests' names {path}, which is not on origin/main — only a DELIVERED "
                        f"test needs declaring (a test this card adds is the developer's own). Check the path.")
    return errs


def main_reader(workspace: str):
    """`on_main(path)` for a clone: True / False, or None when git cannot say (no clone, no
    origin/main) — "could not look" is never read as "is not there"."""
    import os
    import subprocess

    def on_main(path: str):
        if not workspace or not os.path.isdir(os.path.join(workspace, ".git")):
            return None
        try:
            base = subprocess.run(["git", "-C", workspace, "rev-parse", "--verify", "--quiet", "origin/main"],
                                  capture_output=True, text=True, timeout=20)
            if base.returncode != 0:
                return None
            r = subprocess.run(["git", "-C", workspace, "cat-file", "-e", f"origin/main:{_norm(path)}"],
                               capture_output=True, text=True, timeout=20)
        except Exception:  # noqa: BLE001
            return None
        return r.returncode == 0
    return on_main


def brief(contract) -> str:
    """For the developer's first message: the delivered tests this round may rewrite."""
    ut = unit_tests_declared(contract)
    if not ut:
        return ""
    lines = "\n".join(f"  - {p} — {why}" for p, why in sorted(ut.items()))
    return ("DELIVERED TESTS THIS CARD REWRITES (the contract's `modifies.unit_tests`):\n" + lines + "\n"
            "These files are on origin/main and their expectations CHANGE with this card: rewrite each to "
            "assert what the contract now says (re-point it, re-assert it, or delete a test whose subject "
            "this card removes). They are this round's work, not the spec. Every OTHER delivered test "
            "stays exactly as it is — if one of those stands in the way of an obligation, that is a "
            "contract gap: report it with `report_contract_gap`, never by editing the test.")


# ── the developer's side: what a run showed red ─────────────────────────────

def red_test_files(output, is_test, workspace: str = "") -> list:
    """Test files a run's output reports as FAILED (file-level: a file that could not even be
    imported has no test names). Read off the lines that open with a failure marker, so a file the
    same run passed is not evidence — and so the exit code is not needed: the developer's habit is
    `npx vitest run 2>&1 | tail -60`, whose exit code is tail's (ONODE-69 r4: five reports refused
    as "not red" after runs that were)."""
    ws = _norm(workspace).lower()
    out = []
    for line in _ANSI.sub("", str(output or "")).splitlines():
        hit = _FAIL_LINE.match(line)
        if not hit:
            continue
        for m in _PATHISH.findall(hit.group(1).split(" > ")[0])[:1]:
            p = _norm(m.split("::")[0])
            if ws and p.lower().startswith(ws + "/"):
                p = p[len(ws) + 1:]
            p = re.sub(r":\d+(:\d+)?$", "", p)
            if p and p not in out and is_test(p):
                out.append(p)
    return out


def remember_red(state: dict, files) -> None:
    seen = state.setdefault("files", [])
    for f in files or []:
        if f not in seen:
            seen.append(f)
    del seen[:-MAX_RED_FILES]


def _ids(obligation_ids) -> list:
    if isinstance(obligation_ids, str):
        obligation_ids = re.split(r"[,\s]+", obligation_ids)
    return [str(i).strip().upper() for i in (obligation_ids or []) if str(i).strip()]


def _paths(delivered_tests) -> list:
    if isinstance(delivered_tests, str):
        delivered_tests = re.split(r"[,\n]+", delivered_tests)
    return list(dict.fromkeys(_norm(p) for p in (delivered_tests or []) if _norm(p)))


def evidence_problems(obligation_ids, delivered_tests, reason, contract_ids, declared, on_main, is_test,
                      red_files, live: bool = False) -> list:
    """Why a reported gap is not accepted ([] = accepted). Every claim is opened:
    an id is an obligation of the contract · a file is a test on origin/main · a run of this round
    showed it red · the contract does not already let the developer change it."""
    errs = []
    ids, paths = _ids(obligation_ids), _paths(delivered_tests)
    known = {str(i).upper() for i in contract_ids or []}
    if not ids:
        errs.append("`obligation_ids` is required: the contract obligations you cannot meet (e.g. [\"B1\", \"B4\"]).")
    unknown = [i for i in ids if i not in known]
    if unknown:
        errs.append(f"the contract has no obligation {', '.join(unknown)} — its ids: {', '.join(sorted(known))[:400]}")
    if not paths:
        errs.append("`delivered_tests` is required: the test files already on origin/main that pin the opposite "
                    "of those obligations. A gap with no delivered test in the way is not this tool's: "
                    "implement the safest reading and say what was unclear in your summary.")
    red = {_norm(f) for f in red_files or []}
    for p in paths:
        if p in (declared or {}):
            errs.append(f"{p} is already declared in the contract's `modifies.unit_tests` — it is yours to "
                        f"rewrite this round; that is not a gap")
            continue
        if is_test is not None and not is_test(p):
            errs.append(f"{p} is not a test file of this project")
            continue
        there = on_main(p) if on_main is not None else None
        if there is False:
            errs.append(f"{p} is not on origin/main — a test this round wrote is your own draft: fix it")
            continue
        if p not in red and live:
            errs.append(f"{p} is not RED right now: the whole suite was just run on your working tree as it "
                        f"stands and that file passed. A delivered test is evidence only while the change the "
                        f"contract asks for is IN PLACE — make the change, leave it there, and report again"
                        + (f" (red right now: {', '.join(sorted(red))[:300]})" if red else " (nothing is red right now)"))
        elif p not in red:
            errs.append(f"{p} has not been RED in a test run of this round. A delivered test is evidence only "
                        f"when a run shows it failing against the change the contract asks for: make the change, "
                        f"run the project's tests, then report the files that run shows red"
                        + (f" (red so far: {', '.join(sorted(red))[:300]})" if red else ""))
    if len(str(reason or "").strip()) < MIN_REASON:
        errs.append("`reason` must say what each delivered test asserts and which obligation asks for the "
                    f"opposite (at least {MIN_REASON} characters) — the contract's author acts on this sentence alone.")
    return errs


def entry(obligation_ids, delivered_tests, reason) -> dict:
    return {"ids": _ids(obligation_ids), "tests": _paths(delivered_tests),
            "reason": " ".join(str(reason or "").split())[:600]}


def format_gaps(gaps) -> str:
    """One machine line per reported gap — what the chain reads."""
    return "\n".join(f"{MARK} {', '.join(g.get('ids') or [])} | {', '.join(g.get('tests') or [])} | "
                     f"{g.get('reason', '')}" for g in gaps or [])


def parse_gaps(text) -> list:
    out = []
    for line in str(text or "").splitlines():
        s = line.strip()
        if not s.startswith(MARK):
            continue
        parts = [p.strip() for p in s[len(MARK):].split("|", 2)]
        if len(parts) == 3 and parts[0] and parts[1]:
            out.append({"ids": _ids(parts[0]), "tests": _paths(parts[1].replace(", ", "\n")),
                        "reason": parts[2]})
    return out


# ── a revision asked for by a gap ANSWERS it ───────────────────────────────
# ONODE-69 r4 (16 Nov 2026): the designer's patch declared the three test files and re-worded a
# rule; an unrelated structure check refused it. His second patch fixed the rule and left the
# declaration out — a refused patch applies nothing, and nothing said so — it passed every gate, was
# published, and the developer hit the same three files again. The gap a revision was requested for
# is kept until a developer round ends without one, and the designer's save is judged against it.

def _pending_file() -> str:
    import os
    return os.path.join(os.getenv("CHAIN_STATE_DIR") or os.path.join("logs", "chain"), "contract_gaps.json")


def _read_pending() -> dict:
    import json
    import os
    try:
        path = _pending_file()
        data = json.load(open(path, encoding="utf-8")) if os.path.isfile(path) else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_pending(data: dict) -> None:
    import json
    import os
    try:
        path = _pending_file()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


def set_pending(key: str, gaps, texts: dict = None) -> None:
    """The gaps a design revision of `key` was requested for; `texts` = {id: obligation text} as
    the contract stood when the developer reported (what "the obligation changed" is judged by)."""
    data = _read_pending()
    data[str(key).upper()] = [dict(g, texts={i: str((texts or {}).get(i, "")) for i in g.get("ids") or []})
                              for g in gaps or []]
    _write_pending(data)


def pending(key: str) -> list:
    return list(_read_pending().get(str(key or "").upper()) or [])


def clear_pending(key: str) -> None:
    data = _read_pending()
    if data.pop(str(key or "").upper(), None) is not None:
        _write_pending(data)


def unanswered(pending_gaps, revised: dict, texts_now: dict) -> list:
    """Why a revised contract does not answer the developer's gap(s) ([] = it does). A gap is
    answered when every test file it names is declared in `modifies.unit_tests`, or when every
    obligation it names was re-worded or retired (`texts_now` = {id: text} of the revised contract)."""
    declared = unit_tests_declared(revised)
    errs = []
    for g in pending_gaps or []:
        missing = [t for t in g.get("tests") or [] if t not in declared]
        if not missing:
            continue
        was = g.get("texts") or {}
        same = [i for i in g.get("ids") or []
                if i in (texts_now or {}) and " ".join(str(texts_now[i]).split()) == " ".join(str(was.get(i, "")).split())]
        if not same:
            continue                      # every named obligation changed or is gone
        errs.append(
            f"this revision was requested because the developer cannot meet {', '.join(g.get('ids') or [])} while "
            f"delivered tests on origin/main stand, and it does not answer that: {', '.join(missing)} "
            f"{'is' if len(missing) == 1 else 'are'} not declared in `modifies.unit_tests`, and "
            f"{', '.join(same)} still read{'s' if len(same) == 1 else ''} as when he reported. Put it in THIS patch — "
            f"\"set\": {{\"modifies\": {{\"unit_tests\": {{"
            + ", ".join(f"\"{t}\": \"<what it asserts after this card>\"" for t in missing)
            + "}}} — or `replace` / `retire` those obligations. (A patch that was refused applied NOTHING: "
              "a declaration you sent in a refused patch is not in the contract.)")
    return errs


def revision_request(key: str, gaps) -> list:
    """The gaps as Prometheus reads them (the `gaps` of a design.requested)."""
    lines = []
    for g in gaps or []:
        lines.append(
            f"CONTRACT GAP reported by the developer of {key}: obligation(s) {', '.join(g['ids'])} cannot be met "
            f"while these DELIVERED tests on origin/main stand — a run showed them red against the change: "
            f"{', '.join(g['tests'])}. {g['reason']}")
    lines.append(
        "Decide each one, in this revision (revise_design_contract): EITHER the delivered test's expectation is "
        "what this card changes — declare it: `set` → `\"modifies\": {\"unit_tests\": {\"<path>\": \"<what it must "
        "assert after this card>\"}}` (the developer then rewrites exactly those tests) — OR the obligation asks "
        "for something the card does not need: `replace` or `retire` it. Never leave both standing: an obligation "
        "that says 'every delivered test passes unedited' is not true of a test you declare here — reword it.")
    return lines
