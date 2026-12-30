"""Role files — `agents/<agent>/role.md` is the one place an agent's identity is declared (1 Nov 2026).

The chain an agent follows, and where each link now lives:

    role.md frontmatter      who it is, its AIDLC stage, mission, duties, budget
    role.md body             the opening of its system prompt (identity, verbatim; `{stack_label}`
                             is filled in from the active stack)
    + role card              generated from the frontmatter: what it receives and from whom,
                             what it delivers and to whom, its tools, the guardrails that will
                             refuse it — so the model knows its place in the team
    + shared skills          stack-neutral engineering principles (skills/shared/*.md), always on
    skills/*.md              its stack-NEUTRAL business rules (declared in `skills:`)
    skills/stacks/<stack>/   the rules, prompt slots and tools that belong to ONE stack
                             (python-fastapi, robot-framework, playwright, …) — chosen per card by
                             the target repo's `.olympus/project.json` `stack` (see stack_for)
    tools:                   what it may call — ENFORCED by refuse_undeclared_tool() in every
                             agent's execute_tool_dynamic; a tool a stack claims is granted only
                             while that stack is active
    scripts:                 the CLIs that run checks for/around it (repo gates, drift sweeps…)
    guardrails:              ids from core/guardrails.py — each one a refusal made by code
    consumes / produces      the artifacts it hands across the team
    listens / emits          its wiring in a2a/choreography.py

Three prompt layers, so the role carries no language or framework (user, 1 Nov 2026):
  role (identity + card)  ·  shared engineering principles  ·  stack skills of the project.
The default stack keeps payment / PLRS exactly as before: with ROLE_CARD=0 (card + shared
principles off) every assembled prompt is byte-identical to the pre-refactor one.

evals/test_role_files.py checks every link against the code it describes, and tools/aidlc_map.py
renders the whole team from these files.
"""
import json
import logging
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Dict, List, Optional

logger = logging.getLogger("Roles")

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENTS_DIR = os.path.join(ROOT_DIR, "agents")
SHARED_SKILLS_DIR = os.path.join(ROOT_DIR, "skills", "shared")
STAGES = ("inception", "construction", "operations", "always-on")
RUNTIMES = ("llm-loop", "judge", "deterministic")
STACK_AXES = ("app", "e2e")
# artifacts that come from outside the agent team
EXTERNAL_PRODUCERS = {"jira_ticket": "a human, in Jira", "pr_merge": "a human, on GitHub"}
# never granted to any agent under any stack, whatever a role or stack file says. A tool that
# runs arbitrary code inside a browser is an unsandboxed executor wearing a test tool's name.
NEVER_GRANT = ("browser_run_code_unsafe",)


@dataclass
class Role:
    name: str
    title: str
    stage: str
    runtime: str
    mission: str
    duties: List[str]
    entry: str
    budget: Dict
    skills: List[str]
    tools: List[str]
    scripts: List[Dict]
    guardrails: List[str]
    consumes: List[Dict]
    produces: List[Dict]
    listens: Dict[str, str]
    emits: List[str]
    body: str
    stack: Dict = field(default_factory=dict)          # {axis: app|e2e, default: <stack>}
    shared_skills: List[str] = field(default_factory=list)
    path: str = ""
    extra: Dict = field(default_factory=dict)

    @property
    def identity(self) -> str:
        """The body as it opens the system prompt (trailing newlines are the prompt's, not ours)."""
        return self.body.rstrip("\n")


@dataclass
class Stack:
    name: str
    label: str
    tools: List[str]
    files: Dict[str, str]              # slot filename -> text (stripped, like every skill)
    routing: str = ""
    extra: Dict = field(default_factory=dict)


_FRONT = re.compile(r"\A---\n(.*?)\n---\n(.*)\Z", re.DOTALL)


def role_path(agent: str) -> str:
    return os.path.join(AGENTS_DIR, agent.lower(), "role.md")


def parse_role(text: str, path: str = "") -> Role:
    import yaml
    text = text.replace("\r\n", "\n")
    m = _FRONT.match(text)
    if not m:
        raise ValueError(f"{path}: a role file starts with a --- frontmatter block")
    meta = yaml.safe_load(m.group(1)) or {}
    known = {f for f in Role.__dataclass_fields__} - {"body", "path", "extra"}
    missing = [k for k in ("name", "title", "stage", "runtime", "mission", "entry") if not meta.get(k)]
    if missing:
        raise ValueError(f"{path}: missing {missing}")
    if meta["stage"] not in STAGES:
        raise ValueError(f"{path}: stage must be one of {STAGES}")
    if meta["runtime"] not in RUNTIMES:
        raise ValueError(f"{path}: runtime must be one of {RUNTIMES}")
    kw = {k: meta.get(k) for k in known}
    for k, empty in (("duties", []), ("budget", {}), ("skills", []), ("tools", []),
                     ("scripts", []), ("guardrails", []), ("consumes", []), ("produces", []),
                     ("listens", {}), ("emits", []), ("stack", {}), ("shared_skills", [])):
        if kw.get(k) is None:
            kw[k] = empty
    if kw["stack"] and kw["stack"].get("axis") not in STACK_AXES:
        raise ValueError(f"{path}: stack.axis must be one of {STACK_AXES}")
    return Role(**kw, body=m.group(2), path=path,
                extra={k: v for k, v in meta.items() if k not in known})


@lru_cache(maxsize=None)
def load_role(agent: str) -> Role:
    path = role_path(agent)
    with open(path, encoding="utf-8") as f:
        return parse_role(f.read(), path)


def all_roles() -> List[Role]:
    out = []
    for d in sorted(os.listdir(AGENTS_DIR)):
        if os.path.isfile(os.path.join(AGENTS_DIR, d, "role.md")):
            out.append(load_role(d.capitalize() if d.islower() else d))
    return out


# ─────────────────────────────────────────────────────────────── skills and stacks
def _read_md(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        # normalize CRLF — git autocrlf on Windows may convert on checkout
        return f.read().replace("\r\n", "\n").strip()


def stacks_dir(agent: str) -> str:
    return os.path.join(AGENTS_DIR, agent.lower(), "skills", "stacks")


def list_stacks(agent: str) -> List[str]:
    d = stacks_dir(agent)
    return sorted(s for s in os.listdir(d) if os.path.isfile(os.path.join(d, s, "stack.yaml"))) \
        if os.path.isdir(d) else []


@lru_cache(maxsize=None)
def load_stack(agent: str, stack: str) -> Optional[Stack]:
    """The stack's slot files, tools and routing — None when the agent has no such stack."""
    import yaml
    d = os.path.join(stacks_dir(agent), stack or "")
    meta_path = os.path.join(d, "stack.yaml")
    if not stack or not os.path.isfile(meta_path):
        return None
    with open(meta_path, encoding="utf-8") as f:
        meta = yaml.safe_load(f.read().replace("\r\n", "\n")) or {}
    files = {fn: _read_md(os.path.join(d, fn)) for fn in sorted(os.listdir(d)) if fn.endswith(".md")}
    return Stack(name=stack, label=str(meta.get("label") or stack), tools=list(meta.get("tools") or []),
                 files=files, routing=str(meta.get("routing") or ""),
                 extra={k: v for k, v in meta.items() if k not in ("label", "tools", "routing")})


class _Slots(dict):
    """Skill texts keyed by filename. A prompt slot the active stack does not fill is empty —
    a Playwright suite has no Robot cheatsheet to insert, and that is the point."""

    def __missing__(self, key):
        return ""


def skill_texts(agent: str, stack: str = None) -> Dict[str, str]:
    """Neutral skills (role.md `skills:`) merged with the active stack's slot files."""
    role = load_role(agent)
    out = _Slots()
    sdir = os.path.join(AGENTS_DIR, agent.lower(), "skills")
    for fn in role.skills:
        out[fn] = _read_md(os.path.join(sdir, fn))
    st = load_stack(agent, stack) if stack else None
    if st:
        out.update(st.files)
    return out


def joined_skills(agent: str, stack: str = None) -> str:
    """Neutral + stack skills in filename order, blank-line joined (Athena/Prometheus style)."""
    texts = skill_texts(agent, stack)
    return "\n\n".join(texts[k] for k in sorted(texts) if texts[k])


def shared_skill_texts(agent: str) -> List[str]:
    return [_read_md(os.path.join(SHARED_SKILLS_DIR, fn)) for fn in load_role(agent).shared_skills]


# ─────────────────────────────────────────────────────────────── which stack is active
_DECLARED_CACHE: Dict[str, Dict] = {}


_PROJECT_CACHE: Dict[str, Dict] = {}


def declared_project(issue_key: str) -> Dict:
    """The card's project repo `.olympus/project.json` as a dict ({} when there is none), read
    through git like _declared_stacks — for agents that live in ANOTHER repo (Artemis, Athena in
    the QA repo) and still need what the project says about itself."""
    key = (issue_key or "").strip().upper()
    if not key:
        return {}
    if key not in _PROJECT_CACHE:
        _declared_stacks(key)
    return _PROJECT_CACHE.get(key, {})


def _declared_stacks(issue_key: str) -> Dict:
    """`stack` from the card's project repo `.olympus/project.json`, read through git
    (origin/main of a dev clone that already exists — Hephaestus's, else Prometheus's). No
    checkout, no clone: a missing clone means "not declared". One `git fetch origin main` per
    process (refs only, the working tree is never touched — the same read contract_store does):
    without it the ref is as old as that agent's last round, and ONODE-2's Artemis read a
    project.json from before `qa` was declared and put its suite where no gate would run it."""
    key = (issue_key or "").strip().upper()
    if not key:
        return {}
    if key in _DECLARED_CACHE:
        return _DECLARED_CACHE[key]
    from core.config import settings
    found = {}
    for agent in ("Hephaestus", "Prometheus"):
        ws = settings.workspace_for(agent, key)
        if not os.path.isdir(os.path.join(ws, ".git")):
            continue
        text = ""
        try:
            from core.tools.git_ops import run_git_cmd
            run_git_cmd("git fetch --quiet origin main", cwd=ws, timeout=60, check=False)
            text = run_git_cmd('git show "origin/main:.olympus/project.json"', cwd=ws, check=False)
        except Exception:  # noqa: BLE001
            text = ""
        if not str(text or "").strip():
            p = os.path.join(ws, ".olympus", "project.json")
            text = open(p, encoding="utf-8").read() if os.path.isfile(p) else ""
        try:
            data = json.loads(text) if str(text).strip() else {}
        except ValueError:
            logger.warning(f"{ws}: .olympus/project.json is not valid JSON — stack not declared")
            data = {}
        # a monorepo answers as THIS card's app (core/tools/project_manifest.for_card)
        from core.tools.project_manifest import for_card
        data = for_card(data, key)
        st = data.get("stack") if isinstance(data, dict) else None
        if isinstance(st, dict):
            found = {k: v for k, v in st.items() if isinstance(v, str) and v}
        _PROJECT_CACHE[key] = data if isinstance(data, dict) else {}
        break
    _DECLARED_CACHE[key] = found
    return found


def forget_declared(issue_key: str = None) -> None:
    """Drop the cached declaration for a card (all cards when None). Called once the card's
    clone exists or was refreshed: a first round on a NEW repo has no clone when the round
    starts, so the first lookup honestly answers "not declared" — and that answer must not
    outlive the checkout that proves otherwise (ONODE-1, 2 Nov 2026)."""
    if issue_key is None:
        _DECLARED_CACHE.clear()
        _PROJECT_CACHE.clear()
    else:
        _DECLARED_CACHE.pop((issue_key or "").strip().upper(), None)
        _PROJECT_CACHE.pop((issue_key or "").strip().upper(), None)


def stack_for(agent: str, issue_key: str = None) -> Optional[str]:
    """The stack this agent works in for this card (None for an agent with no stack axis).

    Order: <AGENT>_STACK env → the repo's `.olympus/project.json` `stack.<axis>` → the role's
    default. The issue key comes from the argument or the run's context (tag_run_from_task).
    A declared stack the agent has no skills for is still returned — the prompt then carries the
    neutral layers only, which is honest, instead of another project's rules."""
    role = load_role(agent)
    if not role.stack:
        return None
    env = (os.getenv(f"{agent.upper()}_STACK") or "").strip()
    if env:
        return env
    if issue_key is None:
        try:
            from core.agent_context import get_issue_key
            issue_key = get_issue_key()
        except Exception:  # noqa: BLE001
            issue_key = None
    declared = _declared_stacks(issue_key).get(role.stack["axis"]) if issue_key else None
    if declared:
        if declared not in list_stacks(agent):
            logger.warning(f"{agent}: the repo declares stack '{declared}' but agents/{agent.lower()}/"
                           f"skills/stacks/{declared}/ does not exist — neutral layers only")
        return declared
    return role.stack.get("default")


def stack_for_task(agent: str, task: str) -> Optional[str]:
    from core.ticket_key import TICKET_KEY
    m = re.search(TICKET_KEY, str(task or "").upper())
    return stack_for(agent, m.group(0) if m else None)


def stack_scoped_tools(agent: str) -> set:
    """Tools some stack of this agent claims — granted only while that stack is active."""
    out = set()
    for s in list_stacks(agent):
        out |= set(load_stack(agent, s).tools)
    return out


def effective_tools(agent: str, stack: str = None) -> List[str]:
    """role.tools in their declared order, minus the tools other stacks claim, minus NEVER_GRANT."""
    role = load_role(agent)
    scoped = stack_scoped_tools(agent)
    st = load_stack(agent, stack) if stack else None
    mine = set(st.tools) if st else set()
    return [t for t in role.tools if t not in NEVER_GRANT and (t not in scoped or t in mine)]


# ─────────────────────────────────────────────────────────────── runtime enforcement
def refuse_undeclared_tool(agent: str, action: str) -> str:
    """'' when `agent`'s role grants `action` under the active stack, else the refusal.

    Called first thing in every agent's execute_tool_dynamic. A tool registered in code but not
    granted is a capability the agent does not have — the role file (and the project's stack)
    decides, and this is where that decision is executed rather than merely written down.
    A role file that is MISSING means no Olympus agent (nothing declared, nothing refused); one that
    is present but cannot be read REFUSES every tool (OLY-61, 30 Dec 2026 — it used to fail open,
    so a YAML typo in role.md granted the agent every registered tool)."""
    if action in NEVER_GRANT:
        return (f"❌ REFUSED: '{action}' is never granted to any Olympus agent — it executes "
                f"arbitrary code. Write the test as a script and run it through the project's "
                f"declared runner instead.")
    try:
        stack = stack_for(agent)
    except Exception:  # noqa: BLE001 — an unreadable project manifest = the role's default stack
        stack = None
    try:
        role = load_role(agent)
        allowed = effective_tools(agent, stack)
    except Exception as e:  # noqa: BLE001
        if not os.path.isfile(role_path(agent)):
            return ""
        return (f"🛑 REFUSED (fail-closed): {agent}'s role file (agents/{agent.lower()}/role.md) "
                f"cannot be read ({type(e).__name__}: {str(e)[:160]}), so no tool can be checked against "
                f"it and none runs. This is the platform's fault, not yours: report it in your summary.")
    if action in allowed:
        return ""
    why = (f" ('{action}' belongs to another stack; this card's stack is '{stack}')"
           if action in role.tools else "")
    return (f"❌ REFUSED: '{action}' is not granted to {agent}{why} — your role file "
            f"(agents/{agent.lower()}/role.md) grants only: {', '.join(allowed)}. "
            f"Use one of those. If the task truly needs '{action}', say so in your completion "
            f"summary; do not try to reach it another way.")


# ─────────────────────────────────────────────────────────────── the role card
def _who_produces(artifact: str, exclude: str = "") -> List[str]:
    if artifact in EXTERNAL_PRODUCERS:
        return [EXTERNAL_PRODUCERS[artifact]]
    return [r.name for r in all_roles()
            if r.name != exclude and any(p.get("artifact") == artifact for p in r.produces)]


def _who_consumes(artifact: str, exclude: str = "") -> List[str]:
    return [r.name for r in all_roles()
            if r.name != exclude and any(c.get("artifact") == artifact for c in r.consumes)]


_TOKEN = re.compile(r"\{stack:([a-z_]+)\}")


def stack_vars(agent: str, stack: str = None) -> Dict[str, str]:
    """`{stack:<name>}` values: `label` plus the stack.yaml `vars:` map."""
    st = load_stack(agent, stack) if stack else None
    out = {"label": st.label if st else (stack or "")}
    # the language the stack's code is in (core/toolchain.py) — "Software" when the stack has
    # no folder, so a declared-but-unknown stack never gets another stack's identity
    tc = st.extra.get("toolchain") if st else None
    out["language"] = str((tc or {}).get("language") or "Software")
    if st and isinstance(st.extra.get("vars"), dict):
        out.update({k: str(v) for k, v in st.extra["vars"].items()})
    return out


def fill(text: str, values: Dict[str, str]) -> str:
    """Replace `{stack:<name>}` tokens; an unknown token is left visible so the eval catches it."""
    return _TOKEN.sub(lambda m: values.get(m.group(1), m.group(0)), str(text))


def render_role_card(role: Role, stack: str = None) -> str:
    from core.guardrails import REGISTRY, applies
    if stack is None and role.stack:
        stack = role.stack.get("default")
    v = stack_vars(role.name, stack)
    lines = [f"*** 🪪 ROLE CARD — generated from agents/{role.name.lower()}/role.md ***",
             f"AIDLC stage: {role.stage.capitalize()} · Role: {role.title}"]
    if stack and stack != (role.stack or {}).get("default"):
        lines.append(f"Project stack: {stack}")
    lines.append(f"Mission: {fill(role.mission.strip(), v)}")
    if role.duties:
        lines.append("Your duties:")
        lines += [f"  - {fill(d, v)}" for d in role.duties]
    if role.consumes:
        lines.append("You receive:")
        for c in role.consumes:
            src = c.get("from") or ", ".join(_who_produces(c["artifact"], role.name)) or "?"
            via = f" — via {fill(c['via'], v)}" if c.get("via") else ""
            lines.append(f"  - {c['artifact']} from {src}{via}")
    if role.produces:
        lines.append("You deliver:")
        for p in role.produces:
            to = ", ".join(_who_consumes(p["artifact"], role.name)) or "the human at the merge button"
            where = f" ({fill(p['where'], v)})" if p.get("where") else ""
            lines.append(f"  - {p['artifact']}{where} → used by {to}")
    tools = effective_tools(role.name, stack) if role.tools else []
    if tools:
        lines.append(f"Your tools (anything else is refused by code): {', '.join(tools)}")
    rules = [REGISTRY[g].rule for g in role.guardrails
             if g in REGISTRY and applies(REGISTRY[g], stack)]
    if rules:
        lines.append("Guardrails enforced in CODE — they will refuse an action. Read the refusal: "
                     "it names the allowed route. Do not try to get around one:")
        lines += [f"  - {r}" for r in rules]
    return "\n".join(lines)


def role_card_enabled() -> bool:
    return str(os.getenv("ROLE_CARD", "1")).strip().lower() not in ("0", "false", "no", "off")


def identity_for(agent: str, stack: str = None) -> str:
    return fill(load_role(agent).identity, stack_vars(agent, stack))


_STEERING_CACHE: Dict[tuple, str] = {}


def project_steering(agent: str, issue_key: str = None) -> str:
    """The TEAM's own words for this agent — `.olympus/steering/all.md` and
    `.olympus/steering/<agent>.md` in the card's project repo (origin/main of a dev clone, read
    through git like the manifest; no checkout). Business vocabulary, conventions, rules this team
    holds that Olympus cannot know. "" when the project has none (7 Nov 2026).

    Kiro's per-workspace steering files and AWS AI-DLC's repo rule files are the same idea: the
    repo, not the tool, says how this team works. Steering is ADVICE in the prompt; a rule the team
    wants ENFORCED is a guardrail plus a project policy (core/policy)."""
    key = (issue_key or "").strip().upper()
    if not key:
        try:
            from core.agent_context import get_issue_key
            key = str(get_issue_key() or "").strip().upper()
        except Exception:  # noqa: BLE001
            key = ""
    if not key:
        return ""
    ck = (agent.lower(), key)
    if ck in _STEERING_CACHE:
        return _STEERING_CACHE[ck]
    from core.config import settings
    limit = int(os.getenv("STEERING_MAX_CHARS", "6000") or 6000)
    parts = []
    for owner in ("Hephaestus", "Prometheus"):
        ws = settings.workspace_for(owner, key)
        if not os.path.isdir(os.path.join(ws, ".git")):
            continue
        from core.tools.git_ops import run_git_cmd
        for name in ("all.md", f"{agent.lower()}.md"):
            text = str(run_git_cmd(f'git show "origin/main:.olympus/steering/{name}"', cwd=ws, check=False) or "")
            if not text.strip() or text.startswith("fatal"):
                continue
            if len(text) > limit:
                text = text[:limit] + f"\n… (.olympus/steering/{name} is longer than STEERING_MAX_CHARS={limit}; the rest is not shown)"
            parts.append(f"### .olympus/steering/{name}\n{text.strip()}")
        break
    out = ("*** 🧭 THIS TEAM'S STEERING (the project repo's own conventions — follow them; where they "
           "contradict a general rule above, the team's wins unless a guardrail refuses) ***\n"
           + "\n\n".join(parts)) if parts else ""
    _STEERING_CACHE[ck] = out
    return out


def prompt_head(agent: str, stack: str = None) -> str:
    """What opens the agent's system prompt: its identity (role.md body) and, unless ROLE_CARD=0,
    the generated role card and the shared engineering principles right under it."""
    role = load_role(agent)
    if stack is None and role.stack:
        stack = role.stack.get("default")
    head = identity_for(agent, stack)
    if not role_card_enabled():
        return head
    parts = [head, render_role_card(role, stack)] + shared_skill_texts(agent)
    try:
        parts.append(project_steering(agent))
    except Exception:  # noqa: BLE001 — steering is advice; failing to read it never stops a round
        pass
    return "\n\n".join(p for p in parts if p)
