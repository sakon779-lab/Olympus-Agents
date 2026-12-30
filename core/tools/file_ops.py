import os
import re
from core.ticket_key import TICKET_KEY
import sys
import time
import logging
from core.config import settings

# Setup Logger
logger = logging.getLogger("FileOps")


def _get_safe_path(file_path: str) -> str:
    """
    Ensure path is within AGENT_WORKSPACE
    """
    # 1. ดึงค่า Workspace ปัจจุบัน (ซึ่งเปลี่ยนไปตาม Agent Identity)
    base_dir = settings.AGENT_WORKSPACE

    # 2. แปลงเป็น Absolute Path เพื่อความชัวร์
    safe_base = os.path.abspath(base_dir)
    full_path = os.path.abspath(os.path.join(base_dir, file_path))

    # 3. Debug Print (จะโชว์ใน Console)
    # print(f"[DEBUG] FileOps Target: {full_path} (Base: {safe_base})")

    # 4. Security Check: ป้องกันการเขียนไฟล์นอก Workspace
    if not full_path.startswith(safe_base):
        raise ValueError(f"❌ Access Denied: Path '{file_path}' attempts to escape sandbox ({safe_base}).")

    return full_path


def read_file(file_path: str) -> str:
    try:
        full_path = _get_safe_path(file_path)
    except Exception as e:
        return f"❌ Error reading file: {e}"
    # ⏳ POST-CHECKOUT VISIBILITY RETRY (Windows): a file just materialized by a `git checkout`
    # in a CHILD process (git_setup_workspace) can intermittently stat as MISSING in the parent
    # (agent) process for a brief window — directory-metadata sync / AV scan of freshly-written
    # files. A separate process sees it fine, but the agent reading right after setup got a false
    # "not found" — which repeatedly tripped Artemis's NO-CSV guard and blocked it on a CSV that
    # was actually present. Retry the existence+open probe briefly before declaring it absent.
    # A genuinely-missing file simply exhausts the (short) retries and still reports not-found.
    last_err = None
    for _ in range(10):
        try:
            if os.path.exists(full_path):
                with open(full_path, "r", encoding="utf-8") as f:
                    return f.read()
        except Exception as e:
            last_err = e
        time.sleep(0.3)
    if last_err is not None:
        return f"❌ Error reading file: {last_err}"
    return f"❌ Error: File not found at {full_path}"


def _python_write_guard(full_path: str, new_content: str, old_content, relocating=False) -> str:
    """Deterministic pre-write gate for .py files. Returns an error string (write must be refused)
    or None (write may proceed).

    (A) SYNTAX: reject content that doesn't parse — a broken file otherwise sits on disk until
        pytest fails 2-3 steps later (exit 4 collection error), burning a whole diagnose loop per
        mistake (PLRS-5 main.py, PLRS-13 integrations.py). Rejecting at write time turns that into
        immediate, precise feedback.
    (B) PRESERVATION: when overwriting a previously-VALID file, reject a write that silently DROPS
        existing top-level defs/classes/assignments or include_router lines — whole-file rewrites
        are how a new feature deletes an old one (the additive rule, machine-enforced). If the old
        file no longer parses, a full rewrite IS the fix — only check (A).
    """
    if not full_path.lower().endswith(".py"):
        return None
    import ast
    name = os.path.basename(full_path)
    try:
        new_tree = ast.parse(new_content)
        # `ast.parse` builds the tree but never runs the compiler's scope checks, so a stray
        # module-level `return`/`yield`/`await` sails straight through it. PLRS-82 left exactly
        # that behind while deleting a duplicated handler: `ast.parse` said OK, the guard let the
        # write land, and the module could not be imported at all. `compile()` runs the same
        # checks the interpreter will, so it is the honest gate.
        compile(new_content, name, "exec")
    except SyntaxError as e:
        bad_line = ""
        if e.lineno and new_content:
            lines = new_content.splitlines()
            if 0 < e.lineno <= len(lines):
                bad_line = f"\n    line {e.lineno}: {lines[e.lineno - 1].strip()[:120]}"
        return (f"❌ REJECTED — the new {name} does not compile: {e.msg} (line {e.lineno}).{bad_line}\n"
                f"The file was NOT changed. Fix the syntax and resend the FULL corrected file.")

    # (F) DUPLICATE TOP-LEVEL BINDINGS: appending a "second file" (fresh import block + a second
    #     `router = APIRouter()`) SHADOWS the earlier definitions — a module has ONE namespace, so
    #     the LAST `router` wins and include_router silently drops every earlier endpoint
    #     (PLRS-15's checkout append hid all of PLRS-14's checkin routes). Reject any name bound
    #     twice at top level; same-module re-imports are tolerated, same NAME from two different
    #     modules (`from src.models import Session` + `from sqlalchemy.orm import Session`) is not.
    seen_bind = {}
    dup_bind = set()
    bind_lines = {}          # name -> [line, line] so the message can point AT the two definitions
    def _direct_bindings(node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return [(node.name, "def", None)]
        if isinstance(node, ast.Assign):
            return [(t.id, "assign", None) for t in node.targets if isinstance(t, ast.Name)]
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            return [(node.target.id, "assign", None)]
        if isinstance(node, ast.ImportFrom):
            return [((a.asname or a.name), "import", node.module or "")
                    for a in node.names if a.name != "*"]
        if isinstance(node, ast.Import):
            return [((a.asname or a.name.split(".")[0]), "import", a.name) for a in node.names]
        return []

    def _branch_bindings(node):
        """Names a module-level if/try REBINDS. Branches are alternatives — only one runs — so a
        name bound in several branches of the SAME statement counts ONCE (`try: import ujson as
        json / except: import json` is correct code). What this catches is the other shape: a name
        already bound unconditionally and then quietly reassigned in a conditional block, which
        leaves the first definition dead while it still looks alive. SCRUM-37 shipped exactly that
        — three `engine =` in main.py, two of them inside `if …startswith("sqlite")` blocks, so
        this guard saw only one and gate 3 had to catch it downstream."""
        out = {}
        for branch in ([node.body, node.orelse] + ([node.finalbody] if isinstance(node, ast.Try) else [])
                       + [h.body for h in getattr(node, "handlers", [])]):
            for st in branch:
                for name, kind, src in _direct_bindings(st):
                    out.setdefault(name, (kind, src, getattr(st, "lineno", 0)))
        return [(n, k, s, ln) for n, (k, s, ln) in out.items()]

    for node in new_tree.body:
        bindings = _direct_bindings(node)
        # module-level if/try that rebinds a name is still a module-level binding
        conditional = _branch_bindings(node) if isinstance(node, (ast.If, ast.Try)) else []
        for bname, kind, src, ln in conditional:
            bind_lines.setdefault(bname, []).append(ln)
            prev = seen_bind.get(bname)
            if prev is None:
                seen_bind[bname] = (kind, src)
            elif not (kind == "import" and prev[0] == "import" and prev[1] == src):
                dup_bind.add(bname)
        for bname, kind, src in bindings:
            bind_lines.setdefault(bname, []).append(getattr(node, "lineno", 0))
            prev = seen_bind.get(bname)
            if prev is None:
                seen_bind[bname] = (kind, src)
            elif not (kind == "import" and prev[0] == "import" and prev[1] == src):
                dup_bind.add(bname)
    if dup_bind:
        # POINT AT BOTH DEFINITIONS. The advice used to be router-specific ("append your new
        # endpoint on the existing router"), which is nonsense when the duplicate is a Pydantic
        # model in schemas.py — the agent re-sent the same append eight times because the fix it
        # was handed did not describe its situation (PLRS-22: StaffSessionResponse). Naming the
        # LINES makes the required edit unambiguous whatever the file is.
        where = "; ".join(f"`{n}` at line(s) {', '.join(str(x) for x in bind_lines.get(n, []))}"
                          for n in sorted(dup_bind))
        advice = ("Fix: the name is ALREADY in this file. If you meant to CHANGE that definition, "
                  "replace the existing lines in place — do not append a second copy. If this is a "
                  "genuinely different thing, give it its own name. If you need the value to depend "
                  "on a condition (e.g. a different engine under sqlite), do NOT add a base "
                  "definition plus a conditional override — write ONE if/else that assigns the name "
                  "exactly once, replacing the original line with edit_file.")
        if "router" in dup_bind:
            advice = ("Fix: append ONLY your NEW endpoint function(s), decorated on the EXISTING "
                      "router already in the file — a second `router = APIRouter(...)` "
                      "UNREGISTERS every endpoint on the first one.")
        return (f"❌ REJECTED — {name} would define {sorted(dup_bind)} MORE THAN ONCE at top level. "
                f"The file was NOT changed.\n"
                f"Duplicated: {where}\n"
                f"A module has ONE namespace: the LAST definition silently REPLACES the first, so "
                f"the earlier one is dead code that still looks alive.\n"
                f"{advice}\n"
                f"Do NOT repeat imports; if you truly need one new import, add it to the file's "
                f"existing import block with edit_file.")

    # (G) TEST-FILE DISCIPLINE: tests receive `client`/`db` as conftest FIXTURE PARAMETERS —
    #     building a TestClient or touching dependency_overrides inside a test file re-creates
    #     the test_owners landmine (a private empty-engine override left registered forever
    #     poisoned every suite after it; PLRS-20 r1 reinvented it as client.dependency_overrides).
    #     conftest.py itself is the ONE legitimate home for both (and guard D already protects it).
    _norm = full_path.replace("\\", "/").lower()
    if ("/tests/" in _norm or name.startswith("test_")) and name != "conftest.py":
        # `dependency_overrides` leaks global state in ANY repo. `TestClient(` is only wrong where
        # conftest actually hands out a `client` fixture to use instead — on a repo whose conftest
        # provides nothing and whose merged tests all build their own client, banning it made
        # writing a test impossible (SCRUM-37 lost two rounds to that unwinnable rule).
        from core.repo_facts import conftest_fixtures
        # None = อ่าน conftest ไม่ได้ ⇒ ไม่รู้ว่ามี fixture ไหม; เลือกฝั่งปล่อยผ่าน (guard ที่
        # ปัดโดยไม่รู้จริงคือกำแพงที่ agent ชนะไม่ได้ ซึ่งคือบทเรียนของการ์ดใบนี้)
        _fixtures = conftest_fixtures(full_path) or set()
        _banned = ["dependency_overrides"] + (["TestClient("] if "client" in _fixtures else [])
        _banned_tokens = [t for t in _banned if t in new_content]
        if _banned_tokens:
            return (f"❌ REJECTED — {name} uses {_banned_tokens}, which test files must NEVER "
                    f"touch. The file was NOT changed.\n"
                    f"This repo's conftest.py PROVIDES the fixtures {sorted(_fixtures)} — write "
                    f"`def test_x(client, db):` and use them directly. Overriding dependencies or "
                    f"building your own TestClient inside a test file leaks global state into "
                    f"every other suite (the test_owners incident). Rewrite the tests on the "
                    f"conftest fixtures and resend the file.")

    # (B2) THE SAME ROUTE IN TWO FILES. SCRUM-37 shipped `/api/v1/users/{user_id}/loyalty` twice —
    #      once as @app.get in main.py and once on a router with a matching prefix — so FastAPI
    #      served whichever registered last and the other implementation was dead code that still
    #      looked alive. Guard B catches a name bound twice in ONE file; a route is the same hazard
    #      spread across files, and only gate 3 was catching it, after the work was already done.
    def _routes_in(tree, text):
        prefixes = {}          # router variable -> prefix
        for node in tree.body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                fn = node.value.func
                if (getattr(fn, "id", None) or getattr(fn, "attr", None)) == "APIRouter":
                    pre = next((kw.value.value for kw in node.value.keywords
                                if kw.arg == "prefix" and isinstance(kw.value, ast.Constant)), "")
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            prefixes[t.id] = pre
        found = set()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)):
                    continue
                method = dec.func.attr.lower()
                holder = getattr(dec.func.value, "id", "")
                if method not in ("get", "post", "put", "patch", "delete") or not dec.args:
                    continue
                arg = dec.args[0]
                if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
                    continue
                found.add((method, (prefixes.get(holder, "") + arg.value) or arg.value))
        return found

    ws_root_probe = os.path.dirname(full_path)
    if name.endswith(".py") and ws_root_probe:
        try:
            new_routes = _routes_in(new_tree, new_content)
        except Exception:
            new_routes = set()
        if new_routes:
            src_root = ws_root_probe
            while src_root and os.path.basename(src_root) != "src" and os.path.dirname(src_root) != src_root:
                src_root = os.path.dirname(src_root)
            clashes = []
            if os.path.isdir(src_root):
                for root, dirs, files in os.walk(src_root):
                    dirs[:] = [d for d in dirs if d != "__pycache__"]
                    for f in files:
                        other = os.path.join(root, f)
                        if not f.endswith(".py") or os.path.abspath(other) == os.path.abspath(full_path):
                            continue
                        try:
                            with open(other, encoding="utf-8") as fh:
                                other_routes = _routes_in(ast.parse(fh.read()), "")
                        except Exception:
                            continue
                        for m, p in sorted(new_routes & other_routes):
                            clashes.append(f"{m.upper()} {p} (already in {os.path.relpath(other, src_root)})")
            if clashes:
                return (f"❌ REJECTED — {name} registers route(s) that ANOTHER file already "
                        f"registers: {clashes}. The file was NOT changed.\n"
                        f"FastAPI keeps whichever is registered last, so the other implementation "
                        f"becomes dead code that still looks alive. Put the endpoint in ONE place: "
                        f"if the router module owns it, delete nothing here — just do not add a "
                        f"second copy; if this file owns it, remove it from the router module "
                        f"instead (move_functions).")

    # (C) PHANTOM LOCAL IMPORTS: importing a project module that doesn't exist (`src.schemas`,
    #     PLRS-13) passes every syntax check and detonates later as a pytest exit-4 collection
    #     error. Verify each `src.*` import against the workspace at write time.
    ws_root = os.path.dirname(full_path)
    while ws_root and not os.path.isdir(os.path.join(ws_root, "src")):
        parent = os.path.dirname(ws_root)
        if parent == ws_root:
            ws_root = None
            break
        ws_root = parent
    if ws_root:
        missing = set()
        for node in ast.walk(new_tree):
            mods = []
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module \
                    and node.module.split(".")[0] == "src":
                mods.append(node.module)
            elif isinstance(node, ast.Import):
                mods += [a.name for a in node.names if a.name.split(".")[0] == "src"]
            for mod in mods:
                p = os.path.join(ws_root, *mod.split("."))
                if not (os.path.isfile(p + ".py") or os.path.isdir(p)):
                    missing.add(mod)
        if missing:
            real = sorted(f[:-3] for f in os.listdir(os.path.join(ws_root, "src"))
                          if f.endswith(".py") and f != "__init__.py")
            return (f"❌ REJECTED — {name} imports module(s) that do NOT exist: {sorted(missing)}.\n"
                    f"The file was NOT changed. Real modules under src/: {real} (plus src/routers/*). "
                    f"Import from an EXISTING module — do not invent one.")

    # (D) UNDECLARED THIRD-PARTY IMPORT: a package that happens to sit in the dev venv passes
    #     pytest locally and then ModuleNotFoundErrors inside the QA image, which installs ONLY
    #     requirements.txt. PLRS-56 reached for `pytz` this way — green on the dev box, dead on
    #     deploy — and could not fix itself, because requirements.txt is an infra file the
    #     agent is forbidden to edit (guard J). So the import has to be refused at write time.
    #     Only third-party names are checked: stdlib and first-party `src.*` are always fine.
    if ws_root:
        req_path = os.path.join(ws_root, "requirements.txt")
        if os.path.isfile(req_path):
            with open(req_path, encoding="utf-8", errors="replace") as fh:
                declared = {re.split(r"[<>=!\[;\s]", ln.strip(), 1)[0].lower().replace("-", "_")
                            for ln in fh if ln.strip() and not ln.strip().startswith("#")}
            stdlib = getattr(sys, "stdlib_module_names", set())
            undeclared = set()
            for node in ast.walk(new_tree):
                roots = []
                if isinstance(node, ast.Import):
                    roots = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    roots = [node.module.split(".")[0]]
                for root in roots:
                    key = root.lower().replace("-", "_")
                    if root in ("src", "tests") or root in stdlib or key in declared:
                        continue
                    undeclared.add(root)
            if undeclared:
                return (f"❌ REJECTED — {name} imports {sorted(undeclared)}, which is NOT in "
                        f"requirements.txt. The QA image installs only what is declared there, so "
                        f"this passes pytest here and dies with ModuleNotFoundError on deploy — and "
                        f"you may not edit requirements.txt to fix it. The file was NOT changed.\n"
                        f"Use the standard library instead. For a FIXED-offset timezone that means "
                        f"`from datetime import timezone, timedelta` + "
                        f"`timezone(timedelta(hours=7))` — no tz database, works in every "
                        f"environment (zoneinfo needs one and raises ZoneInfoNotFoundError on a "
                        f"Windows box without tzdata). If a dependency is genuinely unavoidable, "
                        f"stop and task_complete saying which package and why.")

    # (E) ORM MODEL REUSE: every scaffold table already has a model class in src/models.py — an
    #     agent that can't find one INVENTS a new mapping (`ParkingSession` for the existing
    #     `Session`, PLRS-14) which either crashes SQLAlchemy (duplicate table) or forks the schema.
    #     A `class X(Base)` outside models.py, or a duplicate __tablename__ inside it, is rejected
    #     with the list of real models to reuse.
    def _base_classes(tree):
        out = []
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and any(
                    (getattr(b, "id", None) or getattr(b, "attr", None)) == "Base" for b in node.bases):
                out.append(node)
        return out

    if ws_root:
        models_path = os.path.join(ws_root, "src", "models.py")
        def _model_hint():
            try:
                with open(models_path, "r", encoding="utf-8") as mf:
                    mtree = ast.parse(mf.read())
                pairs = []
                for cls in _base_classes(mtree):
                    tbl = next((ast.literal_eval(st.value) for st in cls.body
                                if isinstance(st, ast.Assign)
                                and any(getattr(t, "id", None) == "__tablename__" for t in st.targets)), "?")
                    pairs.append(f"{cls.name} (table '{tbl}')")
                return pairs
            except Exception:
                return []

        if name != "models.py":
            # Only models this WRITE introduces are "invented". A legacy monolith (payment's
            # main.py carries User/Order inline) already contains models — rejecting on their
            # mere presence made EVERY write to that file impossible, additions included:
            # SCRUM-37 burned three rounds (8+27+8 guard rejections) appending one import line.
            # Pre-existing models pass; the additive rule still protects them from deletion.
            old_model_names = set()
            if old_content:
                try:
                    old_model_names = {c.name for c in _base_classes(ast.parse(old_content))}
                except SyntaxError:
                    pass
            invented = [c for c in _base_classes(new_tree) if c.name not in old_model_names]
            if invented:
                return (f"❌ REJECTED — {name} defines SQLAlchemy model(s) "
                        f"{[c.name for c in invented]} outside src/models.py.\nThe file was NOT "
                        f"changed. Models live ONLY in src/models.py, and the entity you need almost "
                        f"certainly exists already — REUSE one of: {_model_hint()}. Import it "
                        f"(e.g. `from src.models import Session`) instead of defining a new class. "
                        f"If you are RELOCATING a legacy inline model into src/models.py, use "
                        f"move_functions (it moves classes too) — never retype it.")
        else:
            tables = {}
            for cls in _base_classes(new_tree):
                for st in cls.body:
                    if isinstance(st, ast.Assign) and any(
                            getattr(t, "id", None) == "__tablename__" for t in st.targets):
                        try:
                            tbl = ast.literal_eval(st.value)
                        except Exception:
                            continue
                        if tbl in tables:
                            return (f"❌ REJECTED — models.py would map table '{tbl}' TWICE "
                                    f"({tables[tbl]} and {cls.name}). The file was NOT changed. "
                                    f"The table already has a model — REUSE {tables[tbl]}; do not "
                                    f"add a duplicate class.")
                        tables[tbl] = cls.name

    # (D) FIXTURE SHADOWING: a test file that redefines a conftest fixture (client, db, …) replaces
    #     it for EVERY test in that file — this silently broke all 10 existing PLRS-5 tests when a
    #     new `client` fixture (AsyncMock db) was appended. conftest's fixtures are taken as test
    #     PARAMETERS, never redefined.
    if os.path.basename(full_path) != "conftest.py":
        conftest_path = os.path.join(os.path.dirname(full_path), "conftest.py")
        if os.path.isfile(conftest_path):
            def fixture_names(tree):
                out = set()
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        for dec in node.decorator_list:
                            target = dec.func if isinstance(dec, ast.Call) else dec
                            attr = getattr(target, "attr", None) or getattr(target, "id", None)
                            if attr == "fixture":
                                out.add(node.name)
                return out
            try:
                with open(conftest_path, "r", encoding="utf-8") as cf:
                    conftest_fixtures = fixture_names(ast.parse(cf.read()))
            except (OSError, SyntaxError):
                conftest_fixtures = set()
            shadowed = conftest_fixtures & fixture_names(new_tree)
            if shadowed:
                return (f"❌ REJECTED — {name} redefines conftest fixture(s) {sorted(shadowed)}. "
                        f"That replaces them for EVERY test in this file and breaks the existing "
                        f"tests.\nThe file was NOT changed. conftest.py already provides "
                        f"{sorted(conftest_fixtures)} on the real in-memory engine — take them as "
                        f"test PARAMETERS (e.g. `def test_x(client, db):`) and DELETE your own "
                        f"fixture/mocks. Do not re-plumb the session or client.")

    if old_content is None:
        return None

    # PRESERVATION BASELINE = git HEAD, not the working tree. Protecting the on-disk file verbatim
    # trapped the agent with its own mistakes: junk it had just appended (a shadowing fixture, a
    # duplicate router) became "existing code" it was forbidden to remove, so it could never clean
    # up after itself. Only COMMITTED code deserves protection; uncommitted additions are the
    # agent's own workspace to revise. Fall back to the disk content when git is unavailable.
    if ws_root:
        try:
            import subprocess
            rel = os.path.relpath(full_path, ws_root).replace(os.sep, "/")
            res = subprocess.run(["git", "-C", ws_root, "show", f"HEAD:{rel}"],
                                 capture_output=True, text=True, encoding="utf-8", timeout=10)
            if res.returncode == 0:
                old_content = res.stdout
            else:
                return None  # not tracked in git → nothing committed to protect
        except Exception:
            pass  # git unavailable → keep disk content as baseline

    try:
        old_tree = ast.parse(old_content)
    except SyntaxError:
        return None  # old file already broken → allow the full rewrite that fixes it

    def top_symbols(tree):
        names = set()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        names.add(t.id)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names.add(node.target.id)
        return names

    lost = set() if relocating else (top_symbols(old_tree) - top_symbols(new_tree))
    router_re = re.compile(r"include_router\(\s*([A-Za-z_][\w.]*)")
    lost_routers = set() if relocating else (
        set(router_re.findall(old_content)) - set(router_re.findall(new_content)))
    if lost or lost_routers:
        parts = []
        if lost:
            parts.append(f"top-level defs/classes/assignments removed: {sorted(lost)}")
        if lost_routers:
            parts.append(f"include_router registrations removed: {sorted(lost_routers)}")
        return (f"❌ REJECTED — this write would DELETE existing code from {name}: "
                f"{'; '.join(parts)}.\nThe file was NOT changed. Changes must be ADDITIVE. "
                f"Do ONE of these instead:\n"
                f"  (a) EASIEST — call append_file with ONLY your NEW code (the new endpoint/function): "
                f"it adds at the end of the file and cannot delete anything.\n"
                f"  (b) call read_file first, then resend the FULL file = the existing code UNCHANGED "
                f"plus your addition.\n"
                f"Do NOT resend a partial file with write_file again — it will be rejected every time.")

    # (I) DELIVERED ERROR STRINGS ARE CONTRACT: every `detail="..."` in COMMITTED code is an exact
    #     string an earlier card's contract, CSV and robot suite assert on. Guard B can't see this
    #     class — the endpoint doesn't disappear, its message just gets "made consistent" with the
    #     new card's wording (PLRS-24's draft rewrote /availability's "Lot not found" from PLRS-8
    #     to its own 404 text; the delivered suite went red while the new card's tests were green).
    def detail_strings(tree):
        found = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "detail" and isinstance(kw.value, ast.Constant) \
                            and isinstance(kw.value.value, str) and len(kw.value.value) >= 8:
                        found.add(kw.value.value)
        return found
    lost_details = set() if relocating else {
        s for s in detail_strings(old_tree) if s not in new_content}
    # …unless THIS card's contract says the message is retired. A replacement card exists to
    # remove behaviour: PLRS-81 retires `overnight`, so "Overnight booking requires an end time
    # at or before the start time" MUST disappear — yet the guard, correctly protecting delivered
    # strings, refused the write eight times and ended the round. The escape hatch is explicit and
    # machine-checked, never a judgement call: the contract lists the exact strings it retires, so
    # removing one is a declared decision and removing anything else is still refused.
    lost_details -= set(_retired_messages())
    if lost_details:
        shown = "; ".join(repr(s)[:90] for s in sorted(lost_details)[:4])
        return (f"❌ REJECTED — this write CHANGES/REMOVES delivered error message(s) in {name}: "
                f"{shown}.\nThe file was NOT changed. Those exact strings are asserted by an EARLIER "
                f"card's merged tests (contract + CSV + robot) — rewording them for consistency "
                f"breaks the delivered regression suite. Keep every existing `detail=\"...\"` string "
                f"byte-identical; your NEW endpoint uses its OWN contract's message, even when the "
                f"two describe the same situation differently.\n"
                f"If your card is REPLACING one of these on purpose, it must say so: add the exact "
                f"string to `retired_messages` in the design contract — a removal has to be a "
                f"declared decision, not a side effect of a rewrite.")
    return None


def _retired_messages() -> list:
    """Strings the CURRENT ticket's contract declares it retires (empty when none/unknown)."""
    import json
    import os
    import re as _re
    try:
        from core.agent_context import get_issue_key
        issue_key = get_issue_key()
    except Exception:
        issue_key = None
    if not issue_key:
        # fall back to the branch name the runner created, e.g. feature/PLRS-81-hephaestus-...
        try:
            head = os.path.join(settings.AGENT_WORKSPACE, ".git", "HEAD")
            with open(head, encoding="utf-8") as f:
                match = _re.search(TICKET_KEY, f.read())
            issue_key = match.group(0) if match else None
        except Exception:
            issue_key = None
    if not issue_key:
        return []
    from core.contract_store import contract_path
    path = contract_path(issue_key)
    try:
        with open(path, encoding="utf-8") as f:
            declared = json.load(f).get("retired_messages") or []
    except Exception:
        return []
    return [s for s in declared if isinstance(s, str) and s]


def _find_test_design_csv(robot_full_path: str, ticket: str):
    """Best-effort: walk up from a .robot file looking for a sibling 'test_designs/<ticket>.csv' —
    the approved CSV lives in the QA repo root, the .robot file several dirs below it."""
    d = os.path.dirname(os.path.abspath(robot_full_path))
    for _ in range(6):
        candidate = os.path.join(d, "test_designs", f"{ticket}.csv")
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def _csv_case_ids(csv_path: str) -> set:
    """The set of CaseID values (first column) in an Athena test-design CSV."""
    import csv
    with open(csv_path, encoding="utf-8") as f:
        return {row["CaseID"].strip() for row in csv.DictReader(f)
                if row.get("CaseID", "").strip()}


def _robot_write_guard(full_path: str, new_content: str) -> str:
    """Deterministic pre-write gate for .robot TEST files: run `robot --dryrun` on the new content.
    Catches duplicate keyword definitions (e.g. importing common/keywords.robot on top of
    config.robot, which already provides it), calls to keywords that don't exist (an invented
    teardown helper), bad syntax and wrong argument counts — WITHOUT touching the QA stack.
    Each of these otherwise costs a full live round to discover (burned 3 rounds on PLRS-14).
    Returns an error string (write refused) or None (write may proceed)."""
    if not full_path.lower().endswith(".robot"):
        return None
    if "*** Test Cases ***" not in new_content:
        return None  # resource/keyword files have no tests — robot can't dry-run them standalone

    # BUSINESS-CALENDAR CHECK: `date_trunc('day'|'month', NOW())` truncates on the DATABASE clock,
    # which is Etc/UTC, while this project's business calendar is Asia/Bangkok (PLRS-56). The two
    # disagree for the first seven hours of every Thai day — and for a month anchor, for the first
    # seven hours of the 1st. Jenkins #29 went UNSTABLE at 05:06 on the 1st: PLRS-26 seeded JULY
    # reservations and asked for the AUGUST payout, six cases down, 159 others green. Invisible to
    # anyone running the suite during working hours, which is what makes it worth a write-time
    # check rather than a review note. After PLRS-56 there is no case left that legitimately
    # truncates on the DB clock, so this has no false positives to trade against.
    _DATE_TRUNC_UTC = re.compile(r"date_trunc\(\s*'(day|month|week|year)'\s*,\s*NOW\(\)\s*\)",
                                 re.IGNORECASE)
    _m = _DATE_TRUNC_UTC.search(new_content)
    if _m:
        return (f"❌ REJECTED — `{_m.group(0)}` truncates on the DATABASE clock (Etc/UTC), but this "
                f"project's business calendar is Asia/Bangkok. The file was NOT changed.\n"
                f"They differ for the first 7 hours of every Thai day, so a seed anchored this way "
                f"lands in the WRONG day/month whenever the suite runs before 07:00 Thai — which is "
                f"exactly when the nightly runs (Jenkins #29: seeded July, asked August, 6 cases "
                f"red).\n"
                f"Fix: anchor to the Thai calendar, the form PLRS-56 already proves green —\n"
                f"  date_trunc('{_m.group(1)}', NOW() AT TIME ZONE 'Asia/Bangkok') AT TIME ZONE 'Asia/Bangkok'")

    # IN-PROCESS LOCK AS A CONCURRENCY GUARD (static — every test passes and the guard still does
    # nothing): a `threading.Lock` serializes threads inside ONE Python process. Run uvicorn with
    # two workers, or two containers behind a load balancer — the normal way to scale — and two
    # racing requests land in different processes, each taking its own lock. PLRS-12 shipped exactly
    # this for the double-hold guard, with a comment explaining that SQLite ignores FOR UPDATE, so
    # the mechanism was chosen to suit the UNIT-TEST engine rather than the production database.
    # Nothing downstream can catch it: pytest is one process and so is a single-worker QA deploy, so
    # the concurrency tests go green against a guard that protects nothing.
    if re.search(r"(?:src[/\\])?(?:routers|web|api)[/\\]", full_path.replace("\\", "/"), re.I) \
            and re.search(r"\bthreading\.(?:Lock|RLock|Semaphore|BoundedSemaphore)\s*\(", new_content):
        return ("❌ REJECTED — `threading.Lock` is not a concurrency guard for a request handler. "
                "The file was NOT written.\n"
                "It serializes threads inside ONE process only. With more than one uvicorn worker "
                "or more than one container — the normal way this is deployed — two racing requests "
                "run in different processes, each takes its own lock, and the race is wide open. "
                "Every test still passes, because pytest and a single-worker deploy are both one "
                "process, so the guard looks finished while protecting nothing.\n"
                "Put the guarantee where the DATA is, in one transaction:\n"
                "  rows = db.query(Model).filter(...).with_for_update().all()   # row lock\n"
                "  ...check, then insert, then db.commit()                      # releases it\n"
                "or `SELECT pg_advisory_xact_lock(<key>)` when there is no row to lock. SQLite "
                "renders no FOR UPDATE, so the unit tests cannot prove serialization — that proof "
                "belongs to the Robot suite against real Postgres. Do NOT pick the mechanism the "
                "test engine can demonstrate over the one the production database needs.")

    # CSV-STEP-AS-KEYWORD CHECK (static; the dryrun DOES catch the consequence, but names it as an
    # argument-count error two layers from the cause): the CSV's Steps column is PROSE describing
    # the call — "Call GET /staff/sessions?plate=KK1234". Artemis read it as a keyword NAME and
    # defined `Call GET /staff/sessions?plate=${plate}` in *** Keywords ***, then spent its whole
    # round being told "expected 1 argument, got 0" and dutifully fixing the arguments of a keyword
    # that should never have existed (PLRS-22). Nothing legitimate is named "Call <VERB> /path".
    _KW_SECTION = re.split(r"\*\*\*\s*Keywords\s*\*\*\*", new_content, maxsplit=1)
    if len(_KW_SECTION) == 2:
        for line in _KW_SECTION[1].splitlines():
            if not line or line[:1].isspace() or line.lstrip().startswith("#"):
                continue  # keyword NAMES start at column 0
            if re.match(r"(?i)^(call\s+)?(get|post|put|patch|delete|head|options)\b.*/", line):
                return ("❌ REJECTED — this file defines a KEYWORD named after a CSV Steps line:\n"
                        f"  {line.strip()[:120]}\n"
                        "The file was NOT changed.\n"
                        "The Steps column is PROSE describing the call to make — it is not a "
                        "keyword name. `Call GET /staff/sessions?plate=KK1234` translates to a "
                        "RequestsLibrary call, not to a keyword definition:\n"
                        "  ${params}=    Create Dictionary    plate=KK1234\n"
                        "  ${resp}=      GET On Session    api    /staff/sessions    "
                        "params=${params}    expected_status=any\n"
                        "Define a keyword ONLY for something reused across cases (a seed helper, a "
                        "cleanup), and name it for what it does — never for the URL it calls.")

    # PY2 MODULE CHECK (static — dryrun can't see it either): `Evaluate ... modules=__builtin__`
    # is Python 2 and dies at LIVE run time with ModuleNotFoundError, costing a whole round to a
    # one-word typo the skill already warns about (PLRS-25 did it anyway). Arithmetic needs NO
    # modules argument at all, so name that as the fix rather than the py3 spelling.
    if "__builtin__" in new_content:
        return ("❌ REJECTED — `modules=__builtin__` is PYTHON 2 and dies at run time with "
                "ModuleNotFoundError. The file was NOT written.\n"
                "Plain arithmetic needs NO modules argument: `${next}=    Evaluate    ${id} + 1`. "
                "Only reach for `modules=random` / `modules=datetime` when you actually call that "
                "library. (If you truly need builtins in py3 it is spelled `builtins`, but you "
                "almost never do.)")

    # SCOPE-DROP CHECK (static — a debugging spiral can silently narrow the suite): every CaseID in
    # the ticket's APPROVED test_designs/<TICKET>.csv must appear as a Test Case in this file.
    # PLRS-26: Artemis hit a MockServer 400 on TC-005 and, chasing the fix across many steps,
    # ended up REWRITING the file down to 1 of 9 cases (and drifted that survivor's seed data +
    # assertions away from the CSV entirely) — every earlier case silently vanished with no error
    # anywhere. Best-effort: only fires when a matching CSV is actually found.
    _m = re.search(rf"({TICKET_KEY})\.robot$", full_path, re.IGNORECASE)
    if _m:
        _csv_path = _find_test_design_csv(full_path, _m.group(1))
        if _csv_path:
            try:
                approved = _csv_case_ids(_csv_path)
                present = set(re.findall(r"^\s*(TC-\d+)(?:_|\s|$)", new_content, re.MULTILINE))
                missing = sorted(approved - present, key=lambda s: s)
                if approved and missing:
                    # SEPARATOR NEAR-MISS FIRST. A suite whose tests are named `TC_001_…` instead
                    # of `TC-001_…` contains every approved case yet matches none of them, so the
                    # honest count reads "DROPS 17 of 17" and sends the model hunting for content
                    # that is sitting right in front of it. PLRS-55 lost ~15 steps to that: it
                    # concluded its output was being truncated and started splitting the file into
                    # chunks, which the same guard then rejected again. Name the character.
                    alt = set(re.findall(r"^\s*(TC[_ ]\d+)(?:_|\s|$)", new_content, re.MULTILINE))
                    recovered = sorted(set(missing) & {a.replace("_", "-").replace(" ", "-")
                                                       for a in alt})
                    if recovered:
                        sample = recovered[0]
                        return (f"❌ REJECTED — WRONG SEPARATOR in the test-case names. The file was "
                                f"NOT written.\n"
                                f"You named {len(recovered)} case(s) `{sample.replace('-', '_')}_…` "
                                f"but the approved CSV and every delivered suite use a HYPHEN: "
                                f"`{sample}_…`. Nothing is missing from your file — rename the test "
                                f"cases (TC_001 -> TC-001) and write it again unchanged otherwise. "
                                f"Do NOT split the file into chunks; the content is fine.")
                    # A suite too big for one reply is written in batches (write_file for the
                    # header + first cases, append_file for the rest), so an intermediate state
                    # is SUPPOSED to be short. What must never happen is a case going backwards:
                    # present before this write, absent after it. Judging "incomplete" as
                    # "narrowed" is what made batching impossible and cost PLRS-55 and PLRS-99 a
                    # round each. Completeness is still enforced — by the CSV-fidelity check at
                    # delivery, which no partial suite gets past.
                    prev_present = set(re.findall(r"^\s*(TC-\d+)(?:_|\s|$)",
                                                  old_content or "", re.MULTILINE))
                    lost = sorted((approved & prev_present) - present)
                    if lost:
                        return (f"❌ REJECTED — this write REMOVES {len(lost)} approved test "
                                f"case(s) that the file already had: {', '.join(lost)}. The file "
                                f"was NOT written.\n"
                                f"Every CaseID in the approved CSV must stay a Test Case here — if "
                                f"one case is hard to get passing, keep it in the file and keep "
                                f"debugging it, or ask for help; do not delete it to isolate a "
                                f"different failure.\n"
                                f"(Writing the suite in batches is fine — but an append must ADD "
                                f"cases, never replace the ones already written.)")
            except Exception:
                pass  # best-effort — a CSV parse hiccup must never block an otherwise-good write

    # AMBIGUOUS-CLOCK CHECK (static — passes dryrun AND passes a daytime live run, then fails the
    # NIGHTLY): a calendar stamp must name the BUSINESS day, which PLRS-56 fixed at Asia/Bangkok
    # (+07:00). A bare `date.today()`/`datetime.now()` follows whatever zone the runner sits in
    # (Jenkins #20 at 05:06 failed 3 PLRS-25 cases that way), and `utcnow()` names YESTERDAY's Thai
    # date between 00:00 and 07:00 Thai. Only an EXPLICIT offset is unambiguous — so the check
    # targets the zero-argument forms and lets `datetime.now(tz)` through.
    # A bare clock is always wrong — it follows whatever zone the runner sits in.
    for bad in ("date.today()", "datetime.now()"):
        if bad in new_content:
            return (f"❌ REJECTED — `{bad}` reads whatever zone the RUNNER happens to sit in, so the "
                    f"same suite means different things on a laptop and on the Jenkins agent "
                    f"(nightly #20 failed 3 PLRS-25 cases this way). The file was NOT written.\n"
                    f"Name the zone explicitly — business calendar values use +07:00:\n"
                    f"  ${{tz}}=       Evaluate    datetime.timezone(datetime.timedelta(hours=7))    modules=datetime\n"
                    f"  ${{today}}=    Evaluate    datetime.datetime.now($tz).strftime('%Y-%m-%d')   modules=datetime")
    # utcnow() is CORRECT for an instant (…T%H:%M:%SZ — PLRS-24's from/to are moments in time)
    # and WRONG for a calendar value: PLRS-56 made a business day Asia/Bangkok, so between 00:00
    # and 07:00 Thai — exactly when the nightly runs — UTC names YESTERDAY's Thai date while the
    # seeds belong to today's. Flag only the date-only formats.
    _DATE_ONLY_FMT = re.compile(r"strftime\(\s*['\"]%Y-%m(-%d)?['\"]")
    for line in new_content.splitlines():
        if "utcnow()" in line and _DATE_ONLY_FMT.search(line):
            return ("❌ REJECTED — `utcnow()` feeding a DATE-ONLY strftime names the wrong business "
                    "day: a business day/month is Asia/Bangkok (PLRS-56), so between 00:00 and "
                    "07:00 Thai this asks for yesterday while the seeds belong to today. The file "
                    "was NOT written.\n"
                    f"Offending line: {line.strip()[:130]}\n"
                    "  ${tz}=       Evaluate    datetime.timezone(datetime.timedelta(hours=7))    modules=datetime\n"
                    "  ${today}=    Evaluate    datetime.datetime.now($tz).strftime('%Y-%m-%d')   modules=datetime\n"
                    "  ${month}=    Evaluate    datetime.datetime.now($tz).strftime('%Y-%m')      modules=datetime\n"
                    "(utcnow() stays correct for an INSTANT like '%Y-%m-%dT%H:%M:%SZ'.)")

    # UNSCOPED-SESSION CHECK (static): a raw `Create Session    api    ${BASE_API_URL}` sends no
    # X-Request-Id, so the expectation `Arm Mock Expectation` armed — which is scoped to this
    # test's correlation id — matches nothing, MockServer 404s and the app 500s. The dryrun can't
    # see this (it's a live-run failure), and the symptom points at the endpoint rather than at
    # the session, so it costs a whole run to diagnose. Only a suite that tests the correlation
    # middleware ITSELF has a reason to control the header per call, and it says so in a comment.
    if re.search(r"Create Session\s+api\s+\$\{BASE_API_URL\}", new_content) \
            and "Arm Mock Expectation" in new_content \
            and "tests the middleware" not in new_content:
        return ("❌ REJECTED — this file arms a MockServer expectation but creates its API session "
                "by hand (`Create Session    api    ${BASE_API_URL}`). The file was NOT changed.\n"
                "An armed expectation is SCOPED to the test's correlation id, and that id is put "
                "on the session by `Create Global API Session`. A hand-rolled session sends no "
                "id, so the expectation matches nothing, MockServer answers 404 and the endpoint "
                "500s — at LIVE run time, pointing at the wrong place.\n"
                "Fix: replace it with `Create Global API Session` (same alias 'api', no other "
                "change needed).")

    # SESSION-ALIAS CHECK (static — dryrun can't see it, it's a runtime error): every alias used
    # by `<VERB> On Session` must be created in THIS file (or be the shared 'api' from
    # Create Global API Session). PLRS-19: hand-rolled mock arming called `POST On Session
    # mock_api` with no Create Session → 'Non-existing index or alias' only at LIVE run time.
    created = set(re.findall(r"Create Session\s+(\S+)", new_content))
    if "Create Global API Session" in new_content:
        created.add("api")
    used = set(re.findall(r"\b(?:GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS) On Session\s+(\S+)",
                          new_content))
    missing_aliases = {a for a in used - created if not a.startswith("${")}
    if missing_aliases:
        return (f"❌ REJECTED — session alias(es) {sorted(missing_aliases)} are USED but never "
                f"created in this file ('Non-existing index or alias' at run time). The file was "
                f"NOT changed.\n"
                f"Fix: `Create Session    <alias>    <url>` before using it — and if this is "
                f"MOCK ARMING, do NOT hand-roll a MockServer session at all: use the shared "
                f"keyword instead, e.g. `Arm Mock Expectation    POST    /notify    200    {{}}` "
                f"(it manages its own session and expectation format).")
    import subprocess
    import sys as _sys
    import uuid
    d = os.path.dirname(full_path) or "."
    if not os.path.isdir(d):
        return None  # parent dir doesn't exist yet — relative Resource imports can't resolve anyway
    tmp = os.path.join(d, f"_dryrun_{uuid.uuid4().hex[:8]}.robot")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(new_content)
        # PYTHONIOENCODING must be a PLAIN encoding name here: the Claude Code shell exports
        # "utf-8:surrogateescape", and robot's console_encode feeds the whole string to
        # codecs.lookup → LookupError — which crashes the ERROR REPORT, so the model sees the
        # encoding traceback instead of its actual suite error (PLRS-83 burned a round on this).
        _env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        proc = subprocess.run(
            [_sys.executable, "-m", "robot", "--dryrun", "--output", "NONE",
             "--report", "NONE", "--log", "NONE", os.path.basename(tmp)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=120, cwd=d, env=_env)
        if proc.returncode != 0:
            tail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-1800:]
            syntax_hint = ""
            if re.search(r"FOR|END|RETURN|\[Return\]|IF|WHILE|'\\\\'", tail):
                syntax_hint = ("\n📚 SYNTAX ERROR? Your memory of Robot syntax may be an OLD "
                               "version — call search_robot_syntax('<construct>') BEFORE the next "
                               "rewrite. Modern quickref: FOR loops are `FOR ${x} IN @{list}` … "
                               "`END` (NO backslash continuations, no `:FOR`); keywords return "
                               "with `RETURN` (NOT `[Return]`); conditionals are `IF/ELSE/END`.")
            # Robot phrases the separator error as a question about the KEYWORD, which reads like
            # "the keyword name is wrong" — PLRS-56 burned its whole round renaming Should Be
            # False -> Should Not Be True -> Should Be True while the real fault never moved.
            # Translate it, because the model demonstrably cannot.
            spacing_hint = ""
            if "enough whitespace between keyword and arguments" in tail:
                spacing_hint = (
                    "\n⚠️ THIS IS A SPACING ERROR, NOT A KEYWORD-NAME ERROR. The keyword exists; it "
                    "is separated from its arguments by only ONE space, and Robot needs at least "
                    "TWO. Renaming the keyword will NOT fix it — put 4 spaces before every "
                    "argument:\n"
                    "  ❌ Should Be Equal ${a} ${b}\n"
                    "  ✅ Should Be Equal    ${a}    ${b}\n"
                    "Also delete any `${SPACE}` / `${EMPTY}` you defined in *** Variables *** — "
                    "those are Robot built-ins and redefining them breaks argument splitting.")
            return ("❌ REJECTED — `robot --dryrun` FAILS on this file, so a real run would fail "
                    "the same way. The file was NOT changed. Robot's own errors:\n" + tail +
                    spacing_hint +
                    "\nFix guide: 'Keyword with same name defined multiple times' → import ONLY "
                    "config.robot (it already provides common/keywords.robot — never import both); "
                    "'No keyword with name ...' → you called a keyword that does not exist: use the "
                    "shared keywords or define yours in a *** Keywords *** section in THIS file. "
                    "Then resend the FULL corrected file." + syntax_hint)
    except subprocess.TimeoutExpired:
        return _guard_timeout_refusal("robot --dryrun", 120)   # OLY-61: a timeout is not the guard's absence
    except (FileNotFoundError, OSError):
        return None  # fail-open (deliberate): no robot to run is no verdict about the file
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return None


def _pytest_collect_guard(full_path: str, new_content: str) -> str:
    """Dry-run twin of the robot guard for pytest files: run `pytest --collect-only` on a sibling
    temp copy. Catches what guards A-F can't see statically — import-time explosions (a name the
    module references at top level, a broken conftest dependency) that otherwise surface as an
    exit-4 collection error one full live round later. Error string or None."""
    name = os.path.basename(full_path).lower()
    in_tests = f"{os.sep}tests{os.sep}" in full_path.lower() or name.startswith("test_")
    if not (full_path.lower().endswith(".py") and in_tests):
        return None
    ws_root = os.path.dirname(full_path)
    while ws_root and not os.path.isdir(os.path.join(ws_root, "src")):
        parent = os.path.dirname(ws_root)
        if parent == ws_root:
            return None
        ws_root = parent
    import subprocess
    import sys as _sys
    import uuid
    _venv_py = os.path.join(ws_root, ".venv", "Scripts", "python.exe") if os.name == "nt" \
        else os.path.join(ws_root, ".venv", "bin", "python")
    _py = _venv_py if os.path.exists(_venv_py) else _sys.executable
    tmp = os.path.join(os.path.dirname(full_path), f"test__collect_{uuid.uuid4().hex[:8]}.py")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(new_content)
        proc = subprocess.run([_py, "-m", "pytest", "--collect-only", "-q", tmp],
                              capture_output=True, text=True, timeout=90, cwd=ws_root)
        # rc 0 = collected; rc 5 = "no tests" (a helper module under tests/) — both fine
        if proc.returncode not in (0, 5):
            tail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-1500:]
            return ("❌ REJECTED — `pytest --collect-only` FAILS on this file, so a real run would "
                    "die as a collection error. The file was NOT changed. Pytest's own output:\n"
                    + tail +
                    "\nFix the import/name it complains about (undefined symbol at module level, "
                    "wrong import path) and resend the FULL corrected file.")
    except subprocess.TimeoutExpired:
        return _guard_timeout_refusal("pytest --collect-only", 90)   # OLY-61: a timeout is not the guard's absence
    except (FileNotFoundError, OSError):
        return None  # fail-open (deliberate): no pytest to run is no verdict about the file
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return None


_INFRA_NAMES = ("dockerfile", "docker-compose.yml", "docker-compose.yaml",
                "docker-compose.qa.yml", "docker-compose.knowledge.yml",
                "jenkinsfile", ".gitignore")
_INFRA_DIRS = (".github", ".ci", "deploy")


def _stack_infra_names() -> tuple:
    """The stack's own infra files (core/toolchain.py `infra_files`: requirements.txt for
    python-fastapi, package-lock.json for node-ts). A stack that declares none of its own keeps
    requirements.txt — what this guard refused for every agent before 2 Nov."""
    try:
        from core.toolchain import active
        tc = active()
    except Exception:  # noqa: BLE001 — never let the lookup itself unblock a write
        tc = None
    if tc is not None and "infra_files" in tc.origin:
        return tuple(n.lower() for n in tc.infra_files)
    return ("requirements.txt",)


def _guard_applies(gid: str) -> bool:
    """A write guard the registry scopes to stacks (core/guardrails.py `stacks=`) runs only on
    those stacks — so the registry and the code say the same thing. Until 2 Nov the registry
    claimed `tool.pytest_collect` was python-fastapi only while this file ran it for every
    stack: harmless only because each guard happened to filter by file extension. An agent with
    no stack axis keeps every guard, and any doubt keeps the guard ON."""
    try:
        from core.guardrails import REGISTRY, applies
        from core.roles import load_role, stack_for
        agent = settings.CURRENT_AGENT_NAME
        if not load_role(agent).stack:
            return True
        return applies(REGISTRY[gid], stack_for(agent))
    except Exception:  # noqa: BLE001
        return True


def _infra_write_guard(full_path: str) -> str:
    """(J) INFRA FILES ARE NOT A FEATURE CARD'S BUSINESS.

    A feature ticket's files_to_touch never lists the Dockerfile, the compose files or CI config —
    those belong to the deploy/orchestrator track. When a stuck round starts "tidying" them the
    blast radius is the whole QA environment, not one endpoint: PLRS-11 rewrote both the Dockerfile
    and docker-compose.yml while looping on a test bug, and that Dockerfile had just been patched
    so the PWA's /static mount would boot at all. Rejecting the write costs the agent nothing it
    legitimately needs. Error string or None."""
    low = full_path.replace("\\", "/").lower()
    parts = low.split("/")
    name = parts[-1]
    if name in _INFRA_NAMES + _stack_infra_names() or any(d in parts[:-1] for d in _INFRA_DIRS):
        return (f"❌ REJECTED — `{parts[-1]}` is INFRASTRUCTURE, not part of a feature card. The "
                f"file was NOT changed.\nDockerfiles, compose files, CI config and dependency "
                f"manifests are owned by the deploy/orchestrator track and are never in a feature "
                f"ticket's files_to_touch — a change here breaks the whole QA environment instead "
                f"of one endpoint. Implement the ticket in the source (+ its tests); if you genuinely "
                f"believe the environment is wrong, say so in your task_complete summary and let a "
                f"human decide.")
    return None


def _template_write_guard(full_path: str, new_content: str) -> str:
    """Deterministic pre-write gate for Jinja templates (templates/*.html).

    (H1) The template must COMPILE — a broken {% block %}/{% endfor %} raises at request time,
         i.e. one full live round later, as a 500 with no test pointing at the cause.
    (H2) LAYOUT DISCIPLINE: only base.html carries <!doctype>/<html>. Any other page must
         `{% extends "base.html" %}` (its navbar/PWA wiring is the whole point of having a base);
         an htmx FRAGMENT carries neither — it is a partial that gets swapped into a page.
    (H3) STACK DISCIPLINE: the project renders on the server and talks to it via htmx attributes.
         fetch()/axios/XMLHttpRequest in a template means someone is rebuilding a JS client — the
         one thing this stack exists to avoid. Error string or None."""
    low = full_path.lower().replace("\\", "/")
    if not (low.endswith(".html") and "templates" in low.split("/")[:-1]):
        return None
    try:
        from jinja2 import Environment, TemplateSyntaxError
    except ImportError:
        return None  # guard infra unavailable — never block the write itself
    try:
        Environment().parse(new_content)
    except TemplateSyntaxError as e:
        return (f"❌ REJECTED — Jinja syntax error on line {e.lineno}: {e.message}\n"
                f"The file was NOT written. Fix the tag/block and resend the FULL template.")
    name = os.path.basename(low)
    head = new_content[:400].lower()
    has_doc = "<!doctype" in head or "<html" in head
    extends = "{% extends" in new_content
    if name != "base.html":
        if has_doc:
            return ("❌ REJECTED — this template declares its own <html>/<!doctype>. Only "
                    "templates/base.html does that.\nThe file was NOT written. A full PAGE starts "
                    'with `{% extends "base.html" %}` + `{% block content %}`; an htmx FRAGMENT is '
                    "markup only (no doctype, no extends) so it can be swapped into a page.")
        if extends and "{% block" not in new_content:
            return ("❌ REJECTED — `{% extends %}` without any `{% block %}`: nothing you wrote "
                    "would render.\nThe file was NOT written. Put your markup inside "
                    "`{% block content %}…{% endblock %}`.")
    for bad in ("fetch(", "axios", "XMLHttpRequest"):
        if bad in new_content:
            return (f"❌ REJECTED — `{bad}` in a template. This project is server-rendered: the "
                    f"browser talks to the API through htmx ATTRIBUTES, never hand-written JS.\n"
                    f"The file was NOT written. Use `hx-get`/`hx-post` + `hx-target`/`hx-swap` on "
                    f"the element, and return an HTML fragment from the endpoint.")
    return None


_PLAYWRIGHT_SPEC = re.compile(r"\.(spec|test)\.(ts|tsx|js|mjs|cjs)$", re.IGNORECASE)
_PLAYWRIGHT_CONFIGS = ("playwright.config.ts", "playwright.config.js", "playwright.config.mjs",
                       "playwright.config.cjs")


def _find_playwright_root(start_dir: str, stop_at: str = None):
    """Nearest ancestor of `start_dir` holding a playwright.config.* (None when there is none)."""
    d = os.path.abspath(start_dir)
    stop = os.path.abspath(stop_at) if stop_at else None
    for _ in range(12):
        if any(os.path.isfile(os.path.join(d, c)) for c in _PLAYWRIGHT_CONFIGS):
            return d
        parent = os.path.dirname(d)
        if parent == d or (stop and d == stop):
            return None
        d = parent
    return None


def _repo_root(path: str) -> str:
    d = os.path.abspath(os.path.dirname(path))
    for _ in range(20):
        if os.path.exists(os.path.join(d, ".git")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return ""


def _playwright_configs(root: str) -> list:
    """Every playwright.config.* in the repo (relative paths), node_modules excluded."""
    found = []
    if not root:
        return found
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in ("node_modules", ".git", ".venv", "venv")]
        found += [os.path.relpath(os.path.join(d, f), root).replace("\\", "/")
                  for f in files if f in _PLAYWRIGHT_CONFIGS]
    return sorted(found)


def _playwright_list_runner(cmd: list, cwd: str):
    """subprocess seam — evals stub this; a machine without node raises FileNotFoundError."""
    import subprocess
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=180, cwd=cwd, shell=(os.name == "nt"))


def _playwright_write_guard(full_path: str, new_content: str) -> str:
    """Pre-write gate for Playwright specs: `npx playwright test --list` on the NEW content.

    The Playwright twin of the Robot dry-run (stack playwright, 1 Nov 2026). `--list` loads and
    compiles the file and collects its tests without opening a browser, so a syntax error, a bad
    import or a spec with zero tests is caught at write time instead of costing a live round.
    Only files that look like specs AND sit under a playwright.config.* are checked. Fails OPEN
    when node/npx is missing — a guard must never block work on its own absence; a TIMEOUT refuses
    (OLY-61): a spec that cannot be listed in 180 s is no evidence the file loads."""
    import subprocess
    if not _PLAYWRIGHT_SPEC.search(full_path or ""):
        return None
    root = _find_playwright_root(os.path.dirname(full_path))
    if not root:
        # a spec no config covers is a spec no run collects — the gate then passes on the OTHER
        # specs (ONODE-2: 18 cases in tests/onode_service/, the config in tests/node_demo/)
        configs = _playwright_configs(_repo_root(full_path))
        if configs:
            return ("❌ REJECTED — no playwright.config.* covers this path, so no Playwright run "
                    "would ever collect it (the repo's gates would pass without running it). The "
                    "file was NOT changed. Configs in this repo: " + ", ".join(configs) +
                    ". Write the spec under the folder of the config for this project.")
        return None
    base, ext = re.match(r"(.*?)(\.(?:spec|test)\.[a-z]+)$", os.path.basename(full_path), re.I).groups()
    tmp = os.path.join(os.path.dirname(full_path), f"{base}.olympus-check{ext}")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(new_content)
        rel = os.path.relpath(tmp, root).replace("\\", "/")
        proc = _playwright_list_runner(["npx", "playwright", "test", "--list", rel], root)
        out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        if proc.returncode != 0 or re.search(r"\bTotal: 0 tests\b|No tests found", out):
            return ("❌ REJECTED — `npx playwright test --list` cannot collect this spec, so a real "
                    "run would fail the same way. The file was NOT changed. Playwright says:\n"
                    + out[-1800:] +
                    "\nFix the compile/import error (or add at least one `test(...)`), then resend "
                    "the FULL corrected file.")
    except subprocess.TimeoutExpired:
        return _guard_timeout_refusal("npx playwright test --list", 180)   # OLY-61: not the guard's absence
    except (FileNotFoundError, OSError):
        return None  # fail-open (deliberate): no node/npx is no verdict about the file
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return None


def _ts_write_guard(full_path: str, new_content: str) -> str:
    """Pre-write gate for TypeScript / TSX / JavaScript (registry: `tool.ts_syntax`, node-ts and
    react-native). The TS twin of guard (A): content tree-sitter cannot parse is refused with the
    line, instead of sitting on disk until `tsc`/vitest fails two turns later. Until 6 Nov 2026 a
    .ts write had NO syntax check at all — every guard here was Python's. Parse only: what a
    file may DROP is not judged here (the additive rule stays Python's for now)."""
    from core import code_spans
    language = code_spans.language_of(full_path)
    if language not in code_spans.TS_LANGUAGES:
        return None
    try:
        bad = code_spans.parse_error(language, new_content)
    except Exception as e:  # noqa: BLE001 — a parser that cannot load must not block the write
        logger.warning(f"[ts_syntax] parser unavailable for {full_path}: {e}")
        return None
    if not bad:
        return None
    name = os.path.basename(full_path)
    msg, _, line = bad.rpartition(" (line ")
    bad_line = ""
    try:
        n = int(line.rstrip(")"))
        lines = new_content.splitlines()
        if 0 < n <= len(lines):
            bad_line = f"\n    line {n}: {lines[n - 1].strip()[:120]}"
    except ValueError:
        pass
    return (f"❌ REJECTED — the new {name} does not parse as {language}: {bad}.{bad_line}\n"
            f"The file was NOT changed. Fix the syntax and resend the FULL corrected file.")


_ADVISORY: list = []      # notes from write guards a project made advisory, for the next tool output


def _guard_timeout_refusal(what: str, seconds: int) -> str:
    """OLY-61 (30 Dec 2026): a pre-write check that TIMES OUT used to pass the write ("guard
    infrastructure unavailable"). A timeout is not the guard's absence: a file whose collection or
    dry-run does not finish would hang the real run too. After arXiv 2612.22175 (16% of public agent
    hooks fail open). A missing binary still passes — no tool is no verdict about the file."""
    return (f"❌ REJECTED (fail-closed) — `{what}` did not finish within {seconds}s on this file, so "
            f"nothing shows it can even be loaded. The file was NOT changed. Look for work done at "
            f"import/module level (a network call, a loop, a sleep, a heavy top-level computation) and "
            f"move it into a test or a fixture. If the file is fine and the machine was only slow, "
            f"send the same write once more.")


def _policed(gid: str, run):
    """Run one write guard under the project's policy (core/policy.mode_for), the way
    guard_runtime runs the hook-based ones: enforce → its refusal stands; advisory → it still
    runs, its refusal becomes a NOTE on the tool's output and the write goes ahead; off → it
    does not run. A platform invariant is always enforce (mode_for decides that). Until 8 Nov
    2026 these guards, written inline in the tool, ignored the project's policy entirely."""
    try:
        from core.agent_context import get_issue_key
        from core.policy import mode_for
        mode = mode_for(gid, get_issue_key())
    except Exception:  # noqa: BLE001 — policy unreadable = the guard enforces, as before
        mode = "enforce"
    if mode == "off":
        return None
    out = run()
    if out:
        from core.guard_fires import fired   # OLY-52
        fired(gid, "advisory" if mode == "advisory" else "block")
    if out and mode == "advisory":
        logger.warning(f"⚠️ {gid} advisory (project policy) — write allowed: {str(out)[:160]}")
        _ADVISORY.append(f"⚠️ [{gid}] advisory under this project's policy — the write went ahead:\n{str(out)[:600]}")
        return None
    return out


def _advisory_note() -> str:
    """The advisory notes collected by the last guard pass, once."""
    if not _ADVISORY:
        return ""
    notes = "\n".join(_ADVISORY)
    _ADVISORY.clear()
    return "\n" + notes


def _write_guard(full_path: str, new_content: str, old_content, relocating=False) -> str:
    """All pre-write gates: infra files (J), .py (guards A-I), .ts/.js (parse), pytest collect
    (test files), .robot (dryrun), Jinja templates (compile + layout/stack discipline)."""
    # each stack-scoped guard runs only where the registry says it applies (_guard_applies), and
    # every guard under the project's policy for its id (_policed)
    _ADVISORY.clear()
    return (_policed("tool.infra_files", lambda: _infra_write_guard(full_path))
            or _policed("tool.write_preserves_code",
                        lambda: _python_write_guard(full_path, new_content, old_content, relocating))
            or (_guard_applies("tool.ts_syntax")
                and _policed("tool.ts_syntax", lambda: _ts_write_guard(full_path, new_content)))
            or (_guard_applies("tool.pytest_collect")
                and _policed("tool.pytest_collect", lambda: _pytest_collect_guard(full_path, new_content)))
            or (_guard_applies("tool.robot_dryrun")
                and _policed("tool.robot_dryrun", lambda: _robot_write_guard(full_path, new_content)))
            or (_guard_applies("tool.playwright_list")
                and _policed("tool.playwright_list", lambda: _playwright_write_guard(full_path, new_content)))
            or (_guard_applies("tool.template_write")
                and _policed("tool.template_write", lambda: _template_write_guard(full_path, new_content)))
            or None)


def revert_file(file_path: str) -> str:
    """Restore a file to its last committed (git HEAD) version — the escape hatch when your own
    edits dug the hole (mass test breakage). An untracked file (it does not exist at HEAD) is
    deleted instead."""
    try:
        full_path = _get_safe_path(file_path)
        ws = settings.AGENT_WORKSPACE
        import subprocess
        rel = os.path.relpath(full_path, ws).replace(os.sep, "/")
        tracked = subprocess.run(["git", "-C", ws, "ls-files", "--error-unmatch", rel],
                                 capture_output=True, text=True, timeout=10).returncode == 0
        if tracked:
            r = subprocess.run(["git", "-C", ws, "checkout", "HEAD", "--", rel],
                               capture_output=True, text=True, timeout=15)
            if r.returncode == 0:
                return (f"✅ Reverted {rel} to the committed (HEAD) version. Now re-apply ONLY "
                        f"your NEW code with append_file/edit_file — do not repeat the change "
                        f"that broke it.")
            return f"❌ Revert failed: {(r.stderr or '')[:300]}"
        if os.path.exists(full_path):
            os.remove(full_path)
            return f"✅ Deleted {rel} (it does not exist at HEAD — the whole file was your new code)."
        return f"❌ File not found: {rel}"
    except Exception as e:
        return f"❌ Revert error: {e}"


def _pending_cases_note(full_path: str, content: str) -> str:
    """"…still missing TC-009…" — the other half of allowing a batched write.

    The guard no longer rejects a partial suite, so something has to say it is partial; otherwise
    a model that batches its write has no signal that batch 2 is owed and stops at a suite the
    delivery check will reject anyway.
    """
    m = re.search(rf"({TICKET_KEY})\.robot$", full_path, re.IGNORECASE)
    if not m:
        return ""
    try:
        csv_path = _find_test_design_csv(full_path, m.group(1))
        if not csv_path:
            return ""
        approved = _csv_case_ids(csv_path)
        present = set(re.findall(r"^\s*(TC-\d+)(?:_|\s|$)", content, re.MULTILINE))
        missing = sorted(approved - present)
        if approved and missing:
            return (f"\n⏳ INCOMPLETE — {len(missing)} of {len(approved)} approved case(s) are not "
                    f"in the file yet: {', '.join(missing)}.\n"
                    f"   Append the next batch (6-8 cases, no Settings/Keywords, nothing already "
                    f"written) with append_file on this same path. Delivery is blocked until every "
                    f"approved case is present.")
    except Exception:
        pass  # best-effort — a CSV hiccup must never turn a good write into a failure
    return ""


def write_file(file_path: str, content: str) -> str:
    try:
        full_path = _get_safe_path(file_path)

        old_content = None
        if os.path.exists(full_path):
            with open(full_path, "r", encoding="utf-8") as f:
                old_content = f.read()
        guard_error = _write_guard(full_path, content, old_content)
        if guard_error:
            return guard_error

        # สร้าง Folder ถ้ายังไม่มี
        os.makedirs(os.path.dirname(full_path), exist_ok=True)

        with open(full_path, "w", encoding="utf-8") as f:
            f.write(content)

        logger.info(f"💾 File Written to: {full_path}")
        return f"✅ File Written: {full_path}" + _pending_cases_note(full_path, content) + _advisory_note()
    except Exception as e:
        return f"❌ Error writing file: {e}"


def append_file(file_path: str, content: str) -> str:
    try:
        full_path = _get_safe_path(file_path)
        if not os.path.exists(full_path):
            return f"❌ Error: File {file_path} does not exist. Use write_file to create it."

        # อ่านก่อนเพื่อให้แน่ใจว่ามี newline ตอนจบ
        with open(full_path, "r", encoding="utf-8") as f:
            existing_content = f.read()

        prefix = "\n" if not existing_content.endswith("\n") else ""

        combined = existing_content + prefix + content
        guard_error = _write_guard(full_path, combined, existing_content)
        if guard_error:
            return guard_error

        with open(full_path, "a", encoding="utf-8") as f:
            f.write(prefix + content)

        return f"✅ Appended to {file_path}" + _pending_cases_note(full_path, combined) + _advisory_note()
    except Exception as e:
        return f"❌ Error appending: {e}"


def edit_file(file_path: str, target_text: str, replacement_text: str,
              occurrence: int = None) -> str:
    """Replace text in a file. Fails if target_text is missing, or ambiguous with no occurrence.

    `occurrence` is what keeps LARGE files editable. A file bigger than one reply's output
    budget cannot be rewritten (that is what killed PLRS-86), so the only way to change it is a
    small anchored edit — but the old ambiguity check answered a repeated one-line anchor with
    "include more context lines", which puts newlines and escaped quotes back into the JSON and
    truncates the action. Naming WHICH occurrence (1-based) keeps the anchor one short line
    while staying unambiguous, so file size stops being a limit on editability.
    """
    try:
        full_path = _get_safe_path(file_path)  # ใช้ฟังก์ชันเดิมที่คุณมีเพื่อ validate path

        if not os.path.exists(full_path):
            return f"❌ Error: File not found: {file_path}"

        with open(full_path, "r", encoding="utf-8") as f:
            content = f.read()

        # 🛡️ SAFETY CHECKS
        if target_text not in content:
            return "❌ Error: 'target_text' not found in file. Please Read file first and ensure EXACT match."

        hits = content.count(target_text)
        if hits > 1 and occurrence is None:
            numbered = []
            index = -1
            for n in range(1, hits + 1):
                index = content.find(target_text, index + 1)
                numbered.append(f"  {n}: line {content.count(chr(10), 0, index) + 1}")
            return (f"❌ Error: 'target_text' appears {hits} times. Do NOT lengthen the anchor — "
                    f"a multi-line anchor breaks the action JSON. Pass occurrence=<n> instead:\n"
                    + "\n".join(numbered))
        if occurrence is not None:
            try:
                occurrence = int(occurrence)
            except (TypeError, ValueError):
                return f"❌ Error: occurrence must be a number, got {occurrence!r}."
            if not 1 <= occurrence <= hits:
                return f"❌ Error: occurrence={occurrence} but 'target_text' appears {hits} time(s)."

        # ✅ EXECUTE REPLACEMENT
        if occurrence is None or hits == 1:
            new_content = content.replace(target_text, replacement_text)
        else:
            # replace ONLY the nth hit — split on the anchor and rejoin around the chosen one
            head, sep, tail = "", "", content
            for _ in range(occurrence):
                part, sep, tail = tail.partition(target_text)
                head += part + (sep if _ < occurrence - 1 else "")
            new_content = head + replacement_text + tail

        guard_error = _write_guard(full_path, new_content, content)
        if guard_error:
            return guard_error

        with open(full_path, "w", encoding="utf-8") as f:
            f.write(new_content)

        logger.info(f"✏️ File Edited: {full_path}")
        return f"✅ File edited successfully: {file_path}" + _advisory_note()

    except Exception as e:
        return f"❌ Error editing file: {e}"


def replace_function(file_path: str, function_name: str, replacement_text: str) -> str:
    """Replace a whole top-level function (its decorators included) with new code.

    The missing verb. A file past the rewrite budget can only be changed by anchoring, and an
    anchor is ONE short line — but the change an agent most often needs on such a file is
    "this function should now read like this", which no single line can express. PLRS-86 lost a
    round to exactly that: it anchored on the docstring of a function it had just written,
    pasted guard + docstring + body over it, and left the original body dangling underneath, so
    the function ran its query twice and the next attempt tripped the duplicate-definition
    guard. Eight rejections, none of them about the code it was actually trying to write.

    Boundaries come from the syntax tree (core/code_spans.py: Python `ast`, TypeScript /
    JavaScript tree-sitter since 6 Nov 2026), so nested defs, decorators, a leading doc comment
    and the `export` keyword are handled without the agent describing any of it. On a `.ts`
    file an exported function's span INCLUDES `export`, so the replacement must carry it too.
    """
    from core import code_spans
    try:
        full_path = _get_safe_path(file_path)
        if not os.path.exists(full_path):
            return f"❌ Error: File not found: {file_path}"
        unsupported = code_spans.file_language_error(full_path, "replace_function")
        if unsupported:
            return unsupported
        language = code_spans.language_of(full_path)

        with open(full_path, "r", encoding="utf-8") as f:
            content = f.read()

        try:
            span = code_spans.definition_span(language, content, function_name,
                                              kinds=code_spans.FUNCTION_KINDS)
        except code_spans.ParseError as e:
            return (f"❌ Error: {os.path.basename(full_path)} does not parse ({e.msg}, line "
                    f"{e.lineno}), so its functions cannot be located. Fix the syntax first.")
        except LookupError as e:
            return f"❌ Error: {e} (in {file_path})"

        start, end = span.start, span.end          # 0-based, end exclusive

        lines = content.splitlines(keepends=True)
        body = replacement_text.rstrip("\n") + "\n"
        new_content = "".join(lines[:start]) + body + "".join(lines[end:])
        if span.exported and not re.search(r"^\s*export\b", body, re.M):
            return (f"❌ Error: '{function_name}' is EXPORTED in {file_path} and the replacement "
                    f"has no `export` — the module would stop exporting it. Resend the function "
                    f"with its `export` (the span you are replacing includes that keyword).")

        guard_error = _write_guard(full_path, new_content, content)
        if guard_error:
            return guard_error

        with open(full_path, "w", encoding="utf-8") as f:
            f.write(new_content)
        return (f"✅ Replaced '{function_name}' in {file_path} "
                f"(was lines {start + 1}-{end}, now {len(body.splitlines())} lines)" + _advisory_note())
    except Exception as e:
        return f"❌ Error replacing function: {e}"


def move_functions(source_file: str, target_file: str, function_names: str) -> str:
    """Move whole top-level functions from one module to another, decorators included.

    Splitting an oversized module was IMPOSSIBLE, not merely hard. The additive rule refuses any
    write that drops a top-level def, and the delivered-strings rule refuses any write that loses
    an error message — both correct for feature work, and a refactor is definitionally both. So
    every route the agent could take ended at the same rejection: PLRS-94 spent 52 of 75 steps
    dumping the AST a line at a time looking for a way through that did not exist.

    The way through is to do both halves at once and PROVE conservation: whatever the source
    loses, the target gains. Then "did this file lose something?" is being asked at the wrong
    scope, and only for this operation is it skipped — nothing here can delete code, because a
    move that would drop anything is refused before either file is touched.

    Language-aware since 6 Nov 2026 (core/code_spans.py): Python via `ast` as before, TypeScript /
    JavaScript via tree-sitter — an exported definition moves WITH its `export`, a class with its
    decorators, both with a leading doc comment. Source and target must be the same language.
    """
    from core import code_spans
    try:
        names = [n.strip() for n in re.split(r"[,\s]+", str(function_names)) if n.strip()]
        if not names:
            return "❌ Error: name at least one function to move (comma-separated)."

        src_path = _get_safe_path(source_file)
        dst_path = _get_safe_path(target_file)
        if not os.path.exists(src_path):
            return f"❌ Error: source file not found: {source_file}"
        if os.path.abspath(src_path) == os.path.abspath(dst_path):
            return "❌ Error: source and target are the same file."
        unsupported = code_spans.file_language_error(src_path, "move_functions")
        if unsupported:
            return unsupported
        language = code_spans.language_of(src_path)
        if code_spans.language_of(dst_path) != language:
            return (f"❌ Error: {source_file} and {target_file} are not the same language — "
                    f"a move keeps code verbatim, so it cannot cross languages.")

        with open(src_path, "r", encoding="utf-8") as f:
            src_content = f.read()
        try:
            definitions = code_spans.top_level_definitions(language, src_content)
        except code_spans.ParseError as e:
            return (f"❌ Error: {os.path.basename(src_path)} does not parse ({e.msg}, line "
                    f"{e.lineno}); fix the syntax before moving anything out of it.")

        # classes are movable too — a legacy monolith's inline SQLAlchemy models can ONLY leave
        # via this conservation-checked door (guard C refuses retyping them anywhere else, the
        # additive rule refuses deleting them in place — SCRUM-37's impossible box, same shape
        # as PLRS-94's). In TypeScript the same door moves interfaces, types, enums and consts.
        defined = {}
        for d in definitions:
            if d.kind in code_spans.MOVABLE_KINDS:
                defined.setdefault(d.name, []).append(d)
        missing = [n for n in names if n not in defined]
        if missing:
            return (f"❌ Error: {source_file} has no top-level function(s)/class(es) {missing}. "
                    f"Defined here: {', '.join(sorted(defined)) or '(none)'}")
        twice = [n for n in names if len(defined[n]) > 1]
        if twice:
            return f"❌ Error: {twice} defined more than once in {source_file} — fix the duplicate first."

        src_lines = src_content.splitlines(keepends=True)
        spans = sorted((defined[n][0].start, defined[n][0].end, n) for n in names)

        moved_text = "".join(
            "".join(src_lines[s:e]).rstrip("\n") + "\n\n\n" for s, e, _ in spans)
        keep, cursor = [], 0
        for s, e, _ in spans:
            keep.append("".join(src_lines[cursor:s]))
            cursor = e
        keep.append("".join(src_lines[cursor:]))
        new_src = "".join(keep)

        old_dst = ""
        if os.path.exists(dst_path):
            with open(dst_path, "r", encoding="utf-8") as f:
                old_dst = f.read()
        new_dst = (old_dst.rstrip("\n") + "\n\n\n" if old_dst.strip() else "") + \
            moved_text.rstrip("\n") + "\n"

        # CONSERVATION — the whole basis for skipping the additive rule below. Every function
        # named must be gone from the source and present in the target, and every `detail=`
        # string the source gives up must be somewhere in the target. Checked BEFORE either
        # file is written, so a move that would drop something changes nothing.
        for label, text in (("source", new_src), ("target", new_dst)):
            bad = code_spans.parse_error(language, text)
            if bad:
                return (f"❌ REJECTED — the move would leave the {label} file invalid ({bad}). "
                        f"Neither file was changed.")
        dst_defs = {d.name for d in code_spans.top_level_definitions(language, new_dst)}
        not_arrived = [n for n in names if n not in dst_defs]
        if not_arrived:
            return (f"❌ REJECTED — {not_arrived} would not arrive in {target_file}. "
                    f"Neither file was changed.")

        def _details(text):
            return code_spans.delivered_strings(language, text)

        dropped = (_details(src_content) - _details(new_src)) - _details(new_dst)
        if dropped:
            return (f"❌ REJECTED — the move would lose delivered error message(s): "
                    f"{sorted(dropped)[:4]}. Those strings are asserted by merged suites. "
                    f"Neither file was changed.")

        for path, new_text, old_text in ((src_path, new_src, src_content),
                                         (dst_path, new_dst, old_dst)):
            err = _write_guard(path, new_text, old_text, relocating=True)
            if err:
                return f"{err}\n(neither file was changed — the move was refused as a whole)"

        for path, new_text in ((src_path, new_src), (dst_path, new_dst)):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(new_text)

        return (f"✅ Moved {len(names)} function(s) {names} → {target_file}. "
                f"{source_file} is now {len(new_src.splitlines())} lines; "
                f"{target_file} is {len(new_dst.splitlines())} lines. "
                f"Imports were NOT moved — add what the target needs and drop what the source "
                f"no longer uses.")
    except Exception as e:
        return f"❌ Error moving functions: {e}"


def list_files(directory: str = ".") -> str:
    try:
        target_dir = _get_safe_path(directory)
        files = []

        if not os.path.exists(target_dir):
            return "📂 Directory is empty or does not exist."

        for root, _, filenames in os.walk(target_dir):
            if ".git" in root or "__pycache__" in root: continue
            for filename in filenames:
                rel_path = os.path.relpath(os.path.join(root, filename), settings.AGENT_WORKSPACE)
                files.append(rel_path)

        if not files: return "📂 No files found in workspace."
        return "\n".join(files[:100])
    except Exception as e:
        return f"❌ Error listing files: {e}"