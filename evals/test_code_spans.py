# -*- coding: utf-8 -*-
"""replace_function / move_functions on TypeScript (6 Nov 2026) — and Python unchanged.

Until now both verbs read Python `ast` only, so every `.ts` file got "does not parse" and the
node-ts / react-native slots told the model to rewrite whole modules — the move that cost PLRS-86
eight rejections in Python and the reason the verbs exist. `core/code_spans.py` now resolves a
definition's span per language (Python `ast`, TS/TSX/JS tree-sitter).

  1. code_spans: Python spans equal the old ast arithmetic; TS spans include `export`, the
     decorator and the JSDoc above; arrow consts are functions; `const X = 42` is a const;
     duplicates / missing names raise; a broken file raises with the line
  2. replace_function on .ts: exported arrow function replaced in place, the rest of the module
     byte-identical; an exported function replaced without `export` is refused; a .tsx component
  3. move_functions on .ts: two definitions (one with JSDoc) move verbatim with their `export`,
     the source keeps everything else, cross-language move refused
  4. tool.ts_syntax: a broken .ts write refused with the line under node-ts; the same write under
     python-fastapi is NOT judged by this guard (registry stacks=); a valid .ts write lands
  5. Python: replace_function / move_functions behave exactly as before (decorators, detail=)
  6. an unsupported suffix gets the "knows Python and TypeScript" refusal, not a crash
No LLM, no network.
"""
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Hephaestus"
os.environ["HEPHAESTUS_STACK"] = "node-ts"

from core import code_spans  # noqa: E402
from core.tools import file_ops  # noqa: E402

WS = tempfile.mkdtemp(prefix="olympus_spans_")
settings.__class__.AGENT_WORKSPACE = property(lambda self: WS)

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + (f"\n       {extra}" if extra and not cond else ""))


def put(rel, text):
    p = os.path.join(WS, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return p


def get(rel):
    with open(os.path.join(WS, rel), encoding="utf-8") as f:
        return f.read()


TS = '''import { Router } from "express";

const router = Router();

/** Price of a pass, in THB. */
export const priceOf = async (vehicle: string, months: number): Promise<number> => {
  if (months < 1) throw new Error("months must be at least 1");
  return months * 1500;
};

export function quotePass(vehicle: string, months: number): number {
  return months * 10;
}

function helper(x: number): number {
  return x + 1;
}

@Injectable()
export class PassService {
  run(): void {}
}

export interface Quote {
  total: number;
}

export type Vehicle = "car" | "bike";
const LIMIT = 42;

export default router;
'''

print("== 1. code_spans ==")
defs = {d.name: d for d in code_spans.top_level_definitions("typescript", TS)}
check("every named definition found",
      set(defs) == {"router", "priceOf", "quotePass", "helper", "PassService", "Quote", "Vehicle", "LIMIT"},
      sorted(defs))
check("arrow const is a function, exported, JSDoc included",
      defs["priceOf"].kind == "function" and defs["priceOf"].exported and defs["priceOf"].start == 4
      and defs["priceOf"].end == 9, defs.get("priceOf"))
check("plain function declaration", defs["helper"].kind == "function" and not defs["helper"].exported
      and (defs["helper"].start, defs["helper"].end) == (14, 17), defs.get("helper"))
check("decorated exported class spans the decorator", defs["PassService"].kind == "class"
      and (defs["PassService"].start, defs["PassService"].end) == (18, 22), defs.get("PassService"))
check("interface / type / const kinds", (defs["Quote"].kind, defs["Vehicle"].kind, defs["LIMIT"].kind,
                                         defs["router"].kind) == ("interface", "type", "const", "const"))
try:
    code_spans.definition_span("typescript", TS, "helper2", kinds=code_spans.FUNCTION_KINDS)
    check("missing name raises LookupError", False)
except LookupError as e:
    check("missing name raises LookupError listing what is there", "quotePass" in str(e), str(e))
try:
    code_spans.definition_span("typescript", TS + "\nfunction helper() {}\n", "helper")
    check("duplicate raises", False)
except LookupError as e:
    check("duplicate raises", "2 times" in str(e), str(e))
try:
    code_spans.top_level_definitions("typescript", "export function broken(x: number {\n  return x\n}\n")
    check("broken TS raises ParseError", False)
except code_spans.ParseError as e:
    check("broken TS raises ParseError with the line", e.lineno == 1, (e.msg, e.lineno))
check("parse_error None on valid TSX",
      code_spans.parse_error("tsx", 'export const App = () => <View testID="x"><Text>hi</Text></View>;\n') is None)
check("delivered strings (TS) keep the thrown message",
      "months must be at least 1" in code_spans.delivered_strings("typescript", TS))

PY = '''import os


@app.get("/x")
def route_x():
    raise HTTPException(status_code=404, detail="x not found here")


def plain(a):
    return a


class Model(Base):
    pass
'''
pdefs = {d.name: d for d in code_spans.top_level_definitions("python", PY)}
check("python spans = old ast arithmetic (decorator line included)",
      (pdefs["route_x"].start, pdefs["route_x"].end) == (3, 6) and (pdefs["plain"].start, pdefs["plain"].end) == (8, 10)
      and pdefs["Model"].kind == "class", {k: (v.start, v.end) for k, v in pdefs.items()})
check("python delivered strings = detail= only",
      code_spans.delivered_strings("python", PY) == {"x not found here"})
check("suffix → language", [code_spans.language_of(p) for p in ("a.py", "b.ts", "c.tsx", "d.mjs", "e.gd")]
      == ["python", "typescript", "tsx", "javascript", ""])

print("== 2. replace_function on .ts ==")
put("src/passes.ts", TS)
NEW = '''/** Price of a pass, in THB — now with a bike rate. */
export const priceOf = async (vehicle: string, months: number): Promise<number> => {
  if (months < 1) throw new Error("months must be at least 1");
  return months * (vehicle === "bike" ? 500 : 1500);
};'''
r = file_ops.replace_function("src/passes.ts", "priceOf", NEW)
after = get("src/passes.ts")
check("replaced in place", r.startswith("✅") and "bike rate" in after and after.count("priceOf") == 1, r)
check("rest of the module byte-identical",
      after.split("bike rate")[0].endswith("/** Price of a pass, in THB — now with a ")
      and after.endswith(TS[TS.index("export function quotePass") - 1:]), after[-120:])
r = file_ops.replace_function("src/passes.ts", "quotePass", "function quotePass(v: string, m: number): number {\n  return m * 20;\n}")
check("dropping the export is refused", r.startswith("❌") and "EXPORTED" in r and "return months * 10" in get("src/passes.ts"), r)
r = file_ops.replace_function("src/passes.ts", "nope", "function nope() {}")
check("unknown name → the error lists the functions", r.startswith("❌") and "quotePass" in r, r)
put("app/Screen.tsx", 'import { View } from "react-native";\n\nexport function Screen() {\n  return <View testID="old" />;\n}\n\nexport const other = () => 1;\n')
r = file_ops.replace_function("app/Screen.tsx", "Screen", 'export function Screen() {\n  return <View testID="quote-screen" />;\n}')
check("tsx component replaced", r.startswith("✅") and 'testID="quote-screen"' in get("app/Screen.tsx")
      and "export const other" in get("app/Screen.tsx"), r)

print("== 3. move_functions on .ts ==")
put("src/passes.ts", TS)
r = file_ops.move_functions("src/passes.ts", "src/pricing.ts", "priceOf, Quote")
src, dst = get("src/passes.ts"), get("src/pricing.ts")
check("moved with export + JSDoc, verbatim", r.startswith("✅") and dst.startswith("/** Price of a pass, in THB. */\nexport const priceOf")
      and "export interface Quote {\n  total: number;\n}" in dst, (r, dst[:200]))
check("source keeps everything else", "priceOf" not in src and "Quote" not in src
      and all(s in src for s in ("export function quotePass", "function helper", "@Injectable()", "export default router;")), src)
r = file_ops.move_functions("src/passes.ts", "src/legacy.py", "helper")
check("cross-language move refused", r.startswith("❌") and "same language" in r, r)
r = file_ops.move_functions("src/passes.ts", "src/x.ts", "ghost")
check("unknown name refused, lists definitions", r.startswith("❌") and "quotePass" in r, r)

print("== 4. tool.ts_syntax ==")
r = file_ops.write_file("src/broken.ts", "export function broken(x: number {\n  return x;\n}\n")
check("broken .ts refused with the line (node-ts)", r.startswith("❌") and "does not parse as typescript" in r
      and "line 1" in r and not os.path.exists(os.path.join(WS, "src/broken.ts")), r)
r = file_ops.write_file("src/ok.ts", "export const ok = (): number => 1;\n")
check("valid .ts lands", r.startswith("✅") and os.path.exists(os.path.join(WS, "src/ok.ts")), r)
check("guard applies under node-ts", file_ops._guard_applies("tool.ts_syntax") is True)
os.environ["HEPHAESTUS_STACK"] = "python-fastapi"
try:
    from core import roles
    roles.forget_declared("Hephaestus") if hasattr(roles, "forget_declared") else None
except Exception:  # noqa: BLE001
    pass
check("guard does NOT apply under python-fastapi (registry stacks=)", file_ops._guard_applies("tool.ts_syntax") is False)
os.environ["HEPHAESTUS_STACK"] = "react-native"
check("guard applies under react-native", file_ops._guard_applies("tool.ts_syntax") is True)
os.environ["HEPHAESTUS_STACK"] = "python-fastapi"

print("== 5. Python unchanged ==")
put("src/routes.py", PY)
r = file_ops.replace_function("src/routes.py", "route_x", '@app.get("/x")\ndef route_x():\n    raise HTTPException(status_code=404, detail="x not found here")\n    # changed\n')
check("python replace_function (decorator span)", r.startswith("✅") and "# changed" in get("src/routes.py")
      and get("src/routes.py").count("@app.get") == 1, r)
# a Base model may only move INTO src/models.py (guard C) — the Python door is unchanged
r = file_ops.move_functions("src/routes.py", "src/models.py", "plain, Model")
check("python move_functions (class + function into src/models.py)",
      r.startswith("✅") and "def plain" in get("src/models.py") and "class Model" in get("src/models.py")
      and "def plain" not in get("src/routes.py") and "class Model" not in get("src/routes.py"), r)
r = file_ops.replace_function("src/routes.py", "route_x", "def route_x():\n    return 1\n") \
    if "def route_x" in get("src/routes.py") else "skip"
check("python replace_function swaps the whole decorated span (no dangling decorator)",
      r == "skip" or (r.startswith("✅") and "@app.get" not in get("src/routes.py") and "return 1" in get("src/routes.py")), r)

print("== 6. unsupported suffix ==")
put("game/main.gd", "func _ready():\n\tpass\n")
r = file_ops.replace_function("game/main.gd", "_ready", "func _ready():\n\tprint(1)\n")
check("gdscript → knows-Python-and-TypeScript refusal", r.startswith("❌") and "knows Python" in r, r)

shutil.rmtree(WS, ignore_errors=True)
print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
