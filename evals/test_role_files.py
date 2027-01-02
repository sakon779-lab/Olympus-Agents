# -*- coding: utf-8 -*-
"""agents/<agent>/role.md ต้องตรงกับโค้ดที่มันบรรยาย — ทุกข้อ สองทิศ (1 พ.ย. 2026)

role file คือที่เดียวที่บอกว่า agent เป็นใคร ทำอะไร ใช้อะไร โดนอะไรกั้น และส่งงานให้ใคร ถ้ามันเป็นแค่
เอกสาร มันจะเพี้ยนจากโค้ดเงียบๆ ภายในสัปดาห์ (ตระกูลเดียวกับ CLAUDE.md ที่บอกผิดว่า token อยู่ไหน)
ด่านนี้จึงถามโค้ดตัวจริงทุกข้อ ไม่มีรายชื่อในด่าน — agent ใหม่ / guardrail ใหม่ / handler ใหม่ติดเอง:

  1. ทุก agents/<x>/agent.py มี role.md ที่ parse ได้ ชื่อตรงโฟลเดอร์ entry เรียกได้
  2. tools ของ role == TOOLS ในโค้ด (llm-loop)
  3. skills ของ role == ไฟล์ใน skills/ และเนื้อหาทุกไฟล์อยู่ใน prompt (หรือถูกเรียกใช้ใน agent.py)
  4. guardrails ของ role == ทะเบียนที่ชื่อ agent นี้ และทุก site หาเจอพร้อม marker ในซอร์ส
  5. prompt เปิดด้วย identity จาก role.md และมี role card ที่ render จาก role เดียวกัน
  6. listens อยู่ใน CHOREOGRAPHY จริง · ทุก handler ใน CHOREOGRAPHY มีเจ้าของหนึ่งคนพอดี ·
     emits == event ที่ handler ของ agent นั้น make_event จริง (อ่านจาก AST)
  7. ทุก artifact ที่ consume มีผู้ผลิต · ทุก artifact ที่ผลิตมีผู้ใช้ หรือเป็นของส่งมอบปลายทาง
  8. scripts ทุกตัวรันได้ (module มี __main__ / ไฟล์มีอยู่)
  9. tool ที่ role ไม่ให้ ถูกปฏิเสธจริงใน execute_tool_dynamic และไม่ได้รัน
 10. Apollo: ตอบเป็นข้อความไม่มี action ครบเพดาน = จบรอบพร้อมคำตอบสุดท้าย (เดิมวนถึง 15 step)

    python evals/test_role_files.py
"""
import ast
import importlib
import re
import importlib.util
import inspect
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["RECORD_HISTORY"] = "0"
os.environ.setdefault("ARTEMIS_TOOL_MODE", "text")   # these checks read the TEXT protocol prompt; .env may say native (6 Nov 2026)
os.environ["CHECKPOINT_DIR"] = tempfile.mkdtemp(prefix="role_eval_")

import core.network_fix  # noqa: F401,E402
from core.config import settings  # noqa: E402
from core import roles as R  # noqa: E402
from core.guardrails import REGISTRY, for_agent, verify_site, resolve  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASS = FAIL = 0
ENTRY_EVENTS = {"design.requested", "code.merged"}          # started by a human / watcher / webhook
TERMINAL_EVENTS = {"tests.passed", "tests.failed"}
TERMINAL_ARTIFACTS = {"test_results", "knowledge", "test_suite", "security_fix_card"}   # delivered to people / Jenkins


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK   %s" % name)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (name, str(extra)[:400]))


agent_dirs = sorted(d for d in os.listdir(R.AGENTS_DIR)
                    if os.path.isfile(os.path.join(R.AGENTS_DIR, d, "agent.py")))
check("found the agents (>= 7)", len(agent_dirs) >= 7, agent_dirs)

roles = {}
print("== 1. every agent has a role file ==")
for d in agent_dirs:
    name = d.capitalize()
    try:
        role = R.load_role(name)
    except Exception as e:  # noqa: BLE001
        check(f"{name}: role.md parses", False, e)
        continue
    roles[name] = role
    check(f"{name}: role.md parses, name matches its folder", role.name == name, role.name)
    try:
        ok = callable(resolve(role.entry))
    except Exception as e:  # noqa: BLE001
        ok = e
    check(f"{name}: entry {role.entry} resolves", ok is True, ok)

modules = {}
for name in roles:
    settings.CURRENT_AGENT_NAME = name
    modules[name] = importlib.import_module(f"agents.{name.lower()}.agent")

print("\n== 2-3. tools and skills match the code ==")
for name, role in roles.items():
    mod = modules[name]
    if role.runtime == "llm-loop":
        code_tools = set(getattr(mod, "TOOLS", {}))
        check(f"{name}: role tools == TOOLS", set(role.tools) == code_tools,
              {"only_in_role": sorted(set(role.tools) - code_tools),
               "only_in_code": sorted(code_tools - set(role.tools))})
    else:
        check(f"{name}: a {role.runtime} agent grants no LLM tools", role.tools == [], role.tools)
    sdir = os.path.join(R.AGENTS_DIR, name.lower(), "skills")
    files = sorted(f for f in os.listdir(sdir) if f.endswith(".md")) if os.path.isdir(sdir) else []
    check(f"{name}: skills == skills/*.md", sorted(role.skills) == files,
          {"role": role.skills, "files": files})
    prompt = getattr(mod, "SYSTEM_PROMPT", None)
    src = inspect.getsource(mod)
    for f in role.skills:
        text = open(os.path.join(sdir, f), encoding="utf-8").read().strip()
        used = (prompt is not None and text[:200] in prompt) or f in src
        check(f"{name}: skill {f} reaches the agent", used)

print("\n== 4. guardrails: role == registry, every site real ==")
for name, role in roles.items():
    reg = {g.id for g in for_agent(name)}
    check(f"{name}: role guardrails == registry entries naming {name}", set(role.guardrails) == reg,
          {"only_in_role": sorted(set(role.guardrails) - reg),
           "only_in_registry": sorted(reg - set(role.guardrails))})
unknown = sorted({g for r in roles.values() for g in r.guardrails} - set(REGISTRY))
check("no role declares an unknown guardrail id", not unknown, unknown)
bad = []
for g in REGISTRY.values():
    for agent, (target, markers) in g.sites.items():
        err = verify_site(target, markers)
        if err:
            bad.append(f"{g.id}/{agent}: {err}")
check(f"all {sum(len(g.sites) for g in REGISTRY.values())} guardrail sites resolve with markers",
      not bad, "\n        ".join(bad))
check("every guardrail names an agent that has a role", all(
    a in roles for g in REGISTRY.values() for a in g.sites),
    sorted({a for g in REGISTRY.values() for a in g.sites} - set(roles)))

print("\n== 4b. guardrails that run FROM the role file (core/guard_runtime) ==")
hooked = [g for g in REGISTRY.values() if g.hooks]
check("at least the boundary guards run as hooks (>= 5)", len(hooked) >= 5, [g.id for g in hooked])
for g in hooked:
    for point, target in g.hooks.items():
        check(f"{g.id}: hook point '{point}' is a real point", point in ("before_tool", "after_tool"))
        try:
            ok = callable(resolve(target))
        except Exception as e:  # noqa: BLE001
            ok = e
        check(f"{g.id}: {point} hook {target} resolves", ok is True, ok)
for name, role in roles.items():
    if role.runtime != "llm-loop":
        continue
    src = inspect.getsource(modules[name]._turn)
    check(f"{name}: its one dispatch goes through run_tool", "run_tool(" in src
          and "execute_tool_dynamic(action, args)" not in src.replace("run_tool(", "#"))
    check(f"{name}: execute_tool_dynamic no longer refuses on its own (the hook does)",
          "refuse_undeclared_tool" not in inspect.getsource(modules[name].execute_tool_dynamic))

print("\n== 5. the prompt opens with the role ==")
for name, role in roles.items():
    prompt = getattr(modules[name], "SYSTEM_PROMPT", None)
    if prompt is None:
        if name == "Themis":
            check("Themis: principles == role.md body", modules[name]._PRINCIPLES == role.body)
        continue
    default = (role.stack or {}).get("default")
    ident = R.identity_for(name, default)
    check(f"{name}: prompt opens with the role identity", prompt.lstrip("\n").startswith(ident))
    check(f"{name}: role card in the prompt", R.render_role_card(role) in prompt)
    check(f"{name}: card sits right under the identity",
          (ident + "\n\n" + R.render_role_card(role)) in prompt)
    for t in R.shared_skill_texts(name):
        check(f"{name}: shared skill right under the card", (R.render_role_card(role) + "\n\n" + t) in prompt)
    check(f"{name}: no unresolved {{stack:…}} token", "{stack:" not in prompt)

print("\n== 5b. stacks: declared, complete, and the only place stack-bound text lives ==")
for f in sorted(os.listdir(R.SHARED_SKILLS_DIR)):
    users = [n for n, r in roles.items() if f in r.shared_skills]
    check(f"shared skill {f} is used by at least one role", bool(users), users)
for name, role in roles.items():
    for f in role.shared_skills:
        check(f"{name}: shared skill {f} exists", os.path.isfile(os.path.join(R.SHARED_SKILLS_DIR, f)))
    stacks = R.list_stacks(name)
    if not role.stack:
        check(f"{name}: no stack axis, no stacks folder", stacks == [], stacks)
        continue
    check(f"{name}: default stack '{role.stack['default']}' exists", role.stack["default"] in stacks, stacks)
    slot_sets = {s: set(R.load_stack(name, s).files) for s in stacks}
    base = slot_sets[role.stack["default"]]
    for s, slots in slot_sets.items():
        st = R.load_stack(name, s)
        check(f"{name}/{s}: fills the same slots as the default stack", slots == base,
              {"missing": sorted(base - slots), "extra": sorted(slots - base)})
        check(f"{name}/{s}: stack tools are tools of the role", set(st.tools) <= set(role.tools),
              sorted(set(st.tools) - set(role.tools)))
        build = getattr(modules[name], "build_system_prompt", None)
        if build:
            p = build(s)
            check(f"{name}/{s}: prompt builds, every slot inserted",
                  all(t.splitlines()[0] in p for t in st.files.values() if t), s)
            check(f"{name}/{s}: no unresolved token or placeholder", "{stack:" not in p and "_SKILLS[" not in p)
            for other in stacks:
                if other == s:
                    continue
                own = {t for t in st.files.values()}
                leaked = [fn for fn, t in R.load_stack(name, other).files.items()
                          if t and t not in own and t in p]   # whole text: stacks share headers
                check(f"{name}/{s}: nothing from stack '{other}' leaks in", not leaked, leaked)
    src = inspect.getsource(modules[name])
    referenced = set(re.findall(r'_SKILLS\["([^"]+)"\]', src))
    avail = set(role.skills) | base
    check(f"{name}: every positional slot in agent.py is provided", referenced <= avail,
          sorted(referenced - avail))
check("NEVER_GRANT is granted nowhere",
      not any(t in R.NEVER_GRANT for r in roles.values() for t in r.tools)
      and not any(t in R.NEVER_GRANT for n in roles for s in R.list_stacks(n) for t in R.load_stack(n, s).tools))
known_stacks = {s for n in roles for s in R.list_stacks(n)}
for g in REGISTRY.values():
    for s in g.stacks:
        check(f"guardrail {g.id}: stack '{s}' exists for an agent it names",
              any(s in R.list_stacks(a) for a in g.sites), (s, list(g.sites)))

print("\n== 6. collaboration == the choreography ==")
from a2a.choreography import CHOREOGRAPHY  # noqa: E402
owner = {}
for name, role in roles.items():
    for event, handler in role.listens.items():
        names = [h.__name__ for h in CHOREOGRAPHY.get(event, [])]
        check(f"{name}: listens {event} → {handler} is wired", handler in names, names)
        owner.setdefault(handler, []).append(name)
for event, handlers in CHOREOGRAPHY.items():
    for h in handlers:
        check(f"handler {h.__name__} ({event}) has exactly one owner", len(owner.get(h.__name__, [])) == 1,
              owner.get(h.__name__))


def emitted(fn, _seen=None):
    """The events `fn` makes — its own make_event calls and those of the module's private helpers it
    calls (OLY-73: a release handler hands off to _release_candidate / _to_candidate)."""
    _seen = _seen if _seen is not None else set()
    if fn in _seen:
        return set()
    _seen.add(fn)
    found = set()
    mod = sys.modules.get(fn.__module__)
    for node in ast.walk(ast.parse(inspect.getsource(fn).lstrip())):
        name = getattr(getattr(node, "func", None), "id", "") if isinstance(node, ast.Call) else ""
        if name.startswith("_") and mod is not None and callable(getattr(mod, name, None)) \
                and getattr(getattr(mod, name), "__module__", "") == fn.__module__:
            found |= emitted(getattr(mod, name), _seen)
    for node in ast.walk(ast.parse(inspect.getsource(fn).lstrip())):
        if (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "make_event"
                and node.args and isinstance(node.args[0], ast.Constant)):
            found.add(node.args[0].value)
        if (isinstance(node, ast.IfExp)):          # make_event("a" if x else "b", …)
            pass
    for node in ast.walk(ast.parse(inspect.getsource(fn).lstrip())):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "make_event" and node.args \
                and isinstance(node.args[0], ast.IfExp):
            for side in (node.args[0].body, node.args[0].orelse):
                if isinstance(side, ast.Constant):
                    found.add(side.value)
    return found


all_emitted = set()
handlers_by_name = {h.__name__: h for hs in CHOREOGRAPHY.values() for h in hs}
for name, role in roles.items():
    real = set()
    for handler in role.listens.values():
        if handler in handlers_by_name:
            real |= emitted(handlers_by_name[handler])
    all_emitted |= real
    check(f"{name}: emits == what its handlers make_event", set(role.emits) == real,
          {"declared": sorted(role.emits), "real": sorted(real)})
dangling = sorted(e for e in all_emitted if e not in CHOREOGRAPHY and e not in TERMINAL_EVENTS)
check("every emitted event is handled or terminal", not dangling, dangling)
orphans = sorted(e for e in CHOREOGRAPHY if e not in all_emitted and e not in ENTRY_EVENTS)
check("every handled event is emitted by someone or is an entry event", not orphans, orphans)

print("\n== 7. artifacts have producers and consumers ==")
produced = {p["artifact"] for r in roles.values() for p in r.produces} | set(R.EXTERNAL_PRODUCERS)
consumed = {c["artifact"] for r in roles.values() for c in r.consumes}
check("every consumed artifact is produced by someone", not (consumed - produced),
      sorted(consumed - produced))
check("every produced artifact is consumed or a final deliverable",
      not (produced - consumed - TERMINAL_ARTIFACTS - set(R.EXTERNAL_PRODUCERS)),
      sorted(produced - consumed - TERMINAL_ARTIFACTS - set(R.EXTERNAL_PRODUCERS)))

print("\n== 8. scripts are runnable ==")
for name, role in roles.items():
    for s in role.scripts:
        parts = s["run"].split()
        if parts[:2] == ["python", "-m"]:
            spec = importlib.util.find_spec(parts[2])
            ok = spec is not None and "__main__" in open(spec.origin, encoding="utf-8").read()
        else:
            path = os.path.join(ROOT, parts[1])
            ok = os.path.isfile(path) and "__main__" in open(path, encoding="utf-8").read()
        check(f"{name}: script `{s['run']}` runs", ok)
        check(f"{name}: script `{s['run'][:40]}` says who runs it and why",
              s.get("by") in ("agent", "human", "daemon", "chain") and bool(s.get("for")))

print("\n== 9. a tool the role does not grant is refused by code, and does not run ==")
import dataclasses  # noqa: E402
heph = modules["Hephaestus"]
real_role = R.load_role("Hephaestus")
narrow = dataclasses.replace(real_role, tools=[t for t in real_role.tools if t != "list_files"])
ran = []
orig_tool, orig_load = heph.TOOLS["list_files"], R.load_role
heph.TOOLS["list_files"] = lambda *a, **k: ran.append(1) or "listed"
R.load_role = lambda agent: narrow if agent == "Hephaestus" else orig_load(agent)
from core.guard_runtime import run_tool  # noqa: E402  (the dispatch path every agent uses)
try:
    res = run_tool("Hephaestus", "list_files", {"directory": "."}, heph.execute_tool_dynamic)
finally:
    R.load_role = orig_load
check("refused with the role named", not res["success"] and "not granted to Hephaestus" in res["output"],
      res)
check("the tool did not run", ran == [])
res = run_tool("Hephaestus", "list_files", {"directory": "."}, heph.execute_tool_dynamic)
heph.TOOLS["list_files"] = orig_tool
check("with the real role the same call runs", ran == [1], res)

print("\n== 9b. the active stack decides which stack tools run ==")
os.environ["ARTEMIS_STACK"] = "playwright"
check("playwright: run_robot_test refused, naming the stack",
      "belongs to another stack" in R.refuse_undeclared_tool("Artemis", "run_robot_test"))
check("playwright: run_project_checks allowed", R.refuse_undeclared_tool("Artemis", "run_project_checks") == "")
check("playwright card shows the playwright guard, not the robot one",
      "playwright test --list" in R.render_role_card(R.load_role("Artemis"), "playwright")
      and "robot --dryrun" not in R.render_role_card(R.load_role("Artemis"), "playwright"))
os.environ["ARTEMIS_STACK"] = "robot-framework"
check("robot: run_robot_test allowed", R.refuse_undeclared_tool("Artemis", "run_robot_test") == "")
os.environ.pop("ARTEMIS_STACK")
check("browser_run_code_unsafe refused for everyone",
      all("never granted" in R.refuse_undeclared_tool(n, "browser_run_code_unsafe") for n in roles))
orig_decl = R._declared_stacks
R._declared_stacks = lambda key: {"e2e": "playwright", "app": "godot-node"} if key == "SOB2-7" else {}
try:
    check("stack_for reads the repo's declaration", R.stack_for("Artemis", "SOB2-7") == "playwright")
    check("undeclared project keeps the role default", R.stack_for("Artemis", "PLRS-7") == "robot-framework")
    check("a declared stack with no skills is returned (neutral layers only)",
          R.stack_for("Hephaestus", "SOB2-7") == "godot-node")
    p = modules["Hephaestus"].build_system_prompt("godot-node")
    check("…and its prompt carries no python-fastapi slot",
          not any(t.splitlines()[0] in p for t in R.load_stack("Hephaestus", "python-fastapi").files.values() if t))
    check("…but keeps the neutral protocol and principles",
          "SAFE CONTENT WRITING PROTOCOL" in p and "ENGINEERING PRINCIPLES" in p)
finally:
    R._declared_stacks = orig_decl

print("\n== 10. Apollo: prose with no action ends at the cap, answer attached ==")
apollo = modules["Apollo"]
settings.CURRENT_AGENT_NAME = "Apollo"
replies = ["The answer is 42.", "As I said, 42.", "42."]
calls = []
apollo.query_qwen_with_retry = lambda history, **kw: calls.append(history) or replies[len(calls) - 1]
out = apollo.run_apollo_task("what is the answer?", job_id="role_eval_apollo")
check("ended after 3 turns, not 15", len(calls) == 3, len(calls))
check("result says Stalled and carries the last reply", str(out).startswith("❌ Stalled: 3")
      and "42." in str(out), out)
check("each re-ask told the model how to deliver the answer",
      any("task_complete" in m["content"] for m in calls[1] if m["role"] == "user"))

print()
print("%d passed, %d failed" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
