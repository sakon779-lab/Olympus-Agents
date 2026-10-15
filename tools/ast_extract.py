# -*- coding: utf-8 -*-
"""แยกโครงสร้างโค้ดด้วย grammar จริง (tree-sitter) แทนการเดาด้วย regex + นับปีกกาเอง

ทำไมต้องเปลี่ยน (25 ส.ค. 2026): วันเดียวเจอบั๊กแปดตัวในตัวแยกแบบ regex ของ MVPitch และ
**ทุกตัวมาจากรากเดียวกัน** — เดาโครงสร้างจากรูปร่างข้อความ แล้วหาขอบเขต body ด้วยการนับปีกกาเอง

    1. `): Promise<{ error?: string }> {`      ปีกกาของ *ชนิดข้อมูล* ถูกนับเป็น body
    2. `function C({ a, b }: Props) {`          ปีกกาของ *พารามิเตอร์* ถูกนับเป็น body
    3. `function pick<T>(`                      generic คั่นชื่อกับวงเล็บ → ไม่เกิดโหนดเลย
    4. `return function named(`                 ไม่ได้ขึ้นต้นบรรทัด → ไม่เกิดโหนดเลย
    5. `=> ({`                                  arrow ที่คืน object literal
    6. `=> [\n ... \n];`                        expression หลายบรรทัดถูกตัดที่บรรทัดแรก
    7. body ยาวเกิน 20,000 ตัวอักษร             ตัวจับปีกกายอมแพ้กลางคัน
    8. ชื่อซ้ำในไฟล์เดียว                        dedup ด้วยชื่อทิ้งตัวหลังเงียบๆ

ไม่มีข้อไหนเกิดได้กับ parser ที่อ่านไวยากรณ์จริง เพราะขอบเขตของ node มาจากตัว grammar
ไม่ใช่จากการนับตัวอักษร — และ "ตัวถัดไป" ที่เรายังไม่รู้จักก็จะไม่เกิดเช่นกัน

ขอบเขตของโมดูลนี้: TS/TSX/JS + C/C++ + GDScript เท่านั้น
  - Python ใช้ ast ของภาษาเองอยู่แล้ว (ถูกต้องมาตั้งแต่ต้น ไม่มีเหตุให้เปลี่ยน)
  - SQL วัดแล้วว่า sqlglot แพ้: 192 statement ของ Supabase ตกเป็น Command รวมทั้ง
    CREATE POLICY (78 ตัว) และ ENABLE ROW LEVEL SECURITY — regex เดิมจับได้ครบกว่า
  - Markdown/INI ตัดตามหัวข้อ/section ไม่ใช่ปัญหาไวยากรณ์

fail-open: ถ้า tree-sitter โหลดไม่ได้ (เครื่องที่ยังไม่ได้ลง) ผู้เรียกจะถอยไปใช้ตัวแยกเดิม
"""
import logging
import re
from pathlib import Path

logger = logging.getLogger("AstExtract")

_PARSERS = {}
_AVAILABLE = None

_LANG_BY_SUFFIX = {
    ".ts": "typescript", ".tsx": "tsx",
    ".js": "javascript", ".jsx": "tsx", ".mjs": "javascript",
    ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".hpp": "cpp", ".ino": "cpp",
    ".gd": "gdscript",
}


def is_available() -> bool:
    """tree-sitter พร้อมใช้หรือไม่ — เช็คครั้งเดียวแล้วจำไว้"""
    global _AVAILABLE
    if _AVAILABLE is None:
        try:
            from tree_sitter_language_pack import get_parser  # noqa: F401
            _AVAILABLE = True
        except Exception as e:                                # noqa: BLE001
            logger.warning(f"tree-sitter ใช้ไม่ได้ ({e}) — ถอยไปใช้ตัวแยกแบบ regex")
            _AVAILABLE = False
    return _AVAILABLE


def _parser(lang: str):
    if lang not in _PARSERS:
        from tree_sitter_language_pack import get_parser
        _PARSERS[lang] = get_parser(lang)
    return _PARSERS[lang]


def language_for(file_path) -> str:
    return _LANG_BY_SUFFIX.get(Path(file_path).suffix.lower(), "")


# ── helper ที่ใช้ร่วมกันทั้งสองภาษา ──────────────────────────────────────────
def _text(node) -> str:
    return node.text.decode("utf-8", "replace")


def _named_field(node, field: str) -> str:
    child = node.child_by_field_name(field)
    return _text(child) if child is not None else ""


_COMMENT_CLEAN = re.compile(r"^\s*(?:/\*+|\*+/|\*|//|#)\s?", re.MULTILINE)


def _doc_above(node) -> str:
    """คอมเมนต์ที่นั่งติดเหนือประกาศ = เหตุผลของมัน (JSDoc, // block, /* */)

    เดินขึ้นไปทาง prev_sibling เก็บ comment ที่ติดกันจริง (ห่างไม่เกินหนึ่งบรรทัดว่าง)
    ถ้าตัวเองไม่มี ลองดูพ่อ — `export function f` มี comment อยู่เหนือ export ไม่ใช่เหนือ function
    """
    for target in (node, node.parent):
        if target is None:
            continue
        blocks, cur, last_line = [], target.prev_sibling, target.start_point[0]
        while cur is not None and cur.type == "comment":
            if last_line - cur.end_point[0] > 1:
                break
            # คอมเมนต์ที่ขึ้นบรรทัดเดียวกับที่ประกาศก่อนหน้าจบ = เหตุผลของ *ตัวนั้น*
            # ไม่ใช่หัวเรื่องของเรา — `const A = 1;  // เหตุผลของ A` แล้วบรรทัดถัดมาเป็น const B
            prev = cur.prev_sibling
            if prev is not None and prev.end_point[0] == cur.start_point[0]:
                break
            blocks.append(_text(cur))
            last_line = cur.start_point[0]
            cur = cur.prev_sibling
        if blocks:
            joined = "\n".join(reversed(blocks))
            return _COMMENT_CLEAN.sub("", joined).strip()
    return ""


def _trailing_comment_on(node) -> str:
    """คอมเมนต์ท้ายบรรทัดเดียวกัน — ที่อยู่ของเหตุผลของ #define และ const"""
    cur = node.next_sibling
    if cur is not None and cur.type == "comment" and cur.start_point[0] == node.end_point[0]:
        return _COMMENT_CLEAN.sub("", _text(cur)).strip()
    return ""


def _walk(node):
    yield node
    for child in node.children:
        yield from _walk(child)


def _file_header(root) -> str:
    """คอมเมนต์หัวไฟล์ที่ตอบว่า "ไฟล์นี้มีอยู่ทำไม" (SCRUM-39/50)

    นับเฉพาะบล็อกที่ *ลอย* อยู่ — มีบรรทัดว่างคั่นก่อนประกาศตัวแรก ถ้ามันติดกับประกาศตัวแรก
    แปลว่ามันคือ docstring ของตัวนั้น ไม่ใช่ของไฟล์ (เคส JSDoc ที่ SCRUM-39 พิสูจน์ไว้)
    """
    blocks, idx = [], 0
    kids = root.children
    while idx < len(kids) and kids[idx].type == "comment":
        blocks.append(kids[idx])
        idx += 1
    if not blocks or idx >= len(kids):
        return ""
    if kids[idx].start_point[0] - blocks[-1].end_point[0] <= 1:
        return ""                       # ติดกับประกาศตัวแรก = docstring ของตัวนั้น
    return _COMMENT_CLEAN.sub("", "\n".join(_text(b) for b in blocks)).strip()


_CALL_TYPES = {"call_expression"}


def _calls_in(node, own_name: str) -> list:
    """ชื่อที่ถูก "เรียก" ภายในโหนดนี้ — เอาจาก call_expression ตัวจริง ไม่ใช่ regex หา `(`"""
    out = []
    for n in _walk(node):
        if n.type in _CALL_TYPES:
            fn = n.child_by_field_name("function")
            if fn is None:
                continue
            if fn.type == "identifier":
                out.append(_text(fn))
            elif fn.type in ("member_expression", "field_expression"):
                prop = fn.child_by_field_name("property") or fn.child_by_field_name("field")
                if prop is not None:
                    out.append(_text(prop))
    return sorted({c for c in out if c and c != own_name})


# หน้าเพจของ Next.js ยาวเกิน 8,000 ตัวอักษรได้จริง (GroupDetailPage) — ตัดที่ 8k แล้วโหนดจะ
# มีปีกกาไม่ครบและช่วงบรรทัดสั้นกว่าของจริง ซึ่งคือ "เข้าครบแต่ว่างเปล่า" ที่เราเพิ่งไล่ปิดไป
MAX_SNIPPET = 60000


def _node(kind, name, node, file_path, epic_key, docstring="", calls=None,
          parent_class="", snippet=None, **extra):
    body = (snippet if snippet is not None else _text(node))[:MAX_SNIPPET]
    row = {
        "type": kind,
        "name": name[:120],
        "file_path": str(Path(file_path).resolve()),
        "epic_key": epic_key,
        "parent_class": parent_class,
        "docstring": docstring,
        "code_snippet": body,
        "calls": calls or [],
        "lineno": node.start_point[0] + 1,
        "end_lineno": node.start_point[0] + 1 + body.count("\n"),
    }
    row.update(extra)
    return row


# ── TypeScript / JavaScript ─────────────────────────────────────────────────
_TS_TYPE_KINDS = {
    "interface_declaration": "interface",
    "type_alias_declaration": "type",
    "enum_declaration": "enum",
}
_FUNC_VALUES = {"arrow_function", "function_expression", "function"}
_UPPER = re.compile(r"^[A-Z][A-Z0-9_]*$")


def _at_module_level(declarator) -> bool:
    """ประกาศนี้อยู่ระดับไฟล์หรือไม่ — `export const X` มี export_statement คั่นอยู่หนึ่งชั้น"""
    cur = declarator.parent
    for _ in range(3):
        if cur is None:
            return False
        if cur.type == "program":
            return True
        if cur.type in ("lexical_declaration", "variable_declaration", "export_statement"):
            cur = cur.parent
            continue
        return False
    return False


def extract_ts(source: str, file_path, epic_key: str, lang: str) -> list:
    tree = _parser(lang).parse(source.encode("utf-8"))
    root = tree.root_node
    out, claimed = [], set()

    def claim(node) -> bool:
        """โหนดหนึ่งตัวถูกเก็บครั้งเดียว — กันกรณีเดินเจอทั้งจากตัวมันเองและจากตัวห่อ"""
        key = (node.start_byte, node.end_byte)
        if key in claimed:
            return False
        claimed.add(key)
        return True

    for n in _walk(root):
        # ฟังก์ชันประกาศตรงๆ + generator + ฟังก์ชันมีชื่อที่ถูก return ออกมา
        if n.type in ("function_declaration", "generator_function_declaration",
                      "function_expression"):
            name = _named_field(n, "name")
            if not name or not claim(n):
                continue
            out.append(_node("function", name, n, file_path, epic_key,
                             _doc_above(n), _calls_in(n, name)))

        # const/let/var: เป็นฟังก์ชันถ้าค่าเป็น arrow/function มิฉะนั้นอาจเป็นค่าคงที่
        elif n.type == "variable_declarator":
            name_node = n.child_by_field_name("name")
            value = n.child_by_field_name("value")
            if name_node is None or name_node.type != "identifier":
                continue
            name = _text(name_node)
            # เก็บทั้ง statement ถ้ามีตัวเดียว: snippet จะได้มี `const` นำและ `;` ปิด
            # ไม่งั้น `onPointerUp = () => setDragIdx(null)` จะดูเหมือนของที่ถูกตัดกลาง
            stmt = n.parent
            whole = (stmt if stmt is not None
                     and stmt.type in ("lexical_declaration", "variable_declaration")
                     and sum(1 for c in stmt.children if c.type == "variable_declarator") == 1
                     else n)
            if value is not None and value.type in _FUNC_VALUES:
                if not claim(whole):
                    continue
                claimed.add((value.start_byte, value.end_byte))   # กันเก็บซ้ำจากตัว value
                out.append(_node("function", name, whole, file_path, epic_key,
                                 _doc_above(n) or _doc_above(n.parent),
                                 _calls_in(n, name)))
            elif _UPPER.match(name) and value is not None and _at_module_level(n):
                # ค่าคงที่ระดับโมดูลเท่านั้น — UPPER_CASE ในสโคปย่อยไม่ใช่ค่าคงที่ของระบบ
                if not claim(whole):
                    continue
                outer = whole.parent if whole.parent is not None \
                    and whole.parent.type == "export_statement" else whole
                out.append(_node("constant", name, whole, file_path, epic_key,
                                 _trailing_comment_on(outer) or _doc_above(outer),
                                 value=_text(value)[:500],
                                 snippet=_text(whole)[:500]))

        elif n.type == "class_declaration":
            name = _named_field(n, "name")
            if name and claim(n):
                methods = [_named_field(m, "name") for m in _walk(n)
                           if m.type == "method_definition"]
                out.append(_node("class", name, n, file_path, epic_key,
                                 _doc_above(n), sorted({m for m in methods if m})))

        elif n.type == "method_definition":
            name = _named_field(n, "name")
            owner = n
            while owner is not None and owner.type != "class_declaration":
                owner = owner.parent
            if name and claim(n):
                out.append(_node("function", name, n, file_path, epic_key, _doc_above(n),
                                 _calls_in(n, name),
                                 parent_class=_named_field(owner, "name") if owner else ""))

        elif n.type in _TS_TYPE_KINDS:
            name = _named_field(n, "name")
            if name and claim(n):
                out.append(_node(_TS_TYPE_KINDS[n.type], name, n, file_path, epic_key,
                                 _doc_above(n)))

    module_doc = _file_header(root)
    if module_doc:
        out.append({
            "type": "module",
            "name": Path(file_path).name,
            "file_path": str(Path(file_path).resolve()),
            "epic_key": epic_key,
            "parent_class": "",
            "docstring": module_doc,
            "code_snippet": module_doc[:2000],
            "calls": [],
            "lineno": 1,
            "end_lineno": 1,
        })

    imports = [n for n in root.children if n.type == "import_statement"]
    if imports:
        modules, symbols = [], []
        for imp in imports:
            src_node = imp.child_by_field_name("source")
            if src_node is not None:
                modules.append(_text(src_node).strip("'\""))
            for spec in _walk(imp):
                if spec.type in ("identifier", "import_specifier"):
                    ident = spec.child_by_field_name("name") if spec.type == "import_specifier" \
                        else spec
                    if ident is not None:
                        symbols.append(_text(ident))
        first, last = imports[0], imports[-1]
        block = source.encode("utf-8")[first.start_byte:last.end_byte].decode("utf-8", "replace")
        out.append({
            "type": "imports",
            "name": f"{Path(file_path).name} imports",
            "file_path": str(Path(file_path).resolve()),
            "epic_key": epic_key,
            "parent_class": "",
            "docstring": "ดึงมาจาก: " + ", ".join(dict.fromkeys(modules)),
            "code_snippet": block[:4000],
            "calls": sorted(dict.fromkeys(symbols)),
            "lineno": first.start_point[0] + 1,
            "end_lineno": last.end_point[0] + 1,
        })
    return out


# ── C / C++ ─────────────────────────────────────────────────────────────────
_CPP_TYPE_KINDS = {
    "struct_specifier": "struct", "union_specifier": "union",
    "enum_specifier": "enum", "class_specifier": "class",
}


_MACRO_COMMENT = re.compile(r"\s*(?://\s*(?P<line>.*)$|/\*\s*(?P<block>.*?)\s*\*/\s*$)", re.DOTALL)


def _split_macro_comment(raw: str) -> tuple:
    """`0x12  // assign anchor its TDMA slot` -> ("0x12", "assign anchor its TDMA slot")"""
    m = _MACRO_COMMENT.search(raw)
    if not m:
        return raw, ""
    return raw[:m.start()].strip(), (m.group("line") or m.group("block") or "").strip()


def _declarator_name(node) -> str:
    """ลอกเปลือก pointer/reference/array ออกจนเจอชื่อจริงของ declarator"""
    cur = node
    for _ in range(8):
        if cur is None:
            return ""
        if cur.type == "identifier":
            return _text(cur)
        if cur.type in ("function_declarator", "pointer_declarator", "reference_declarator",
                        "array_declarator", "parenthesized_declarator", "init_declarator"):
            cur = cur.child_by_field_name("declarator")
            continue
        if cur.type in ("field_identifier", "type_identifier", "qualified_identifier"):
            return _text(cur)
        return ""
    return ""


def extract_cpp(source: str, file_path, epic_key: str, lang: str) -> list:
    tree = _parser(lang).parse(source.encode("utf-8"))
    root = tree.root_node
    out, seen = [], set()

    for n in _walk(root):
        if n.type == "function_definition":
            name = _declarator_name(n.child_by_field_name("declarator"))
            if not name or name in seen:
                continue
            seen.add(name)
            out.append(_node("function", name, n, file_path, epic_key,
                             _doc_above(n), _calls_in(n, name)))

        elif n.type in _CPP_TYPE_KINDS:
            name = _named_field(n, "name")
            owner = n.parent
            # `typedef struct { ... } PktAnchorPair;` — ชื่ออยู่ที่ declarator ของ typedef
            if not name and owner is not None and owner.type == "type_definition":
                name = _declarator_name(owner.child_by_field_name("declarator"))
                n = owner
            if not name or name in seen or n.child_by_field_name("body") is None \
                    and n.type != "type_definition":
                continue
            seen.add(name)
            out.append(_node(_CPP_TYPE_KINDS.get(n.type, "struct"), name, n, file_path,
                             epic_key, _doc_above(n)))

        elif n.type == "preproc_def":
            name = _named_field(n, "name")
            value_node = n.child_by_field_name("value")
            raw = _text(value_node).strip() if value_node is not None else ""
            # grammar ของ C ให้ค่าเป็น preproc_arg ซึ่งกลืนคอมเมนต์ท้ายบรรทัดมาด้วย
            # `#define CMD_ANCHOR_PAIR 0x12  // assign anchor its TDMA slot`
            # ต้องผ่าออกเอง ไม่งั้นค่าคงที่จะมีค่าเป็นข้อความปนคอมเมนต์ และเหตุผลจะหายไป
            value, inline_doc = _split_macro_comment(raw)
            if not name or name in seen or not value:      # include guard ไม่มีค่า ไม่ใช่ค่าคงที่
                continue
            seen.add(name)
            out.append(_node("constant", name, n, file_path, epic_key,
                             inline_doc or _trailing_comment_on(n) or _doc_above(n),
                             value=value[:500], snippet=_text(n)[:500]))

    includes = [n for n in root.children if n.type == "preproc_include"]
    if includes:
        mods = []
        for inc in includes:
            path_node = inc.child_by_field_name("path")
            if path_node is not None:
                mods.append(_text(path_node).strip('"<>'))
        block = source.encode("utf-8")[includes[0].start_byte:includes[-1].end_byte]
        out.append({
            "type": "imports",
            "name": f"{Path(file_path).name} includes",
            "file_path": str(Path(file_path).resolve()),
            "epic_key": epic_key,
            "parent_class": "",
            "docstring": "ดึงมาจาก: " + ", ".join(dict.fromkeys(mods)),
            "code_snippet": block.decode("utf-8", "replace")[:4000],
            "calls": [],
            "lineno": includes[0].start_point[0] + 1,
            "end_lineno": includes[-1].end_point[0] + 1,
        })
    return out


# ── GDScript (Godot) ─────────────────────────────────────────────────────────
# SOB2 (15 ต.ค. 2026): เกม Godot — ไม่มีตัวแยกเดิมให้ถอย ถ้า tree-sitter ไม่พร้อม .gd ก็แค่ไม่เข้ากราฟ
_GD_DOC = re.compile(r"^\s*#+\s?", re.MULTILINE)   # `## doc` ของ Godot — _COMMENT_CLEAN ลอกออกแค่ `#` เดียว


def _gd_doc(node) -> str:
    return _GD_DOC.sub("", _doc_above(node)).strip()


def _gd_calls_in(node, own_name: str) -> list:
    """`f()` เป็น call, `obj.f()` เป็น attribute_call — ชื่ออยู่ที่ identifier ตัวแรกของทั้งคู่"""
    out = []
    for n in _walk(node):
        if n.type in ("call", "attribute_call") and n.children and n.children[0].type == "identifier":
            out.append(_text(n.children[0]))
    return sorted({c for c in out if c and c not in (own_name, "super")})


def _gd_owner_class(node) -> str:
    cur = node.parent
    while cur is not None:
        if cur.type == "class_definition":
            return _named_field(cur, "name")
        cur = cur.parent
    return ""


def extract_gd(source: str, file_path, epic_key: str, lang: str = "gdscript") -> list:
    root = _parser(lang).parse(source.encode("utf-8")).root_node
    out, seen = [], set()
    script_class = next((_named_field(n, "name") for n in root.children
                         if n.type == "class_name_statement"), "")
    if script_class:
        # ทั้งไฟล์คือคลาส (`class_name X`) — โหนดคลาสถือหัวไฟล์ไว้ ไม่ใช่ทั้งไฟล์ซ้ำอีกรอบ
        out.append(_node("class", script_class, root, file_path, epic_key,
                         _GD_DOC.sub("", _file_header(root)).strip(),
                         snippet="\n".join(source.splitlines()[:40])))
        seen.add(script_class)

    for n in _walk(root):
        if n.type == "function_definition":
            name = _named_field(n, "name")
            owner = _gd_owner_class(n) or script_class
            key = f"{owner}.{name}"
            if not name or key in seen:
                continue
            seen.add(key)
            out.append(_node("function", name, n, file_path, epic_key, _gd_doc(n),
                             _gd_calls_in(n, name), parent_class=owner))

        elif n.type in ("class_definition", "enum_definition"):
            name = _named_field(n, "name")
            if not name or name in seen:
                continue
            seen.add(name)
            out.append(_node("class" if n.type == "class_definition" else "enum", name, n,
                             file_path, epic_key, _gd_doc(n)))

        elif n.type == "const_statement" and n.parent is not None and n.parent.type == "source":
            name = _named_field(n, "name")
            value = _named_field(n, "value").strip()
            if not name or name in seen or not value or not _UPPER.match(name):
                continue
            seen.add(name)
            doc = _GD_DOC.sub("", _trailing_comment_on(n)).strip() or _gd_doc(n)
            out.append(_node("constant", name, n, file_path, epic_key, doc,
                             value=value[:500], snippet=_text(n)[:500]))
    return out


def extract(file_path, epic_key: str):
    """คืน list ของโหนดในรูปแบบเดียวกับตัวแยกเดิม หรือ None ถ้าภาษานี้ไม่ได้อยู่ในขอบเขต"""
    lang = language_for(file_path)
    if not lang or not is_available():
        return None
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            source = f.read()
    except Exception as e:                                    # noqa: BLE001
        logger.warning(f"⚠️ ข้ามไฟล์ {file_path} อ่านไม่ได้: {e}")
        return []
    try:
        if lang in ("c", "cpp"):
            return extract_cpp(source, file_path, epic_key, lang)
        if lang == "gdscript":
            return extract_gd(source, file_path, epic_key, lang)
        return extract_ts(source, file_path, epic_key, lang)
    except Exception as e:                                    # noqa: BLE001
        logger.warning(f"⚠️ tree-sitter แยก {file_path} ไม่สำเร็จ ({e}) — ถอยไปใช้ regex")
        return None
