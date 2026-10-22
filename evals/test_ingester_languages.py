"""No-LLM checks for SCRUM-39: the ingester reads JS/MJS and MD, and says so when it can't.

The evidence case that opened the card: webapp/js/08-owner-init.js declared 5 functions
(goUrl, buyAll, closeBuy, renderShare + arrow isOwner) and sync answered "No interesting
functions/classes found ... Skipped" — indistinguishable from an empty file. These checks
replay that file's shapes and pin the honest-unsupported message.

    python evals/test_ingester_languages.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.sync_code_pipeline import (  # noqa: E402
    SUPPORTED_EXTENSIONS,
    missing_symbol_gap,
    parse_file,
    parse_js_file,
    parse_markdown_file,
    run_code_file_sync,
)

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


def write_tmp(suffix, content):
    f = tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False,
                                    encoding="utf-8", dir=tempfile.gettempdir())
    f.write(content)
    f.close()
    return f.name


# ── JS: the 08-owner-init.js evidence case ──────────────────────────────────
print("== parse_js_file ==")
JS = '''
/**
 * เปิดลิงก์ไปหน้าปลายทาง
 */
function goUrl(url) {
  window.location = url;
}

async function buyAll() {
  const r = await fetch('/api/buy');
  renderShare(r);
}

export function closeBuy() { hideModal(); }

function renderShare(data) {
  if (data.ok) { drawPanel(data); }
}

const isOwner = (user) => user.role === 'owner';
'''
js_path = write_tmp(".js", JS)
nodes = parse_js_file(js_path, "ZZEVAL-1")
names = {n["name"] for n in nodes}
by = {n["name"]: n for n in nodes}
check("all 5 functions extracted (evidence case)",
      names == {"goUrl", "buyAll", "closeBuy", "renderShare", "isOwner"})
check("JSDoc above goUrl captured",
      "เปิดลิงก์" in by.get("goUrl", {}).get("docstring", ""))
check("calls extracted without JS keywords",
      "renderShare" in by.get("buyAll", {}).get("calls", []) and
      "if" not in by.get("renderShare", {}).get("calls", []))
check("await/fetch call captured, await not treated as a call",
      "fetch" in by.get("buyAll", {}).get("calls", []) and
      "await" not in by.get("buyAll", {}).get("calls", []))
check("arrow snippet stays on its own line",
      "isOwner" in by and "role === 'owner'" in by["isOwner"]["code_snippet"] and
      "goUrl" not in by["isOwner"]["code_snippet"])
check("brace-matched snippet closes at its own brace",
      by.get("renderShare", {}).get("code_snippet", "").rstrip().endswith("}") and
      "isOwner" not in by.get("renderShare", {}).get("code_snippet", ""))
os.unlink(js_path)

mjs_path = write_tmp(".mjs", "export const guardCap = (n) => n <= 500;\n")
check(".mjs handled via parse_file dispatch",
      [n["name"] for n in parse_file(mjs_path, "ZZEVAL-1")] == ["guardCap"])
os.unlink(mjs_path)

# ── Markdown ────────────────────────────────────────────────────────────────
print("== parse_markdown_file ==")
MD = '''DecoLens คืออะไร — ย่อหน้าเปิดก่อนหัวข้อแรก

# ภาพรวม
ระบบจับคู่ห้อง

## เพดานค่าใช้จ่าย
รายวันไม่เกิน 500 บาท ดู _guard.js

## ตัวอย่าง
เคสแรก

## ตัวอย่าง
เคสสอง
'''
md_path = write_tmp(".md", MD)
sections = parse_markdown_file(md_path, "ZZEVAL-1")
sec_names = [s["name"] for s in sections]
check("intro before first heading becomes a node",
      any(n.endswith("(intro)") for n in sec_names))
check("each heading becomes a node",
      "ภาพรวม" in sec_names and "เพดานค่าใช้จ่าย" in sec_names)
check("duplicate headings get distinct names",
      "ตัวอย่าง" in sec_names and "ตัวอย่าง (2)" in sec_names)
check("section body carries its paragraphs",
      any("500 บาท" in s["code_snippet"] for s in sections))
check("doc nodes are typed doc_section with no calls",
      all(s["type"] == "doc_section" and s["calls"] == [] for s in sections))

headingless = write_tmp(".md", "แค่ย่อหน้าเดียว ไม่มีหัวข้อ\n")
check("heading-less file still yields one node",
      len(parse_markdown_file(headingless, "ZZEVAL-1")) == 1)
os.unlink(headingless)
os.unlink(md_path)

# ── module header: "ทำไมไฟล์นี้ถึงมีอยู่" (เคส catalog/sanitary.py) ─────────
print("== module header ==")
from tools.sync_code_pipeline import parse_python_file as _parse_py  # noqa: E402

PY_HDR = '''# ตั้งใจไม่สต๊อกสุขภัณฑ์จนถึง v27 — เหตุผล: supplier ยังไม่ยืนยันสเปกท่อ
# และการเดาสเปกผิดแพงกว่าการไม่มีของ

import re

def sanitary_class(item):
    return "none"
'''
p = write_tmp(".py", PY_HDR)
mods = [e for e in _parse_py(p, "ZZEVAL-1") if e["type"] == "module"]
check("floating header comment above imports becomes a module node",
      len(mods) == 1 and "ไม่สต๊อกสุขภัณฑ์" in mods[0]["docstring"]
      and "v27" in mods[0]["docstring"])
check("module node is named after the file (with extension)",
      mods[0]["name"].endswith(".py"))
os.unlink(p)

PY_DOC = '"""โมดูลนี้จับคู่ห้อง"""\n\n# และมีโน้ตหัวไฟล์\n\ndef go_match():\n    pass\n'
p = write_tmp(".py", PY_DOC)
mods = [e for e in _parse_py(p, "ZZEVAL-1") if e["type"] == "module"]
check("module docstring and header comment are combined",
      len(mods) == 1 and "จับคู่ห้อง" in mods[0]["docstring"] and "โน้ตหัวไฟล์" in mods[0]["docstring"])
os.unlink(p)

p = write_tmp(".py", "import os\n\ndef f():\n    pass\n")
check("file without a header yields no module node",
      [e for e in _parse_py(p, "ZZEVAL-1") if e["type"] == "module"] == [])
os.unlink(p)

JS_HDR = "// guard กลาง: เพดานทุก endpoint อยู่ไฟล์นี้\n// แก้ที่นี่ที่เดียว\n\nfunction guard() { return 1; }\n"
p = write_tmp(".js", JS_HDR)
mods = [e for e in parse_js_file(p, "ZZEVAL-1") if e["type"] == "module"]
check("js // header block becomes a module node",
      len(mods) == 1 and "เพดานทุก endpoint" in mods[0]["docstring"])
os.unlink(p)

JS_GLUED = "/**\n * เปิดลิงก์\n */\nfunction goUrl(u) { return u; }\n"
p = write_tmp(".js", JS_GLUED)
check("JSDoc glued to the first function is NOT a module header",
      [e for e in parse_js_file(p, "ZZEVAL-1") if e["type"] == "module"] == [])
os.unlink(p)

JS_SEP = "/*\n สคริปต์ฝั่ง search ทั้งหน้า\n*/\n\nconst run = () => 1;\n"
p = write_tmp(".js", JS_SEP)
mods = [e for e in parse_js_file(p, "ZZEVAL-1") if e["type"] == "module"]
check("blank-separated /* */ IS a module header",
      len(mods) == 1 and "ฝั่ง search" in mods[0]["docstring"])
os.unlink(p)

# ── Honest unsupported answer ───────────────────────────────────────────────
print("== unsupported extension ==")
java_path = write_tmp(".java", "class Foo {}\n")   # legacy ฝั่ง Atlas — ยังไม่รองรับจริง
msg = run_code_file_sync(java_path, "ZZEVAL-999")  # epic never consulted for this answer
check("unsupported extension names itself, not 'skipped'",
      "ยังไม่รองรับ" in msg and ".java" in msg and "Skipped" not in msg)
check("unsupported answer lists what IS supported",
      all(ext in msg for ext in sorted(SUPPORTED_EXTENSIONS)))
os.unlink(java_path)

check("supported set covers py/js(x)/cjs/mjs/ts(x)/md/sql/c(pp)/ini/gd",
      SUPPORTED_EXTENSIONS == {".py", ".js", ".jsx", ".cjs", ".mjs", ".ts", ".tsx", ".md", ".sql",
                               ".c", ".cc", ".cpp", ".h", ".hpp", ".ino", ".ini", ".gd"})

# ── GDScript (SOB2, Godot) ────────────────────────────────────────────────────
GD = """## Answer checking for the tower.

extends Node
class_name TowerJudge

const MAX_WRONG_PER_DAY := 5  ## per floor, per player
const near_cutoff = 1
enum Verdict { OK, NEAR, WRONG }

## Normalize, then compare hashes.
func judge(answer: String) -> int:
\tvar n = normalize(answer)
\tif hasher.matches(n):
\t\treturn Verdict.OK
\treturn Verdict.WRONG

static func normalize(s: String) -> String:
\treturn s.strip_edges().to_lower()

class Quota:
\t## Wrong answers left today.
\tfunc left() -> int:
\t\treturn MAX_WRONG_PER_DAY
"""
p = write_tmp(".gd", GD)
gd = {(n["type"], n["name"]): n for n in parse_file(p, "ZZEVAL-1")}
check(".gd: class_name becomes a class node carrying the file header",
      gd.get(("class", "TowerJudge"), {}).get("docstring") == "Answer checking for the tower.")
check(".gd: functions (incl. static) belong to the script class",
      gd.get(("function", "judge"), {}).get("parent_class") == "TowerJudge"
      and gd.get(("function", "normalize"), {}).get("parent_class") == "TowerJudge")
check(".gd: ## doc above a func is captured without the leading #",
      gd.get(("function", "judge"), {}).get("docstring") == "Normalize, then compare hashes.")
check(".gd: plain and obj.method() calls are both captured",
      gd.get(("function", "judge"), {}).get("calls") == ["matches", "normalize"])
check(".gd: an inner class owns its own methods",
      ("class", "Quota") in gd and gd.get(("function", "left"), {}).get("parent_class") == "Quota")
check(".gd: UPPER_CASE const (:= form) is a constant with value and trailing reason",
      gd.get(("constant", "MAX_WRONG_PER_DAY"), {}).get("value") == "5"
      and gd[("constant", "MAX_WRONG_PER_DAY")]["docstring"] == "per floor, per player")
check(".gd: lower_case const is not a constant node (same rule as JS)",
      ("constant", "near_cutoff") not in gd)
check(".gd: enum becomes a node", ("enum", "Verdict") in gd)
check(".gd: declaration counter agrees with the parser (no missing-symbol gap)",
      missing_symbol_gap(p, list(gd.values())) == "")
os.unlink(p)

# ── data-file guard (เกิดจาก model_demo.js 6.2MB ของ DecoLens) ──────────────
print("== data-file guard ==")
from tools.sync_code_pipeline import data_file_reason, parse_file  # noqa: E402

gen_path = write_tmp(".js", "// @generated by dump_ui_data.py\nconst DATA = {};\n")
check("@generated marker in header blocks the file",
      "@generated" in data_file_reason(gen_path))
check("parse_file yields nothing for a generated file",
      parse_file(gen_path, "ZZEVAL-1") == [])
os.unlink(gen_path)

blob_path = write_tmp(".js", "const GLB_DEMO = 'QUJD" + "x" * 60000 + "';\n")
check("giant single-line data file is blocked (avg line length)",
      "minified" in data_file_reason(blob_path) or "data dump" in data_file_reason(blob_path))
os.unlink(blob_path)

normal_path = write_tmp(".js", "function ok() {\n  return 1;\n}\n")
check("normal source passes the guard", data_file_reason(normal_path) == "")
msg_reason = run_code_file_sync(write_tmp(".js", "// @generated\nconst X = 1;\n"), "ZZEVAL-999")
check("single-file sync answers with the reason, not 'Skipped'",
      "ไม่เข้ากราฟ" in msg_reason and "Skipped" not in msg_reason)
os.unlink(normal_path)

py_big = write_tmp(".py", "# หนึ่งค่ายักษ์\nBIG = '" + "y" * 4000 + "'\n")
from tools.sync_code_pipeline import parse_python_file as _ppf  # noqa: E402
big_entries = [e for e in _ppf(py_big, "ZZEVAL-1") if e["type"] == "constant"]
check("constant snippet capped at 500 chars even when the line is huge",
      big_entries and len(big_entries[0]["code_snippet"]) <= 500
      and len(big_entries[0]["value"]) <= 500)
os.unlink(py_big)

# ── TypeScript (MVPitch: src/ ทั้ง 180 ไฟล์เป็น .ts/.tsx) ────────────────────
# ถ้า parser มองไม่เห็น แอปทั้งตัวจะ "เข้ากราฟสำเร็จ 0 โหนด" — ล้มเหลวที่ดูเหมือนสำเร็จ
print("== TypeScript / TSX ==")
TS_SRC = """\
export type SlowMoFps = 120 | 240;

/** payload ที่ hub ส่งกลับ */
export interface BallDetection {
  x: number;
  y: number;
}

export enum Zone { Left, Right }

export async function GET(req: Request): Promise<Response> {
  const rows = await loadRows();
  return Response.json(rows);
}

export const BottomNav: React.FC<NavProps> = ({ items }) => {
  return <nav>{items.length}</nav>;
};

const clampSpeed = (v: number): number => Math.min(v, 100);

export async function updateGroupPlan(
  groupId: string,
  plan: string
): Promise<{ error?: string }> {
  await requireSuperAdmin();
  return {};
}

export const MAX_KICK_KMH = 140;   // เพดานความเร็วที่ยอมรับว่าเป็นการยิงจริง
"""
ts_path = write_tmp(".tsx", TS_SRC)
ts_nodes = parse_file(ts_path, "ZZEVAL-1")
by_name = {n["name"]: n for n in ts_nodes}
check("plain function survives type annotations", "GET" in by_name)
check("arrow with a TYPED name is found (const X: React.FC<P> = ...)", "BottomNav" in by_name)
check("arrow with a RETURN type is found ((v: number): number => ...)", "clampSpeed" in by_name)
check("interface becomes its own node", by_name.get("BallDetection", {}).get("type") == "interface")
check("type alias becomes its own node", by_name.get("SlowMoFps", {}).get("type") == "type")
check("enum becomes its own node", by_name.get("Zone", {}).get("type") == "enum")
check("interface body is captured, not just its name",
      "x: number" in by_name.get("BallDetection", {}).get("code_snippet", ""))
check("JSDoc above the interface is kept as its docstring",
      "hub" in by_name.get("BallDetection", {}).get("docstring", ""))
check("type alias snippet stops at the semicolon",
      by_name.get("SlowMoFps", {}).get("code_snippet", "").count("\n") == 0)
check("UPPER_CASE const still lands as a constant with its rationale",
      by_name.get("MAX_KICK_KMH", {}).get("type") == "constant"
      and "ยิงจริง" in by_name.get("MAX_KICK_KMH", {}).get("docstring", ""))
check("a symbol is never reported twice (function wins over type scan)",
      len(ts_nodes) == len(by_name))

# "ไฟล์นี้ดึงอะไรมาจากไหน" คือคำถามแรกของทุกคนที่จะแก้ไฟล์ที่ไม่เคยเห็น
print("== import block ==")
IMP = ('import { createServiceClient } from "@/lib/supabase/server";\n'
       'import type { Club } from "@/lib/types";\n'
       'import revalidatePath from "next/cache";\n\n'
       'export function go() { return 1; }\n')
p = write_tmp(".ts", IMP)
imp = [n for n in parse_file(p, "ZZEVAL-1") if n["type"] == "imports"]
check("one node per file, not one per line", len(imp) == 1)
check("the module it came from is recorded",
      "@/lib/supabase/server" in imp[0]["docstring"] and "next/cache" in imp[0]["docstring"])
check("imported symbols land in calls, so the graph can link them to the real node",
      "createServiceClient" in imp[0]["calls"] and "revalidatePath" in imp[0]["calls"])
check("...and `type`/`from` are not mistaken for symbols",
      "type" not in imp[0]["calls"] and "from" not in imp[0]["calls"])
check("the block's line range spans first import to last",
      imp[0]["lineno"] == 1 and imp[0]["end_lineno"] == 3)
os.unlink(p)

p = write_tmp(".ts", "export function alone() { return 1; }\n")
check("a file with no imports gets no empty node",
      [n for n in parse_file(p, "ZZEVAL-1") if n["type"] == "imports"] == [])
os.unlink(p)
# `): Promise<{ error?: string }> {` — ปีกกาตัวแรกเป็นของ *ชนิดข้อมูล* ไม่ใช่ body
# ถ้า brace-match เริ่มจากตรงนั้น snippet จะจบในบรรทัดเดียวและได้แต่ลายเซ็น
# เคสจริง: updateGroupPlan ของ MVPitch เก็บได้ 27-30 จากของจริง 27-44 — ตัวที่ทำให้ downgrade
# พังไม่เคยเข้ากราฟ ทั้งที่โหนดมีชื่ออยู่ครบ (วัดแล้ว 27 จุด 10 ไฟล์)
check("a return type with an inline object does NOT cut the body off",
      "requireSuperAdmin" in by_name.get("updateGroupPlan", {}).get("code_snippet", ""))
check("...so its line range covers the whole function, not just the signature",
      by_name.get("updateGroupPlan", {}).get("end_lineno", 0)
      - by_name.get("updateGroupPlan", {}).get("lineno", 0) >= 5)

# ปีกกาในลายเซ็นมีได้สองที่ และไม่ใช่ body ทั้งคู่ — destructured param เป็นสไตล์มาตรฐาน
# ของ React component ทุกตัว (108 จุดใน src/ ของ MVPitch) เคสจริง: EditClubForm ไฟล์ 225
# บรรทัด เคยเก็บเข้ากราฟได้ 1 บรรทัด
print("== ปีกกาในลายเซ็น ไม่ใช่ปีกกาของ body ==")
SIG_CASES = {
    "destructured param": (
        "export default function GroupPlanSelect({ groupId, currentPlan }: Props) {\n"
        "  const marker = 1;\n  return marker;\n}\n", "GroupPlanSelect"),
    "two brace pairs before the body": (
        "export default function EditClubForm({ club }: { club: Club }) {\n"
        "  const marker = 1;\n  return marker;\n}\n", "EditClubForm"),
    "signature broken across lines": (
        "export default function HubDashboard({\n  groupId,\n  anchors,\n}: Props) {\n"
        "  const marker = 1;\n  return marker;\n}\n", "HubDashboard"),
    "object default value": (
        "function withDefaults({ a, b } = {}) {\n  const marker = 1;\n  return marker;\n}\n",
        "withDefaults"),
    "arrow with a destructured param": (
        "const Row = ({ id }: RowProps) => {\n  const marker = 1;\n  return marker;\n};\n", "Row"),
    "generic AND destructure together": (
        "function pick<T>({ item }: Props<T>): T | null {\n  const marker = 1;\n  return marker;\n}\n",
        "pick"),
}
for label, (src, sym) in SIG_CASES.items():
    p = write_tmp(".tsx", src)
    found = {n["name"]: n for n in parse_file(p, "ZZEVAL-1")}
    check(f"{label}: the body is captured, not the signature alone",
          "marker" in found.get(sym, {}).get("code_snippet", ""))
    os.unlink(p)

# ด่านจับ "เข้าครบแต่ว่างเปล่า" — จับที่อาการ จึงจับบั๊กตัวถัดไปในตระกูลนี้ได้โดยไม่ต้องรู้จักมันก่อน
print("== ด่านจับโหนดที่เข้าครบแต่ไม่มีเนื้อ ==")
from tools.sync_code_pipeline import hollow_snippet_reason  # noqa: E402

check("a signature-only function node is flagged",
      "ลายเซ็น" in hollow_snippet_reason(
          {"type": "function", "code_snippet": "export function f(a: string)"}))
check("an unbalanced snippet is flagged",
      "ปีกกา" in hollow_snippet_reason(
          {"type": "function", "code_snippet": "function f() {\n  return 1;\n"}))
check("an empty snippet is flagged",
      hollow_snippet_reason({"type": "function", "code_snippet": ""}) != "")
check("a real function body is NOT flagged",
      hollow_snippet_reason(
          {"type": "function", "code_snippet": "function f() {\n  return 1;\n}"}) == "")
check("a one-line constant is not a function, so it is left alone",
      hollow_snippet_reason({"type": "constant", "code_snippet": "const MAX = 5"}) == "")
check("a legitimately tiny one-liner with a body is not flagged",
      hollow_snippet_reason(
          {"type": "function", "code_snippet": "const ok = () => { return 1; };"}) == "")
check("a complete one-line arrow expression is not flagged",
      hollow_snippet_reason(
          {"type": "function", "code_snippet": "const px = (i: number) => ML + i * PW;"}) == "")
# ภาษาที่ย่อหน้าตัดขอบเขต: body ที่ครบก็ไม่มีปีกกาสักตัว ด่านนับปีกกาจึงต้องไม่แตะ
# เคสจริงจาก secret_of_babylon_II 20 ต.ค. 2026 — เตือนผิด 10 ตัวรวด เพราะ .gd ไม่ได้
# อยู่ในรายการยกเว้นตอนที่ GDScript เข้ามา (b7b5241)
check(".gd: a two-line func with a real body is NOT flagged (indentation, not braces)",
      hollow_snippet_reason(
          {"type": "function", "file_path": "game/town-phase1/hud.gd", "lineno": 421,
           "end_lineno": 422,
           "code_snippet": "func character_visible() -> bool:\n\treturn _char.visible"}) == "")
check(".gd: a signature with NO body is still flagged (span gate survives the exemption)",
      hollow_snippet_reason(
          {"type": "function", "file_path": "game/town-phase1/hud.gd", "lineno": 421,
           "end_lineno": 430,
           "code_snippet": "func character_visible() -> bool:"}) != "")
check(".py keeps the same exemption",
      hollow_snippet_reason(
          {"type": "function", "file_path": "core/x.py", "lineno": 1, "end_lineno": 2,
           "code_snippet": "def f(x):\n    return x"}) == "")
check("a body shorter than its own declared line range is flagged, in ANY language",
      "จากช่วงที่ประกาศไว้" in hollow_snippet_reason(
          {"type": "function", "file_path": "hub_main.py", "lineno": 27, "end_lineno": 44,
           "code_snippet": "def f():\n    pass"}))
check("...but a container node legitimately stores only its header",
      hollow_snippet_reason({"type": "class", "file_path": "hub_main.py", "lineno": 276,
                             "end_lineno": 415, "code_snippet": "class PlayerState: ..."}) == "")
check("Python is exempt — indentation, not braces, closes a body",
      hollow_snippet_reason({"type": "function", "file_path": "hub_main.py",
                             "code_snippet": "def rssi_to_dist(r):\n    return 10 ** r"}) == "")
check("...and a Python dict literal is not an unbalanced brace",
      hollow_snippet_reason({"type": "function", "file_path": "hub_main.py",
                             "code_snippet": "def f():\n    return {'a': 1"}) == "")

# arrow แบบ expression กระจายหลายบรรทัดได้ — ตัดที่บรรทัดแรกจะเหลือแต่ลายเซ็น
MULTI_ARROW = ("  const toSvg = (xm: number, ym: number): [number, number] => [\n"
               "    ox + (xm + buf) * scale,\n    oy + (ym + buf) * scale,\n  ];\n")
p = write_tmp(".tsx", MULTI_ARROW)
got = {n["name"]: n for n in parse_file(p, "ZZEVAL-1")}
check("a multi-line arrow expression keeps its whole expression",
      "oy + (ym + buf)" in got.get("toSvg", {}).get("code_snippet", ""))
os.unlink(p)

# ของที่ "ไม่มีอยู่" ตรวจไม่เจอว่าหายไป — hollow จับได้แต่โหนดที่เกิดแล้วเนื้อขาด
# generic function ที่ regex ไม่รับไม่เกิดโหนดเลย จึงต้องมีด่านที่นับของแทนที่จะตรวจของ
print("== ด่านนับ: ประกาศที่มองเห็น เทียบกับโหนดที่สร้างได้ ==")
from tools.sync_code_pipeline import missing_symbol_gap  # noqa: E402

p = write_tmp(".ts", "export function a() { return 1; }\nexport function b() { return 2; }\n")
check("all declarations accounted for -> silent",
      missing_symbol_gap(p, [{"type": "function"}, {"type": "function"}]) == "")
check("a declaration with no node -> flagged",
      "parser" in missing_symbol_gap(p, [{"type": "function"}]))
os.unlink(p)

blob = write_tmp(".ts", "export function embedded() { return 1; }\nconst B64 = '"
                 + "Q" * 5000 + "';\n")
check("a file the data guard rejects is not counted as loss (og-font.ts)",
      missing_symbol_gap(blob, []) == "")
os.unlink(blob)
check("an unsupported language is left alone", missing_symbol_gap("x.rb", []) == "")

# ชื่อซ้ำในไฟล์เดียวเกิดได้จริง (ratings.ts: overallForIds สองตัว คนละฟังก์ชันแม่)
DUP = ("export async function outerA() {\n  function overallForIds(a) { return a; }\n}\n"
       "export async function outerB() {\n  function overallForIds(a) { return a * 2; }\n}\n")
p = write_tmp(".ts", DUP)
dup_names = [n["name"] for n in parse_file(p, "ZZEVAL-1") if n["type"] == "function"]
check("a same-named helper in another scope is kept, not silently dropped",
      dup_names.count("overallForIds") + dup_names.count("overallForIds (2)") == 2)
check("...and the two carry different bodies",
      len({n["code_snippet"] for n in parse_file(p, "ZZEVAL-1")
           if n["name"].startswith("overallForIds")}) == 2)
os.unlink(p)
os.unlink(ts_path)

ts_plain = write_tmp(".ts", "export function helper(a: string): void {}\n")
check(".ts dispatches to the TS parser too",
      [n["name"] for n in parse_file(ts_plain, "ZZEVAL-1")] == ["helper"])
os.unlink(ts_plain)

# ── SQL (Supabase schema + migrations) ──────────────────────────────────────
# "ตารางนี้มีคอลัมน์อะไร" คือคำถามที่ agent ถามบ่อยที่สุด
print("== SQL ==")
SQL_SRC = """\
-- ผู้เล่นหนึ่งคนต่อหนึ่งกลุ่ม
CREATE TABLE IF NOT EXISTS "public"."group_members" (
  "id" uuid PRIMARY KEY,
  "role" text NOT NULL
);

CREATE POLICY "members_select" ON "public"."group_members" FOR SELECT USING (true);

CREATE OR REPLACE FUNCTION public.join_group_by_code(code text)
RETURNS uuid AS $$
BEGIN
  RETURN NULL;   -- ; ข้างในต้องไม่ทำให้ snippet ขาดกลาง
END;
$$ LANGUAGE plpgsql;

alter table groups
  add column if not exists hub_field_width  float default 40.0,
  add column if not exists hub_field_height float default 25.0;

ALTER TABLE "public"."group_members" ENABLE ROW LEVEL SECURITY;
"""
sql_path = write_tmp(".sql", SQL_SRC)
sql_nodes = parse_file(sql_path, "ZZEVAL-1")
sql_by = {n["name"]: n for n in sql_nodes}
check("CREATE TABLE becomes a table node named without the public. prefix",
      sql_by.get("group_members", {}).get("type") == "table")
check("column list is inside the snippet",
      "role" in sql_by.get("group_members", {}).get("code_snippet", ""))
check("-- comment above the table is kept",
      "ผู้เล่นหนึ่งคน" in sql_by.get("group_members", {}).get("docstring", ""))
check("CREATE POLICY becomes a policy node", sql_by.get("members_select", {}).get("type") == "policy")
check("CREATE FUNCTION becomes a function node",
      sql_by.get("join_group_by_code", {}).get("type") == "function")
check("a $$-quoted body is not cut at the first inner semicolon",
      "LANGUAGE plpgsql" in sql_by.get("join_group_by_code", {}).get("code_snippet", ""))
check("ALTER TABLE ... ENABLE ROW LEVEL SECURITY becomes its own node",
      any(n["type"] == "rls" and "group_members" in n["name"] for n in sql_nodes))
check("...and it says which way it was flipped",
      any(n["name"].endswith("ENABLED") for n in sql_nodes if n["type"] == "rls"))
check("EVERY column of a multi-column ALTER is captured (not just the first)",
      sql_by.get("groups.hub_field_width", {}).get("type") == "column"
      and sql_by.get("groups.hub_field_height", {}).get("type") == "column")
os.unlink(sql_path)

# ── C / C++ (MVPitch firmware: ESP32 anchor + hub_receiver) ─────────────────
# protocol.h คือสัญญาสายไฟระหว่าง firmware กับ hub — หาไม่ได้จากที่อื่น
print("== C / C++ ==")
CPP_SRC = """\
// anchor firmware — TDMA slave
#include <stdint.h>

// Values start at 0x10 so they can never collide with anchor_slot
#define CMD_ANCHOR_PAIR  0x12  // assign anchor its TDMA slot
#define MAX_ANCHORS      8
#define ANCHOR_H              // include guard — ไม่ใช่ค่าคงที่
#define SQUARE(x) ((x)*(x))   // function-like macro — ไม่ใช่ค่าคงที่

// CMD_ANCHOR_PAIR — hub assigns slot + TDMA timing to one anchor
typedef struct {
    uint8_t  anchor_slot;
    uint16_t cycle_ms;
} PktAnchorPair;

enum State { IDLE, RANGING };

struct BleRssiEntry {
    uint8_t mac[6];
};

static inline uint8_t rssi_encode(int8_t dbm) { return (uint8_t)(dbm + 200); }

void handleLoraPacket(const uint8_t *buf, size_t len) {
    if (len < 2) { return; }
    while (len > 0) { len--; }
    savePairing(buf);
}
"""
cpp_path = write_tmp(".cpp", CPP_SRC)
cpp = {n["name"]: n for n in parse_file(cpp_path, "ZZEVAL-1")}
check("top-level function found", cpp.get("handleLoraPacket", {}).get("type") == "function")
check("static inline one-liner found", cpp.get("rssi_encode", {}).get("type") == "function")
check("if/while inside a body are NOT mistaken for functions",
      not {"if", "while", "return"} & set(cpp))
check("callee captured, control flow excluded",
      "savePairing" in cpp.get("handleLoraPacket", {}).get("calls", [])
      and "if" not in cpp.get("handleLoraPacket", {}).get("calls", []))
check("`typedef struct {...} Name;` is named by its TAIL", "PktAnchorPair" in cpp)
check("...and its packet fields are in the snippet",
      "cycle_ms" in cpp.get("PktAnchorPair", {}).get("code_snippet", ""))
check("...and the comment above it is the docstring",
      "TDMA timing" in cpp.get("PktAnchorPair", {}).get("docstring", ""))
check("tagged enum found", cpp.get("State", {}).get("type") == "enum")
check("tagged struct found", cpp.get("BleRssiEntry", {}).get("type") == "struct")
check("#define with a trailing comment keeps value AND rationale",
      cpp.get("CMD_ANCHOR_PAIR", {}).get("value") == "0x12"
      and "TDMA slot" in cpp.get("CMD_ANCHOR_PAIR", {}).get("docstring", ""))
check("#define without a comment still lands", cpp.get("MAX_ANCHORS", {}).get("value") == "8")
check("include guard (no value) is not a constant", "ANCHOR_H" not in cpp)
check("function-like macro is not a constant", "SQUARE" not in cpp)
os.unlink(cpp_path)

h_path = write_tmp(".h", "#define HUB_ID_LEN 8   // ยาวเท่านี้เพราะ MAC สั้นกว่า\n")
check(".h dispatches to the C parser too",
      [n["name"] for n in parse_file(h_path, "ZZEVAL-1")] == ["HUB_ID_LEN"])
os.unlink(h_path)

# ── โค้ดของคนอื่นต้องไม่เข้ากราฟ (คำสั่ง: เอาเฉพาะที่เราเขียน) ──────────────
print("== vendored code stays out ==")
from tools.sync_code_pipeline import scan_codebase  # noqa: E402

vend = tempfile.mkdtemp()


def plant(rel, text):
    path = os.path.join(vend, *rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:      # cp1252 คือค่า default บนเครื่องนี้
        fh.write(text)


plant((".pio", "libdeps", "RadioLib", "src", "RadioLib.h"), "#define RADIOLIB_VERSION 6\n")
plant(("src", "main.cpp"), "void setup() { begin(); }\n")
plant(("platformio.ini",), "[env:heltec_wifi_lora_32_V3]\nboard = heltec_wifi_lora_32_V3\n"
                           "lib_deps =\n    jgromes/RadioLib @ ^6.6.0\n")
plant(("old-docs", "design.md"), "# ยุคออกแบบ\n\nเนื้อหาเก่า\n")
scanned = {n["name"] for n in scan_codebase(vend, "ZZEVAL-1")}
check("our own firmware file is scanned", "setup" in scanned)
check("PlatformIO libdeps (someone else's library) is NOT",
      "RADIOLIB_VERSION" not in scanned)
check("platformio.ini is one node per section, carrying board + lib_deps",
      any(n["name"].endswith("[env:heltec_wifi_lora_32_V3]")
          and "RadioLib" in n["code_snippet"] and n["type"] == "config"
          for n in scan_codebase(vend, "ZZEVAL-1")))

# ── กันโฟลเดอร์เฉพาะรีโป (MVPitch: mvpitch-docs/ ติดป้าย ARCHIVED แล้ว) ──────
print("== per-repo exclusions ==")
narrowed = {n["name"] for n in scan_codebase(vend, "ZZEVAL-1", extra_excludes=["old-docs"])}
check("named folder drops out", "ยุคออกแบบ" not in narrowed)
check("...while the rest of the repo still comes in", "setup" in narrowed)
check("extra_excludes ADDS to the defaults, never replaces them",
      "RADIOLIB_VERSION" not in narrowed)

# ── grammar จริงเป็นทางหลัก regex เป็นทางถอย ────────────────────────────────
# ทุกเช็คข้างบนวิ่งผ่าน parse_file ซึ่งเลือก tree-sitter ก่อน — แปลว่าบั๊กแปดตัวของ 25 ส.ค.
# ถูกทดสอบกับ parser ตัวใหม่ทั้งหมดแล้ว ส่วนนี้ยืนยันว่ามันเป็นตัวที่ทำงานอยู่จริง
print("== tree-sitter เป็นทางหลัก ==")
from tools import ast_extract  # noqa: E402

check("tree-sitter พร้อมใช้ในเครื่องนี้", ast_extract.is_available())
check("นามสกุลที่ส่งเข้า grammar จริง ครอบ ts/tsx/js/c/cpp",
      {".ts", ".tsx", ".js", ".c", ".cpp"} <= set(ast_extract._LANG_BY_SUFFIX))
check("Python ไม่ถูกส่งเข้า tree-sitter (ast ของภาษาเองแม่นกว่า)",
      ".py" not in ast_extract._LANG_BY_SUFFIX)
check("SQL ก็ไม่ถูกส่ง (วัดแล้ว sqlglot แพ้ regex บน Supabase)",
      ".sql" not in ast_extract._LANG_BY_SUFFIX)

CLASSY = """\
export class Tracker {
  /** เริ่มจับตำแหน่ง */
  start(matchId: string) {
    if (!matchId) { return null; }
    return this.supabase.from("matches").eq("id", matchId);
  }
}
"""
p = write_tmp(".ts", CLASSY)
cls = {n["name"]: n for n in parse_file(p, "ZZEVAL-1")}
check("class becomes a node listing its methods",
      cls.get("Tracker", {}).get("type") == "class"
      and "start" in cls.get("Tracker", {}).get("calls", []))
check("its method is its own node, tagged with the owning class",
      cls.get("start", {}).get("parent_class") == "Tracker")
check("the method's JSDoc is kept", "เริ่มจับ" in cls.get("start", {}).get("docstring", ""))
check("calls come from real call sites — method names included, `if` never",
      "from" in cls.get("start", {}).get("calls", [])
      and "if" not in cls.get("start", {}).get("calls", []))
os.unlink(p)

p = write_tmp(".ts", "export function ok() { return 1; }\n")
check("a fallback to regex still parses when tree-sitter is unavailable",
      [n["name"] for n in parse_js_file(p, "ZZEVAL-1")] == ["ok"])
check("...and extract() reports None for a language it does not own, so the caller falls back",
      ast_extract.extract("nothing.rb", "ZZEVAL-1") is None)
os.unlink(p)

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")


# ── ไฟล์ที่ประกาศว่ารองรับ แต่ไม่มีตัวแยกรับไว้ ต้องดัง (21 ต.ค. 2026) ──────────
# .gd อยู่ใน _AST_SUFFIXES แต่ไม่มีสาขา regex รองรับเหมือนภาษาอื่น วันไหน tree-sitter ใช้ไม่ได้
# ไฟล์ Godot ทุกไฟล์จะคืน [] เงียบๆ แล้ว sync รายงานว่าสำเร็จ — วัดแล้ว 10 โหนด -> 0 โหนด
print("\n== นามสกุลที่รองรับแต่ไม่มีตัวแยก ต้องไม่เงียบ ==")
import logging as _lg  # noqa: E402
from tools import ast_extract as _ax  # noqa: E402
from tools.sync_code_pipeline import SUPPORTED_EXTENSIONS, _AST_SUFFIXES  # noqa: E402

_gd = write_tmp(".gd", "extends Node\n\nfunc _ready() -> void:\n\tprint(\"hi\")\n")
_got = parse_file(_gd, "ZZEVAL-1")
check(".gd อ่านได้ปกติเมื่อ tree-sitter พร้อม", len(_got) > 0)

class _Catch(_lg.Handler):
    def __init__(self):
        super().__init__(); self.msgs = []
    def emit(self, r):
        self.msgs.append(r.getMessage())

_h = _Catch(); _h.setLevel(_lg.ERROR)
_root = _lg.getLogger(); _root.addHandler(_h)
_orig = _ax.extract
try:
    _ax.extract = lambda *a, **k: None          # จำลอง tree-sitter ใช้ไม่ได้
    _silent = parse_file(_gd, "ZZEVAL-1")
    check(".gd ไม่มี tree-sitter -> ยังคืน [] (ยังไม่มี regex fallback — รู้ตัว)", _silent == [])
    check("...แต่ต้อง log ระดับ ERROR ไม่ใช่เงียบ",
          any("SUPPORTED_EXTENSIONS" in m for m in _h.msgs))
    check("...และบอกเหตุผลว่าเป็นเพราะ tree-sitter ไม่มีทางถอย",
          any("tree-sitter" in m for m in _h.msgs))
finally:
    _ax.extract = _orig
    _root.removeHandler(_h)
    os.unlink(_gd)

check("นามสกุลที่ไม่ได้ประกาศรองรับ ต้องเงียบตามเดิม (ไม่ใช่ error)",
      parse_file(write_tmp(".zzz", "whatever"), "ZZEVAL-1") == [])

check(".cjs ถูกประกาศว่ารองรับแล้ว (Hephaestus นับเป็นซอร์สมาตลอด)",
      ".cjs" in SUPPORTED_EXTENSIONS and ".cjs" in _AST_SUFFIXES)
