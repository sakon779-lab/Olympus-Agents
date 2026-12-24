"""Single source of truth for the rules-as-code sandbox guard.

`contract.rules_code` is a pure-compute `expected(payload)` function that Prometheus
AUTHORS and executes at SAVE time (the worked-example oracle), and Themis RE-EXECUTES
at REVIEW time (the design gate). Both must apply the IDENTICAL guard.

History: the two guards were hand-copied and drifted — Prometheus banned specific
dangerous imports (`import os/sys/subprocess/...`, `requests`, `urllib`, `pathlib`) and
so ALLOWED `import math` / `from datetime import datetime` (needed by any time/pricing
rule), while Themis blanket-banned every `"import "`. Result: a pricing contract
Prometheus accepted, Themis rejected forever — the design loop dead-ended (PLRS-5).

Note Themis re-execs the SAME code Prometheus already exec'd at save time, so Themis
being stricter bought zero security, only false rejects. Keep ONE list here; import it
in both. Blanket substring bans like `"os."` are intentionally NOT used — they
false-match innocent names (`pos.`, `cos.`); once `import os` is banned, `os` can't be
referenced anyway.
"""

# Pure computation only: allow re / math / datetime; block dangerous imports, I/O,
# eval/exec, and network/filesystem libraries.
RULES_BANNED = (
    "import os", "import sys", "import subprocess", "import socket", "import shutil",
    "__import__", "open(", "exec(", "eval(", "compile(", "input(", "globals(",
    "requests", "urllib", "pathlib",
)


def _strip_comments_and_strings(source: str) -> str:
    """Blank out comments and string literals so the banned-token scan sees CODE only.

    The scan is a substring match over the whole source, so any prose that happens to contain a
    banned word tripped it: a docstring reading "proven by tests that fire two requests at once"
    was rejected as `rules_code contains forbidden construct 'requests'`, which is both false and
    unactionable — nothing in that function imports anything. The tokens that actually matter
    (`exec(`, `eval(`, `__import__`, `open(`) are CODE and survive this stripping, and reaching
    them from inside a string still requires eval/exec, which are themselves banned.
    """
    try:
        import io
        import tokenize
        out, last = [], (1, 0)
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            kind, text, start, end, _ = tok
            if start[0] != last[0]:                    # new line — reset the column cursor
                last = (start[0], 0)
            out.append(" " * max(0, start[1] - last[1]))
            if kind in (tokenize.COMMENT, tokenize.STRING):
                out.append(" " * len(text.replace("\n", "")))
                out.append("\n" * text.count("\n"))
            else:
                out.append(text)
            last = end
            if text.endswith("\n"):
                last = (end[0] + 1, 0)
        return "".join(out)
    except Exception:                                  # noqa: BLE001 — unparseable: scan it raw
        return source


def first_banned(rules_code: str):
    """Return the first forbidden construct present in rules_code, else None."""
    lowered = _strip_comments_and_strings(rules_code or "").lower()
    for banned in RULES_BANNED:
        if banned in lowered:
            return banned
    return None


# ==============================================================================
# 🎭 FAKE-ORACLE DETECTOR — a rules_code that LOOKS UP its answers instead of computing them
# ==============================================================================
# The executable gate proves rules_code and the worked_examples AGREE. It cannot tell whether
# they agree because the rule computes the answer or because the rule is a lookup table keyed on
# the example inputs (`if plate == "KK1234": return {...the example verbatim...}`). Such an
# oracle passes every gate and teaches Hephaestus and Athena NOTHING — it is worse than no
# oracle, because it carries the gate's authority.
#
# This is the third occurrence: PLRS-25 hardcoded a computed value, PLRS-56 hardcoded rows
# behind empty inputs (caught by the empty-input rule), PLRS-22 hardcoded a per-plate answer
# table. The signature both share:
#   (1) the source compares against a literal that IS one of the examples' input values, and
#   (2) every non-trivial answer that is NOT echoed from the input appears verbatim in the source.
# Requiring BOTH keeps legitimate rules clear: an enum branch (`kind == "PENALTY"`) satisfies (1)
# but computes its numbers, so it fails (2). Probed against all 21 delivered contracts: the only
# hits were PLRS-22 and PLRS-14, and both really are lookup tables.
import re as _re

_TRIVIAL_STR_LEN = 3


def _leaves(node, out):
    """Flatten a JSON-ish structure to its scalar leaves."""
    if isinstance(node, dict):
        for v in node.values():
            _leaves(v, out)
    elif isinstance(node, list):
        for v in node:
            _leaves(v, out)
    else:
        out.append(node)
    return out


def _significant(values):
    """Leaves specific enough that appearing verbatim in the source means something.

    Booleans, None, 0 and 1 are excluded: any rule inevitably spells those out.
    """
    keep = set()
    for v in values:
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, str) and len(v) >= _TRIVIAL_STR_LEN:
            keep.add(v)
        elif isinstance(v, (int, float)) and abs(v) >= 2:
            keep.add(v)
    return keep


def _appears_verbatim(value, src: str) -> bool:
    if isinstance(value, str):
        return f'"{value}"' in src or f"'{value}'" in src
    return _re.search(r"(?<![\w.])%s(?![\w.])" % _re.escape(str(value)), src) is not None


def _lookup_keys(values, src: str, answers=(), where=None):
    """The subset of `values` the source uses AS A KEY: compared with == / != / in / not in,
    a dict key, a `match` case, or a subscript. A value that only sets a BOUND (`months > 12`,
    `len(plate) <= 10`) is a rule constant, not a key — ONODE-29's oracle validated `1..12`
    and was refused 10 times because one worked example happened to send months=12.

    An ALLOW-LIST is not a key either (16 Nov 2026): `if vehicle not in ("car", "motorcycle"):
    return None` says which values are legal, not which answer each one gets. Replaying the record
    of refused saves through the detector showed it still refusing ONODE-29's and ONODE-31's
    oracles — both compare the stored row with the request field by field — for that one line,
    twelve times in one round. The exemption is narrow: `not in` against two or more constants, in
    an `if` whose body leaves at once without naming any of `answers`. One allowed value
    (`!= "KK1234"`), an `==`, a dict key or a subscript still count, so a table behind a guard is
    still a table.

    `where` (a dict), when given, receives {key: first line it is used as a key on}.
    Falls back to the textual test when the source does not parse (the sandbox reports that)."""
    import ast
    try:
        tree = ast.parse(src)
    except Exception:
        return {v for v in values if _appears_verbatim(v, src)}
    answers = set(answers or ())

    def const_in(node):
        out = set()
        for n in ast.walk(node):
            if isinstance(n, ast.Constant) and not isinstance(n.value, bool) and n.value in values:
                out.add(n.value)
        return out

    def leaves_without_answer(body):
        if not body or not isinstance(body[-1], (ast.Return, ast.Raise)):
            return False
        return not any(isinstance(c, ast.Constant) and not isinstance(c.value, bool) and c.value in answers
                       for stmt in body for c in ast.walk(stmt))

    allow_lists = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.If) and leaves_without_answer(n.body):
            for c in ast.walk(n.test):
                if (isinstance(c, ast.Compare) and len(c.ops) == 1 and isinstance(c.ops[0], ast.NotIn)
                        and isinstance(c.comparators[0], (ast.Tuple, ast.List, ast.Set))
                        and len(c.comparators[0].elts) >= 2):
                    allow_lists.add(id(c))

    keys = set()

    def add(found, node):
        for k in found:
            if where is not None and k not in where:
                where[k] = getattr(node, "lineno", 0)
        keys.update(found)

    for n in ast.walk(tree):
        if isinstance(n, ast.Compare):
            if id(n) in allow_lists:
                continue
            sides = [n.left] + list(n.comparators)
            for i, op in enumerate(n.ops):
                if isinstance(op, (ast.Eq, ast.NotEq, ast.In, ast.NotIn)):
                    add(const_in(sides[i]) | const_in(sides[i + 1]), n)
        elif isinstance(n, ast.Dict):
            for k in n.keys:
                if k is not None:
                    add(const_in(k), k)
        elif isinstance(n, ast.Subscript):
            add(const_in(n.slice), n)
        elif isinstance(n, ast.match_case):
            add(const_in(n.pattern), n.pattern)
    return keys


def _source_lines(src: str, by_line: dict, limit: int = 4) -> list:
    """["line 7: if action == \"retire\":", …] for {value: line number}, one entry per line."""
    lines = src.splitlines()
    out = []
    for no in sorted({n for n in by_line.values() if n}):
        if 0 < no <= len(lines):
            out.append(f"line {no}: {lines[no - 1].strip()[:110]}")
    return out[:limit]


def _mandated_literals(contract: dict):
    """Quoted string literals in the contract's response spec (`success`, each endpoint's
    `success`) — the values the contract obliges every success answer to carry verbatim."""
    specs = [contract.get("success")]
    for ep in contract.get("endpoints") or []:
        if isinstance(ep, dict):
            specs.append(ep.get("success"))
    text = " ".join(str(v) for v in _leaves(specs, []) if isinstance(v, str))
    # a mandated literal may have spaces: ONODE-16's reason "no successful payment attempt" (the
    # old [^"\s] skipped every multi-word value, and the oracle was refused 7 times for returning
    # the very strings the endpoint spec quotes)
    literals = [s.strip() for s in _re.findall(r'"([^"\n]{%d,120})"' % _TRIVIAL_STR_LEN, text)
                if s.strip()]
    # the declared success STATUS is mandated the same way (ONODE-12 round 4: the oracle's
    # `return {"status": 201, ...}` read as a looked-up answer)
    for spec in specs:
        if isinstance(spec, dict) and isinstance(spec.get("status"), int):
            literals.append(spec["status"])
    return literals


_CHECK_IN = _re.compile(r"\bCHECK\s*\(\s*\(?\s*[A-Za-z_][\w.]*\s*\)?\s+IN\s*\(([^()]*)\)", _re.I)


def check_vocabulary(sql_texts) -> set:
    """The string literals of every `CHECK (<column> IN ('A', 'B', …))` in `sql_texts` — a closed
    set of values the DATABASE allows in that column (24 Dec 2026, ONODE-94)."""
    out = set()
    for text in sql_texts or ():
        if not isinstance(text, str):
            continue
        for m in _CHECK_IN.finditer(text):
            out.update(s for s in _re.findall(r"'([^'\n]{1,120})'", m.group(1)))
    return out


def lookup_table_oracle(contract: dict, vocabulary=None):
    """Return {"keys", "answers", "key_lines", "answer_lines"} when rules_code is a lookup table,
    else None. The two `*_lines` lists quote the source lines the verdict rests on, so the refusal
    can show WHAT was seen: without them a round re-wrote its validation twelve times while the
    detector was looking at one other line.

    `vocabulary`: values a CHECK constraint the project's delivered schema already carries allows
    in a column (`migrations.check_vocabulary`). The contract's own `schema_changes` count too."""
    src = contract.get("rules_code")
    if not isinstance(src, str) or not src.strip():
        return None
    successes = [w for w in (contract.get("worked_examples") or [])
                 if isinstance(w, dict) and isinstance(w.get("expected"), dict) and w["expected"]]
    if not successes:
        return None

    inputs = _leaves([w.get("input") for w in successes], [])

    answers = set()
    for w in successes:
        answers |= _significant(_leaves(w.get("expected"), []))
    answers -= _significant(inputs)          # echoed fields are legitimately literal

    # A declared error message is the contract's own vocabulary, not a looked-up answer: the rule
    # is REQUIRED to return that exact string, so its presence in the source proves nothing. Without
    # this, every validation-shaped rule reads as a table — PLRS-14's rewrite mapped states to the
    # seven declared details, derived each one, and still tripped (2) because all seven answers are,
    # necessarily, spelled out. Computed values are untouched, so a real table (a per-plate driver
    # name, a hardcoded price) is still caught.
    answers -= {e.get("body", {}).get("detail")
                for e in (contract.get("error_contract") or [])
                if isinstance(e, dict) and isinstance(e.get("body"), dict)}
    # …and so is a declared error's STATUS: a rule that must answer 402 for a decline has to spell
    # 402 out. ONODE-12: an oracle that computed every branch from the gateway body was refused 13
    # times for "looking up" 402 / 502 — the very codes its error_contract declares.
    answers -= {e.get("status") for e in (contract.get("error_contract") or [])
                if isinstance(e, dict) and isinstance(e.get("status"), int)}
    # …and so is a literal the response spec itself fixes (`currency: always the literal "THB"`,
    # `status: "ACTIVE"`): a constant the contract mandates is not an answer looked up per input.
    # Only the success/endpoint spec counts — a value merely mentioned in a business rule is not
    # mandated output, so a per-plate driver name stays a finding.
    answers -= set(_mandated_literals(contract))
    # …and so is a value a CHECK constraint fixes as a column's closed vocabulary (24 Dec 2026,
    # ONODE-94). The card's deliverable was WHICH payment_attempts row each path writes; the oracle
    # computed price and status from the input and wrote outcome 'SUCCESS' / 'DECLINED' /
    # 'UNAVAILABLE' / 'MISMATCH', the four values `payment_attempts_outcome_check` allows. It was
    # refused four times in a row for "looking up" them and the round ended BLOCKED. A row's enum
    # is the schema's word, like a declared error detail. Only a CHECK the delivered schema (or
    # this contract's own schema_changes) carries counts; a prose mention does not, so a per-plate
    # driver name or a hardcoded price is still a finding.
    own_sql = [s for s in (contract.get("schema_changes") or []) if isinstance(s, str)]
    answers -= check_vocabulary(own_sql) | set(vocabulary or ())

    # An html_contains ANCHOR is the same kind of thing as a declared error detail: the page is
    # required to render that exact text, so the rule has no choice but to return it verbatim and
    # its presence in the source proves nothing. Without this every [WEB] page card whose oracle
    # branches on a state name reads as a table — PLRS-76's oracle picks between two render states
    # (file present / no usable file) and was rejected for "looking up" the very strings the
    # contract obliges it to produce. Only anchors are exempt; a computed value that happens to be
    # displayed is still judged, and a non-page oracle is untouched.
    for w in successes:
        anchors = w["expected"].get("html_contains")
        if isinstance(anchors, str):
            anchors = [anchors]
        if isinstance(anchors, list):
            answers -= _significant(_leaves(anchors, []))
    if len(answers) < 2:                     # too little evidence to call it a table
        return None
    # the keys are judged LAST, knowing the answers: an allow-list whose branch only refuses the
    # input is validation, and "refuses" means it names none of them (_lookup_keys)
    key_at: dict = {}
    keys = _lookup_keys(_significant(inputs), src, answers=answers, where=key_at)
    if not keys:
        return None
    if all(_appears_verbatim(a, src) for a in answers):
        answer_at = {}
        for no, line in enumerate(src.splitlines(), 1):
            for a in answers:
                if a not in answer_at and _appears_verbatim(a, line):
                    answer_at[a] = no
        return {"keys": sorted(map(str, keys))[:4], "answers": sorted(map(str, answers))[:6],
                "key_lines": _source_lines(src, key_at), "answer_lines": _source_lines(src, answer_at)}
    return None
