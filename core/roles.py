"""Role files — `agents/<agent>/role.md` is the one place an agent's identity is declared (1 Nov 2026).

The chain an agent follows, and where each link now lives:

    role.md frontmatter      who it is, its AIDLC stage, mission, duties, budget
    role.md body             the opening of its system prompt (identity, verbatim)
    + role card              generated from the frontmatter: what it receives and from whom,
                             what it delivers and to whom, its tools, the guardrails that will
                             refuse it — so the model knows its place in the team
    skills/*.md              its business rules (unchanged; declared in `skills:`)
    tools:                   what it may call — ENFORCED by refuse_undeclared_tool() in every
                             agent's execute_tool_dynamic, not by a sentence in the prompt
    scripts:                 the CLIs that run checks for/around it (repo gates, drift sweeps…)
    guardrails:              ids from core/guardrails.py — each one a refusal made by code
    consumes / produces      the artifacts it hands across the team
    listens / emits          its wiring in a2a/choreography.py

evals/test_role_files.py checks every link against the code it describes (tools vs TOOLS,
skills vs files, guardrails vs registry vs source, listens/emits vs CHOREOGRAPHY, scripts vs
modules), and tools/aidlc_map.py renders the whole team from these files.

ROLE_CARD=0 drops the generated card and gives back the exact pre-role-file prompt.
"""
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Dict, List

AGENTS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agents")
STAGES = ("inception", "construction", "operations", "always-on")
RUNTIMES = ("llm-loop", "judge", "deterministic")
# artifacts that come from outside the agent team
EXTERNAL_PRODUCERS = {"jira_ticket": "a human, in Jira", "pr_merge": "a human, on GitHub"}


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
    path: str = ""
    extra: Dict = field(default_factory=dict)

    @property
    def identity(self) -> str:
        """The body as it opens the system prompt (trailing newlines are the prompt's, not ours)."""
        return self.body.rstrip("\n")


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
                     ("listens", {}), ("emits", [])):
        if kw.get(k) is None:
            kw[k] = empty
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


# ─────────────────────────────────────────────────────────────── runtime enforcement
def refuse_undeclared_tool(agent: str, action: str) -> str:
    """'' when `agent`'s role grants `action`, else the refusal the model reads.

    Called first thing in every agent's execute_tool_dynamic. A tool registered in code but not
    granted by the role is a capability the agent does not have — the role file decides, and
    this is where that decision is executed rather than merely written down. Fails open if the
    role file cannot be read (a missing role must not take a running agent down)."""
    try:
        role = load_role(agent)
    except Exception:  # noqa: BLE001
        return ""
    if action in role.tools:
        return ""
    return (f"❌ REFUSED: '{action}' is not granted to {agent} — your role file "
            f"(agents/{agent.lower()}/role.md) grants only: {', '.join(role.tools)}. "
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


def render_role_card(role: Role) -> str:
    from core.guardrails import REGISTRY
    lines = [f"*** 🪪 ROLE CARD — generated from agents/{role.name.lower()}/role.md ***",
             f"AIDLC stage: {role.stage.capitalize()} · Role: {role.title}",
             f"Mission: {role.mission.strip()}"]
    if role.duties:
        lines.append("Your duties:")
        lines += [f"  - {d}" for d in role.duties]
    if role.consumes:
        lines.append("You receive:")
        for c in role.consumes:
            src = c.get("from") or ", ".join(_who_produces(c["artifact"], role.name)) or "?"
            via = f" — via {c['via']}" if c.get("via") else ""
            lines.append(f"  - {c['artifact']} from {src}{via}")
    if role.produces:
        lines.append("You deliver:")
        for p in role.produces:
            to = ", ".join(_who_consumes(p["artifact"], role.name)) or "the human at the merge button"
            where = f" ({p['where']})" if p.get("where") else ""
            lines.append(f"  - {p['artifact']}{where} → used by {to}")
    if role.tools:
        lines.append(f"Your tools (anything else is refused by code): {', '.join(role.tools)}")
    rules = [REGISTRY[g].rule for g in role.guardrails if g in REGISTRY]
    if rules:
        lines.append("Guardrails enforced in CODE — they will refuse an action. Read the refusal: "
                     "it names the allowed route. Do not try to get around one:")
        lines += [f"  - {r}" for r in rules]
    return "\n".join(lines)


def role_card_enabled() -> bool:
    return str(os.getenv("ROLE_CARD", "1")).strip().lower() not in ("0", "false", "no", "off")


def prompt_head(agent: str) -> str:
    """What opens the agent's system prompt: its identity (role.md body) and, unless ROLE_CARD=0,
    the generated role card right under it."""
    role = load_role(agent)
    if not role_card_enabled():
        return role.identity
    return role.identity + "\n\n" + render_role_card(role)
