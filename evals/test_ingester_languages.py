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
ts_path = write_tmp(".ts", "export function hello(): void {}\n")
msg = run_code_file_sync(ts_path, "ZZEVAL-999")  # epic never consulted for this answer
check("unsupported extension names itself, not 'skipped'",
      "ยังไม่รองรับ" in msg and ".ts" in msg and "Skipped" not in msg)
check("unsupported answer lists what IS supported",
      all(ext in msg for ext in sorted(SUPPORTED_EXTENSIONS)))
os.unlink(ts_path)

check("supported set is exactly py/js/mjs/md",
      SUPPORTED_EXTENSIONS == {".py", ".js", ".mjs", ".md"})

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

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
