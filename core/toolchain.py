"""How a stack builds and tests — the facts an agent's LOOP needs, not its prompt (2 Nov 2026).

Why: the prompts went stack-neutral on 1 Nov, but Hephaestus's loop still knew Python by heart.
It counted a test run only when the command contained "pytest", counted a file as source only
under `src/` or `app/`, read failures from pytest's `FAILED path::name` lines, and told the model
"use pytest". On a Node/TypeScript repo that meant a failing vitest run was never seen as a
failure (the commit gate stayed open), `lib/*.ts` was "not source" (task_complete refused), and
every hint pointed at the wrong tool. None of that is the agent's business to hardcode.

Where the facts come from, in order (later wins, key by key):
  1. neutral defaults below              — no stack, no claims (exit code is the only verdict)
  2. the stack's `toolchain:` in agents/<agent>/skills/stacks/<stack>/stack.yaml
  3. the repo's `"toolchain": {...}` in `.olympus/project.json` — the repo knows itself best
     (same rule as gates.json / project.json: the repo declares, Olympus obeys)

A malformed project.json is LOUD (ValueError from load_manifest), never a silent fallback.
An unknown key in either place is refused too — a typo'd `test_flies` would otherwise leave the
default in force and nobody would know why the override "does nothing".
"""
import fnmatch
import os
import re
from dataclasses import dataclass, field, fields
from typing import Dict, List, Optional, Tuple

_SOURCE_EXTS = (".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".gd",
                ".c", ".cc", ".cpp", ".h", ".hpp", ".ino", ".sql")


@dataclass
class Toolchain:
    stack: str = ""
    language: str = ""             # what the hints call the code ("Python", "TypeScript")
    runner: str = "tests"          # what the hints call the test tool ("pytest", "vitest")
    test: str = ""                 # the command that runs the suite
    test_markers: List[str] = field(default_factory=list)   # a command containing one IS a test run
    results: str = "exit-code"     # how to read a test run: pytest | vitest | jest | exit-code
    test_files: List[str] = field(default_factory=lambda: [      # named like a test = a test
        "tests/*", "*/tests/*", "test/*", "*/test/*", "test_*", "*/test_*", "*_test.*",
        "*.test.*", "*.spec.*", "__tests__/*", "*/__tests__/*", "spec/*", "*/spec/*"])
    source_roots: List[str] = field(default_factory=list)   # under these = source, always
    source_exts: List[str] = field(default_factory=lambda: list(_SOURCE_EXTS))
    code_exts: List[str] = field(default_factory=list)       # THIS stack's own code (.py / .ts …)
    setup: List[str] = field(default_factory=list)          # run after checkout (npm install …)
    local_dirs: List[str] = field(default_factory=list)     # tool-made dirs git must never see
    blocking: List[str] = field(default_factory=list)       # commands that never return
    fixtures_file: str = ""        # the repo's shared test fixtures — read-only for the agent
    infra_files: List[str] = field(default_factory=list)    # stack's dependency manifests etc.
    fence: str = ""                # code fence language in examples ("python", "ts")
    example_source: str = "<path to the source file>"
    example_code: str = "(the complete file content)"
    example_print: str = "(the complete file content)"
    probe: Dict[str, str] = field(default_factory=dict)     # {"file": …, "run": …}
    hints: Dict[str, str] = field(default_factory=dict)     # stack-specific wording, by name
    origin: Dict[str, str] = field(default_factory=dict)    # key -> "stack" | "repo"

    # ── questions the loop asks ────────────────────────────────────────────────────────
    def is_test_command(self, command: str) -> bool:
        cmd = str(command or "")
        markers = list(self.test_markers) or ([self.test] if self.test else [])
        return any(m and m in cmd for m in markers)

    def is_blocking(self, command: str) -> bool:
        cmd = str(command or "")
        return any(b and b in cmd for b in self.blocking)

    def classify(self, path: str) -> str:
        """'source' | 'test' | 'config' — for the Definition of Done and the endpoint-first hint."""
        p = str(path or "").strip().replace("\\", "/")
        # named like a test first: src/x.test.ts is a test even though it lives under src/
        if any(fnmatch.fnmatch(p, pat) for pat in self.test_files):
            return "test"
        if any(p.startswith(r.rstrip("/") + "/") for r in self.source_roots):
            return "source"
        if p.endswith(tuple(self.source_exts)):
            return "source"
        return "config"

    def source_label(self) -> str:
        return " or ".join(r.rstrip("/") + "/" for r in self.source_roots) or "source files"

    @property
    def parser(self) -> "_Results":
        return _PARSERS.get(self.results, _ExitCode)()


# ─────────────────────────────────────────────────────────────── reading a test run
_ANSI = re.compile(r"\[[0-9;]*[A-Za-z]")


def _plain(out) -> str:
    """The run's text without colour codes — vitest colours its summary when it thinks it may,
    and `[2m Test Files [22m` matches no pattern written for `Test Files`."""
    return _ANSI.sub("", str(out or ""))


class _Results:
    """How to read one test run's output. The base reads nothing but the exit code, which every
    runner on every platform has — a stack with no parser is still judged, just more coarsely."""
    name = "exit-code"

    def recognizes(self, out: str) -> bool:
        return False

    def failed(self, out: str) -> bool:
        return "Command Failed (Exit Code" in _plain(out)

    def summary_failed(self, out: str) -> bool:
        return self.failed(out)

    def error_lines(self, out: str) -> List[str]:
        lines = [ln.strip() for ln in _plain(out).splitlines() if ln.strip()]
        return lines[-15:]

    def failing_tests(self, out: str) -> List[Tuple[str, str]]:
        return []

    def defines(self, src: str, name: str) -> bool:
        return False

    def unparseable(self, out: str) -> bool:
        return "syntaxerror" in _plain(out).lower()

    def failed_count(self, out: str) -> int:
        return 0


_ExitCode = _Results


class _Pytest(_Results):
    """Exactly what the loop read before 2 Nov — moved, not changed."""
    name = "pytest"

    def recognizes(self, out):
        return "pytest" in _plain(out).lower()

    def failed(self, out):
        out = _plain(out)
        return "FAILURES" in out or "ERRORS" in out

    def summary_failed(self, out):
        # Read the pytest SUMMARY, not a stray "error" substring. A passing run's deprecation
        # warning (e.g. "errors.pydantic.dev") contains "error" and must NOT be read as a
        # failure — that false match deadlocked PLRS-4 (6 passed, yet the wall blocked deploy).
        low = _plain(out).lower()
        if re.search(r"\b\d+\s+(failed|error)", low) or "no tests ran" in low:
            return True
        return "passed" not in low

    def error_lines(self, out):
        return [ln.strip() for ln in _plain(out).splitlines()
                if ln.strip().startswith(("E   ", "ERROR ", "FAILED "))]

    def failing_tests(self, out):
        return [(p.replace("\\", "/"), n) for p, n in
                re.findall(r"FAILED\s+([\w./\\-]+\.py)::(?:\w+::)*(\w+)", _plain(out))]

    def defines(self, src, name):
        return bool(re.search(rf"^\s*(?:async\s+)?def\s+{re.escape(name)}\s*\(", src or "", re.M))

    def unparseable(self, out):
        low = _plain(out).lower()
        return ("syntaxerror" in low or "indentationerror" in low
                or "error during collection" in low or "importerror while loading conftest" in low)

    def failed_count(self, out):
        m = re.search(r"(\d+) failed", _plain(out))
        return int(m.group(1)) if m else 0


class _Vitest(_Results):
    """vitest and jest. The verdict is the exit code (both exit 1 on any failure); the output is
    read only for the things the hints need: which tests failed and what they said."""
    name = "vitest"
    _ERR = ("FAIL ", "×", "✗", "●", "AssertionError", "Error:", "TypeError", "ReferenceError",
            "SyntaxError", "Expected", "Received", "→", "❯")

    def recognizes(self, out):
        out = _plain(out)
        return bool(re.search(r"(?m)^\s*(Test Files|Tests:?)\s+\d", out)) or "vitest" in out.lower()

    def error_lines(self, out):
        return [ln.strip() for ln in _plain(out).splitlines() if ln.strip().startswith(self._ERR)]

    def failing_tests(self, out):
        found = []
        for m in re.finditer(r"(?m)^\s*(?:FAIL|×|✗)\s+([\w./\\-]+\.(?:test|spec)\.[cm]?[jt]sx?)"
                             r"\s*>\s*(.+?)\s*$", _plain(out)):
            found.append((m.group(1).replace("\\", "/"), m.group(2).split(" > ")[-1].strip()))
        path = None
        for ln in _plain(out).splitlines():          # jest: "FAIL path" then "● Suite › name"
            s = ln.strip()
            mf = re.match(r"FAIL\s+([\w./\\-]+\.(?:test|spec)\.[cm]?[jt]sx?)\s*$", s)
            if mf:
                path = mf.group(1).replace("\\", "/")
            elif path and s.startswith("●") and "›" in s:
                found.append((path, s.split("›")[-1].strip()))
        return list(dict.fromkeys(found))

    def defines(self, src, name):
        src = src or ""
        return any(f"{q}{name}{q}" in src for q in ("'", '"', "`"))

    def unparseable(self, out):
        low = _plain(out).lower()
        return ("syntaxerror" in low or "transform failed" in low or "failed to parse" in low
                or "failed to load" in low)

    def failed_count(self, out):
        m = (re.search(r"Tests:?\s+(\d+) failed", _plain(out))
             or re.search(r"(\d+) failed", _plain(out)))
        return int(m.group(1)) if m else 0


_PARSERS = {"pytest": _Pytest, "vitest": _Vitest, "jest": _Vitest, "exit-code": _ExitCode}

_KEYS = {f.name for f in fields(Toolchain)} - {"stack", "origin"}


def _apply(tc: Toolchain, data: dict, source: str, where: str) -> None:
    unknown = sorted(set(data) - _KEYS)
    if unknown:
        raise ValueError(f"{where}: unknown toolchain key(s) {unknown} — known: {sorted(_KEYS)}")
    if "results" in data and data["results"] not in _PARSERS:
        raise ValueError(f"{where}: results '{data['results']}' — known: {sorted(_PARSERS)}")
    for k, v in data.items():
        default = getattr(tc, k)
        if isinstance(default, list) and isinstance(v, str):
            v = [v]
        if type(v) is not type(default):
            raise ValueError(f"{where}: toolchain.{k} must be {type(default).__name__}, "
                             f"got {type(v).__name__}")
        setattr(tc, k, list(v) if isinstance(v, list) else (dict(v) if isinstance(v, dict) else v))
        tc.origin[k] = source


def load(agent: str, stack: Optional[str], workspace: Optional[str] = None) -> Toolchain:
    """The toolchain for this agent on this stack, with the repo's overrides when `workspace`
    is a checkout of it. Raises ValueError on a bad declaration (loud, see module doc)."""
    tc = Toolchain(stack=stack or "")
    if stack:
        from core.roles import load_stack
        st = load_stack(agent, stack)
        declared = (st.extra.get("toolchain") if st else None) or {}
        if declared:
            _apply(tc, declared, "stack", f"agents/{agent.lower()}/skills/stacks/{stack}/stack.yaml")
    if workspace and os.path.isdir(workspace):
        from core.tools.project_manifest import load_manifest
        repo = load_manifest(workspace).get("toolchain") or {}
        if not isinstance(repo, dict):
            raise ValueError(f"{workspace}: .olympus/project.json toolchain must be an object")
        if repo:
            _apply(tc, repo, "repo", f"{workspace}/.olympus/project.json")
    return tc


def active(workspace: Optional[str] = None, agent: Optional[str] = None) -> Optional[Toolchain]:
    """The running agent's toolchain (its stack from stack_for, the repo from its workspace).
    None for an agent with no stack axis — it has no toolchain to speak of."""
    from core.config import settings
    agent = agent or getattr(settings, "CURRENT_AGENT_NAME", "")
    try:
        from core.roles import load_role, stack_for
        if not load_role(agent).stack:
            return None
        stack = stack_for(agent)
    except (FileNotFoundError, OSError, KeyError):
        return None
    return load(agent, stack, workspace if workspace is not None else settings.AGENT_WORKSPACE)


def defined_on_base(workspace: str, results: "_Results", path: str, name: str,
                    bases=("origin/main", "origin/master")) -> bool:
    """Was this test already on the base branch? (then it is the spec, not this round's draft)"""
    from core.tools.git_ops import run_git_cmd
    for base in bases:
        try:
            src = run_git_cmd(f'git show "{base}:{path}"', cwd=workspace, timeout=15, check=False)
        except Exception:  # noqa: BLE001
            src = ""
        if src and results.defines(src, name):
            return True
    return False
