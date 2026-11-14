# -*- coding: utf-8 -*-
"""Do the round's tests catch a bug in the round's code? Mutation check (OLY-47, 14 Nov 2026).

Prior art: Meta's ACH ("Mutation-Guided LLM-based Test Generation at Meta", arXiv 2501.12862):
a FEW simulated faults aimed at the code in question, not exhaustive mutation testing, and a test
counts when it fails against a fault. Of the 571 tests ACH kept, 277 would have been thrown away
by a line-coverage criterion. Coverage says a line ran; a mutant says a test would notice the
line being WRONG.

Olympus's own reason: "green is not evidence" (PLRS-73: every gate green and three agents wrong).
TDD red-first proves a test was red once; obligation ids prove a test NAMES the rule; neither
proves the test would fail if the rule were broken. A test that asserts `status == 200` and
nothing else passes against `price * 2` and `price * 0` alike.

How, with no LLM:
  1. the lines this branch ADDED in source files (`git diff -U0 origin/main...HEAD`)
  2. one small fault per chosen line: a comparison flipped or loosened, && <-> ||, a boolean
     flipped, an integer literal +1, + <-> - (conservative tokens only; strings and comments are
     never touched)
  3. a mutant that no longer PARSES is stillborn and not counted (a syntax error "kills" every
     mutant and would flatter weak tests) — Python by `ast`, TS/JS by tree-sitter
  4. the stack's test command runs once per mutant; red = killed, green = SURVIVED, timeout =
     killed (the usual convention); the file is restored byte for byte after every mutant
  5. survivors are named: file:line, the original and the mutant — "add a test that fails here"

The cap (`MUTATION_MAX`, default 8) keeps the cost to a few test runs. An equivalent mutant (one
that changes nothing observable) can never be killed, so the gate that uses this refuses ONCE per
round and then lets the round through with the survivors written down (agents/hephaestus).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

MAX_DEFAULT = 8
TIMEOUT_DEFAULT = 240

# (pattern, replacement, label) — applied to code with strings/comments blanked out, so a match
# position is always real code. Order = preference when a line offers several.
_OPS: List[Tuple[re.Pattern, str, str]] = [
    (re.compile(r"(?<![=!<>])===(?!=)"), "!==", "=== -> !=="),
    (re.compile(r"!=="), "===", "!== -> ==="),
    (re.compile(r"(?<![=!<>])==(?![=])"), "!=", "== -> !="),
    (re.compile(r"(?<![!=])!=(?!=)"), "==", "!= -> =="),
    (re.compile(r"(?<![<>=!-])<=(?![=>])"), "<", "<= -> <"),
    (re.compile(r"(?<![<>=!-])>=(?![=>])"), ">", ">= -> >"),
    (re.compile(r"(?<=\s)<(?=\s)"), "<=", "< -> <="),
    (re.compile(r"(?<=\s)>(?=\s)"), ">=", "> -> >="),
    (re.compile(r"&&"), "||", "&& -> ||"),
    (re.compile(r"\|\|"), "&&", "|| -> &&"),
    (re.compile(r"(?<=\s)and(?=\s)"), "or", "and -> or"),
    (re.compile(r"(?<=\s)or(?=\s)"), "and", "or -> and"),
    (re.compile(r"\btrue\b"), "false", "true -> false"),
    (re.compile(r"\bfalse\b"), "true", "false -> true"),
    (re.compile(r"\bTrue\b"), "False", "True -> False"),
    (re.compile(r"\bFalse\b"), "True", "False -> True"),
    (re.compile(r"(?<=\s)\+(?=\s)"), "-", "+ -> -"),
    (re.compile(r"(?<=\s)-(?=\s)"), "+", "- -> +"),
    (re.compile(r"(?<![\w.])(\d+)(?![\w.])"), None, "n -> n+1"),
]

_SKIP_LINE = re.compile(r"^\s*(import\b|from\s+\S+\s+import\b|export\s+(type|interface)\b|type\s+\w+|"
                        r"interface\s+\w+|#|//|/\*|\*|@|def\s|class\s|async\s+def\s|function\s)")


@dataclass
class Mutant:
    path: str            # repo-relative
    line: int            # 1-based
    original: str        # the line as it is
    mutated: str         # the line with one fault
    label: str           # "=== -> !=="
    status: str = ""     # killed | survived | stillborn | timeout | error


def _blank_literals(line: str) -> str:
    """The line with string contents and trailing comments replaced by spaces (same length)."""
    out, i, n, quote = [], 0, len(line), None
    while i < n:
        c = line[i]
        if quote:
            out.append(" ")
            if c == "\\" and i + 1 < n:
                out.append(" ")
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c in "\"'`":
            quote = c
            out.append(" ")
        elif c == "#" or line.startswith("//", i):
            out.append(" " * (n - i))
            break
        else:
            out.append(c)
        i += 1
    return "".join(out)


def mutate_line(line: str, is_literal=None) -> Optional[Tuple[str, str]]:
    """(mutated line, label) for the first operator the line offers, or None. `is_literal(col)`
    (from the file's parse) says a position sits inside a string, a template or a comment that
    began on an EARLIER line — which a single line cannot know."""
    if not line.strip() or _SKIP_LINE.match(line):
        return None
    code = _blank_literals(line)
    for pat, rep, label in _OPS:
        for m in pat.finditer(code):
            if is_literal and is_literal(m.start()):
                continue
            if rep is None:     # integer literal + 1
                val = str(int(m.group(1)) + 1)
                return line[:m.start()] + val + line[m.end():], f"{m.group(1)} -> {val}"
            return line[:m.start()] + rep + line[m.end():], label
    return None


_LITERAL_TS = {"string", "template_string", "string_fragment", "comment", "regex", "jsx_text",
               "html_comment"}


def literal_oracle(path: str, text: str):
    """f(line_no, col) -> True when that position is inside a string / template / comment.
    ONODE-50 (14 Nov 2026, first real run): 4 of 5 "survivors" were HTML and CSS inside a
    multi-line template literal — `<meta charset="utf-8">=` survives because no test asserts
    markup, and a check that reports noise teaches the reader to skip it. TS/JS by tree-sitter
    (a `${…}` substitution is code again), Python by tokenize. Unknown language: never literal."""
    try:
        from core.code_spans import TS_LANGUAGES, _parser, language_of
        lang = language_of(path)
    except Exception:  # noqa: BLE001
        return lambda n, c: False
    lines = text.split("\n")
    if lang in TS_LANGUAGES:
        try:
            root = _parser(lang).parse(text.encode("utf-8")).root_node
        except Exception:  # noqa: BLE001
            return lambda n, c: False

        def ts(n, c):
            ln = lines[n - 1] if 0 < n <= len(lines) else ""
            b = len(ln[:c].encode("utf-8"))
            node = root.descendant_for_point_range((n - 1, b), (n - 1, b + 1))
            while node is not None:
                if node.type == "template_substitution":
                    return False
                if node.type in _LITERAL_TS:
                    return True
                node = node.parent
            return False
        return ts
    if lang == "python":
        import io
        import tokenize
        spans = []
        try:
            for tok in tokenize.generate_tokens(io.StringIO(text).readline):
                if tok.type in (tokenize.STRING, tokenize.COMMENT) or tokenize.tok_name.get(tok.type) == "FSTRING_MIDDLE":
                    spans.append((tok.start, tok.end))
        except (tokenize.TokenError, IndentationError, SyntaxError):
            return lambda n, c: False
        return lambda n, c: any(s <= (n, c) < e for s, e in spans)
    return lambda n, c: False


def added_lines(workspace: str, base: str = "origin/main") -> dict:
    """{repo-relative path: [1-based line numbers this branch added]} from a -U0 three-dot diff."""
    r = subprocess.run(["git", "-C", workspace, "diff", "-U0", "--no-color", f"{base}...HEAD"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out, path = {}, None
    for ln in (r.stdout or "").splitlines():
        if ln.startswith("+++ "):
            p = ln[4:].strip()
            path = None if p == "/dev/null" else (p[2:] if p.startswith("b/") else p)
        elif ln.startswith("@@") and path:
            m = re.search(r"\+(\d+)(?:,(\d+))?", ln)
            if m:
                start, count = int(m.group(1)), int(m.group(2) or 1)
                out.setdefault(path, []).extend(range(start, start + count))
    return {p: ls for p, ls in out.items() if ls}


def _parses(path: str, text: str) -> bool:
    try:
        from core.code_spans import language_of, parse_error
        lang = language_of(path)
        if not lang:
            return True          # a language we cannot parse: trust the test run
        return parse_error(lang, text, path) is None
    except Exception:  # noqa: BLE001
        return True


def candidates(workspace: str, files: dict, limit: int = MAX_DEFAULT) -> List[Mutant]:
    """Up to `limit` mutants, spread across files and lines round-robin (deterministic)."""
    per_file = []
    for rel in sorted(files):
        p = os.path.join(workspace, rel)
        try:
            with open(p, encoding="utf-8", newline="") as f:
                text = f.read()
        except OSError:
            continue
        lines = text.split("\n")
        lit = literal_oracle(rel, text)
        found = []
        for no in files[rel]:
            if 1 <= no <= len(lines):
                got = mutate_line(lines[no - 1], lambda c, _n=no: lit(_n, c))
                if got:
                    found.append(Mutant(rel, no, lines[no - 1], got[0], got[1]))
        if found:
            # spread within the file too: every k-th changed line, not the first `limit`
            step = max(1, len(found) // max(1, limit))
            per_file.append(found[::step])
    out = []
    while len(out) < limit and any(per_file):
        for f in per_file:
            if f and len(out) < limit:
                out.append(f.pop(0))
    return out[:limit]


def _env(workspace: str) -> dict:
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", CI="1")
    env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + env.get("PATH", "")
    venv = os.path.join(workspace, ".venv", "Scripts" if os.name == "nt" else "bin")
    if os.path.isdir(venv):
        env["PATH"] = venv + os.pathsep + env["PATH"]
    env["PYTHONPATH"] = workspace + os.pathsep + env.get("PYTHONPATH", "")
    return env


def _default_run(workspace: str, command: str, timeout: int) -> Tuple[Optional[int], str]:
    try:
        r = subprocess.run(command, shell=True, cwd=workspace, env=_env(workspace), capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout, input="")
        return r.returncode, ((r.stdout or "") + (r.stderr or ""))[-2000:]
    except subprocess.TimeoutExpired:
        return None, f"timed out after {timeout}s"


def run(workspace: str, test_command: str, is_source: Callable[[str], bool], limit: int = None,
        timeout: int = None, base: str = "origin/main", runner=None) -> dict:
    """Mutate, test, restore. {"baseline_ok", "mutants": [Mutant], "killed", "survived", "counted"}.
    A RED baseline (the suite fails without any mutant) runs nothing — a mutant cannot be judged."""
    limit = int(limit if limit is not None else os.getenv("MUTATION_MAX") or MAX_DEFAULT)
    timeout = int(timeout or os.getenv("MUTATION_TIMEOUT_S") or TIMEOUT_DEFAULT)
    runner = runner or _default_run
    files = {p: ls for p, ls in added_lines(workspace, base).items() if is_source(p)}
    muts = candidates(workspace, files, limit)
    result = {"baseline_ok": None, "mutants": muts, "killed": 0, "survived": 0, "counted": 0}
    if not muts or not test_command:
        return result
    code, _ = runner(workspace, test_command, timeout)
    result["baseline_ok"] = code == 0
    if code != 0:
        return result
    for m in muts:
        p = os.path.join(workspace, m.path)
        with open(p, "rb") as f:
            raw = f.read()
        text = raw.decode("utf-8")
        lines = text.split("\n")
        if lines[m.line - 1] != m.original:
            m.status = "error"
            continue
        lines[m.line - 1] = m.mutated
        mutated = "\n".join(lines)
        if not _parses(m.path, mutated):
            m.status = "stillborn"
            continue
        try:
            with open(p, "wb") as f:
                f.write(mutated.encode("utf-8"))
            code, _ = runner(workspace, test_command, timeout)
            m.status = "timeout" if code is None else ("survived" if code == 0 else "killed")
        finally:
            with open(p, "wb") as f:
                f.write(raw)
    counted = [m for m in muts if m.status in ("killed", "survived", "timeout")]
    result["counted"] = len(counted)
    result["killed"] = sum(1 for m in counted if m.status != "survived")
    result["survived"] = sum(1 for m in counted if m.status == "survived")
    return result


def report(result: dict) -> str:
    """The survivors, named, for the developer (or a PR comment)."""
    surv = [m for m in result.get("mutants") or [] if m.status == "survived"]
    if not surv:
        return ""
    lines = [f"🧬 Mutation check: {result['killed']}/{result['counted']} faults put into the code this branch "
             f"adds were caught by a failing test; {len(surv)} were NOT — every test stayed green:"]
    for m in surv:
        lines.append(f"  - {m.path}:{m.line} ({m.label})\n      was: {m.original.strip()}\n"
                     f"      bug: {m.mutated.strip()}")
    lines.append("A test that cannot tell the code from this bug is not checking that line. Add or sharpen "
                 "a test that FAILS on the bug (assert the value, not just the status), run the tests, "
                 "commit + push. If the change truly cannot be observed (an equivalent mutant), say so in "
                 "your summary — this check refuses once per round.")
    return "\n".join(lines)
