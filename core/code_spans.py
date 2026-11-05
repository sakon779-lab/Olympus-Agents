# -*- coding: utf-8 -*-
"""Where a top-level definition starts and ends — per language.

`replace_function` and `move_functions` (core/tools/file_ops.py) need one thing from a source
file: the line span of a named top-level definition, decorators / doc comment / `export`
included, so a whole function can be swapped or moved without the agent describing its
boundaries. Until 6 Nov 2026 that came from Python's `ast` only, so both verbs refused every
`.ts` file and the node-ts / react-native slots told the model to rewrite the whole module
instead — the exact move that cost PLRS-86 eight rejections in Python and the reason the verbs
exist. This module answers the same question for TypeScript / TSX / JavaScript through
tree-sitter (`tree-sitter-language-pack`, already in the venv for the KB ingester), and keeps
Python on `ast`, so the Python answer is byte-identical to before.

The parser is chosen by the file's suffix: a `.py` in a node repo is still Python. WHETHER a
guard built on this runs is the registry's call (`core/guardrails.py` `stacks=`), not this
module's.

    language_of(path)                   -> "python" | "typescript" | "tsx" | "javascript" | ""
    parse_error(language, text)         -> None, or "<message> (line N)"
    top_level_definitions(language, text) -> [Span]      (raises ParseError)
    definition_span(language, text, name, kinds=None) -> Span  (raises LookupError / ParseError)
    delivered_strings(language, text)   -> set of strings a merged suite may assert on

Spans are LINE based (0-based start, exclusive end) so callers splice `splitlines(keepends=True)`
exactly as they always did.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import List, Optional, Set

_SUFFIX = {
    ".py": "python",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".tsx": "tsx", ".jsx": "tsx",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
}
TS_LANGUAGES = ("typescript", "tsx", "javascript")

# tree-sitter node types that name a top-level definition, and what we call them
_TS_KINDS = {
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "class_declaration": "class",
    "abstract_class_declaration": "class",
    "interface_declaration": "interface",
    "type_alias_declaration": "type",
    "enum_declaration": "enum",
}
_TS_FUNCTION_VALUES = ("arrow_function", "function_expression", "function",
                       "generator_function")
FUNCTION_KINDS = ("function",)
MOVABLE_KINDS = ("function", "class", "interface", "type", "enum", "const")


class ParseError(ValueError):
    def __init__(self, msg: str, lineno: int):
        super().__init__(msg)
        self.msg, self.lineno = msg, lineno


@dataclass
class Span:
    name: str
    kind: str          # function | class | interface | type | enum | const
    start: int         # 0-based line index, decorators / leading doc comment / `export` included
    end: int           # exclusive 0-based line index
    exported: bool = False

    def text(self, lines: List[str]) -> str:
        return "".join(lines[self.start:self.end])


def language_of(path: str) -> str:
    return _SUFFIX.get(os.path.splitext(str(path))[1].lower(), "")


def is_supported(path: str) -> bool:
    return bool(language_of(path))


# ── Python: `ast`, exactly as the tools did before ────────────────────────────────────────
def _py_definitions(text: str) -> List[Span]:
    import ast
    try:
        tree = ast.parse(text)
    except SyntaxError as e:
        raise ParseError(e.msg or "invalid syntax", int(e.lineno or 0)) from None
    out = []
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            kind = "function"
        elif isinstance(n, ast.ClassDef):
            kind = "class"
        else:
            continue
        start = min([n.lineno] + [d.lineno for d in n.decorator_list]) - 1
        out.append(Span(n.name, kind, start, n.end_lineno))
    return out


def _py_parse_error(text: str, name: str = "<file>") -> Optional[str]:
    try:
        compile(text, name, "exec")
    except SyntaxError as e:
        return f"{e.msg} (line {e.lineno})"
    return None


def _py_delivered_strings(text: str) -> Set[str]:
    """`detail="…"` keyword strings (FastAPI error messages) ≥ 8 chars — what merged suites assert."""
    import ast
    found: Set[str] = set()
    try:
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "detail" and isinstance(kw.value, ast.Constant) \
                            and isinstance(kw.value.value, str) and len(kw.value.value) >= 8:
                        found.add(kw.value.value)
    except SyntaxError:
        pass
    return found


# ── TypeScript / TSX / JavaScript: tree-sitter ────────────────────────────────────────────
_PARSERS = {}


def _parser(language: str):
    if language not in _PARSERS:
        from tree_sitter_language_pack import get_parser
        _PARSERS[language] = get_parser(language)
    return _PARSERS[language]


def _first_error(node):
    if node.type == "ERROR" or node.is_missing:
        return node
    for c in node.children:
        r = _first_error(c)
        if r is not None:
            return r
    return None


def _ts_parse_error(language: str, text: str) -> Optional[str]:
    tree = _parser(language).parse(text.encode("utf-8"))
    root = tree.root_node
    if not root.has_error:
        return None
    err = _first_error(root)
    if err is None:
        return "syntax error (line ?)"
    row = err.start_point[0] + 1
    if err.is_missing:
        return f"missing '{err.type}' (line {row})"
    snippet = err.text.decode("utf-8", "replace").strip().splitlines()[0][:60] if err.text else ""
    return f"unexpected `{snippet}` (line {row})" if snippet else f"syntax error (line {row})"


def _ts_name_and_kind(decl):
    """(name, kind) of a declaration node, or (None, None) when it has no name to find."""
    kind = _TS_KINDS.get(decl.type)
    if kind:
        name = decl.child_by_field_name("name")
        return (name.text.decode("utf-8", "replace") if name is not None else None), kind
    if decl.type in ("lexical_declaration", "variable_declaration"):
        declarators = [d for d in decl.named_children if d.type == "variable_declarator"]
        if len(declarators) != 1:          # `const a = 1, b = 2` names two things — not one span
            return None, None
        d = declarators[0]
        name, value = d.child_by_field_name("name"), d.child_by_field_name("value")
        if name is None or name.type != "identifier":
            return None, None               # destructuring: `const { a, b } = …`
        kind = "function" if value is not None and value.type in _TS_FUNCTION_VALUES else "const"
        return name.text.decode("utf-8", "replace"), kind
    return None, None


def _ts_definitions(language: str, text: str) -> List[Span]:
    err = _ts_parse_error(language, text)
    if err:
        msg, _, line = err.rpartition(" (line ")
        try:
            lineno = int(line.rstrip(")"))
        except ValueError:
            lineno = 0
        raise ParseError(msg or err, lineno)
    root = _parser(language).parse(text.encode("utf-8")).root_node
    out: List[Span] = []
    children = list(root.children)
    for i, node in enumerate(children):
        exported = node.type == "export_statement"
        decl = node.child_by_field_name("declaration") if exported else node
        if decl is None:                    # `export default () => 1`, `export { a }` — nameless
            continue
        name, kind = _ts_name_and_kind(decl)
        if not name:
            continue
        start = node.start_point[0]
        # a doc comment (JSDoc) directly above belongs to the definition — include it when the
        # comment ends on the line right before (a blank line between = a stray comment)
        j = i - 1
        while j >= 0 and children[j].type == "comment" and children[j].end_point[0] + 1 == start:
            start = children[j].start_point[0]
            j -= 1
        out.append(Span(name, kind, start, node.end_point[0] + 1, exported))
    return out


def _ts_delivered_strings(language: str, text: str) -> Set[str]:
    """Every string literal ≥ 8 chars — a TS error message is `detail: "…"`, a thrown message,
    a `res.status(400).json({…})` field; no single keyword marks them, so keep them all."""
    found: Set[str] = set()
    try:
        root = _parser(language).parse(text.encode("utf-8")).root_node
    except Exception:  # noqa: BLE001
        return found

    def walk(n):
        if n.type == "string":
            frag = "".join(c.text.decode("utf-8", "replace") for c in n.children
                           if c.type == "string_fragment")
            if len(frag) >= 8:
                found.add(frag)
        elif n.type == "template_string" and not any(c.type == "template_substitution"
                                                     for c in n.children):
            raw = n.text.decode("utf-8", "replace")[1:-1]
            if len(raw) >= 8:
                found.add(raw)
        for c in n.children:
            walk(c)
    walk(root)
    return found


# ── the public face ───────────────────────────────────────────────────────────────────────
def parse_error(language: str, text: str, name: str = "<file>") -> Optional[str]:
    """None when `text` parses as `language`; otherwise a one-line reason ending in `(line N)`."""
    if language == "python":
        return _py_parse_error(text, name)
    if language in TS_LANGUAGES:
        return _ts_parse_error(language, text)
    raise ValueError(f"unsupported language: {language!r}")


def top_level_definitions(language: str, text: str) -> List[Span]:
    if language == "python":
        return _py_definitions(text)
    if language in TS_LANGUAGES:
        return _ts_definitions(language, text)
    raise ValueError(f"unsupported language: {language!r}")


def definition_span(language: str, text: str, name: str, kinds=None) -> Span:
    """The ONE definition called `name` (of a kind in `kinds`, default: any).
    LookupError when it is missing or defined more than once — the message lists what IS there."""
    defs = [d for d in top_level_definitions(language, text) if kinds is None or d.kind in kinds]
    hits = [d for d in defs if d.name == name]
    if not hits:
        what = "function" if kinds == FUNCTION_KINDS else "definition"
        names = [d.name for d in defs]
        raise LookupError(f"no top-level {what} named '{name}'. Defined here: "
                          f"{', '.join(names[-25:]) or '(none)'}")
    if len(hits) > 1:
        raise LookupError(f"'{name}' is defined {len(hits)} times — fix the duplicate first.")
    return hits[0]


def delivered_strings(language: str, text: str) -> Set[str]:
    if language == "python":
        return _py_delivered_strings(text)
    if language in TS_LANGUAGES:
        return _ts_delivered_strings(language, text)
    return set()


def file_language_error(path: str, verb: str) -> Optional[str]:
    """The refusal for a file no parser here understands — says what the verb DOES know."""
    if language_of(path):
        return None
    return (f"❌ Error: {verb} knows Python (.py) and TypeScript/JavaScript (.ts/.tsx/.js) files; "
            f"{os.path.basename(path)} is neither. Use edit_file for a one-line change or "
            f"read_file + write_file for the whole file.")
