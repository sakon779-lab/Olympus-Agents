# -*- coding: utf-8 -*-
"""The Olympus team as an AIDLC map — rendered from agents/*/role.md, checked against the code.

    python -m tools.aidlc_map            # the map + findings
    python -m tools.aidlc_map --agent Hephaestus   # one role card, exactly as the model sees it

Nothing here is typed by hand: stages, missions, hand-offs and guardrails come from the role
files, and the event wiring comes from a2a/choreography.py. So the map cannot drift from the
team — evals/test_role_files.py fails first.

Findings are the engineering questions the map can answer by itself:
  - a REJECTION that leads nowhere (no handler emits a follow-up — the producer is never re-run)
  - an artifact someone consumes that no role produces
  - an agent with no guardrail of a kind its runtime needs (an llm-loop with no `loop` cap)
"""
import argparse
import ast
import inspect
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from core.roles import all_roles, load_role, render_role_card, EXTERNAL_PRODUCERS  # noqa: E402
from core.guardrails import REGISTRY  # noqa: E402

STAGE_ORDER = ["inception", "construction", "operations", "always-on"]


def _emits(fn) -> set:
    out = set()
    for node in ast.walk(ast.parse(inspect.getsource(fn).lstrip())):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "make_event" and node.args:
            a = node.args[0]
            for side in ((a.body, a.orelse) if isinstance(a, ast.IfExp) else (a,)):
                if isinstance(side, ast.Constant):
                    out.add(side.value)
    return out


def findings(roles) -> list:
    from a2a.choreography import CHOREOGRAPHY
    owner = {h: r.name for r in roles for h in r.listens.values()}
    out = []
    for event, handlers in CHOREOGRAPHY.items():
        if not event.endswith(".rejected"):
            continue
        follow = set().union(*[_emits(h) for h in handlers]) if handlers else set()
        if not follow:
            names = ", ".join(f"{h.__name__} ({owner.get(h.__name__, '?')})" for h in handlers)
            out.append(f"⚠️ dead-end rejection: `{event}` is handled by {names} but nothing is "
                       f"emitted — the producer is never asked to revise, the card just stops.")
    produced = {p["artifact"] for r in roles for p in r.produces} | set(EXTERNAL_PRODUCERS)
    for r in roles:
        for c in r.consumes:
            if c["artifact"] not in produced:
                out.append(f"⚠️ {r.name} consumes `{c['artifact']}` which no role produces")
    for r in roles:
        kinds = {REGISTRY[g].kind for g in r.guardrails if g in REGISTRY}
        if r.runtime == "llm-loop" and "loop" not in kinds:
            out.append(f"⚠️ {r.name} is an LLM loop with no `loop` guardrail — nothing ends a stuck round")
        if r.runtime == "llm-loop" and "completion" not in kinds:
            out.append(f"ℹ️ {r.name} has no `completion` guardrail — task_complete is taken at its word")
    return out


def render_map(roles) -> str:
    from a2a.choreography import CHOREOGRAPHY
    lines = ["# Olympus — AIDLC team map (from agents/*/role.md)", ""]
    for stage in STAGE_ORDER:
        group = [r for r in roles if r.stage == stage]
        if not group:
            continue
        lines.append(f"## {stage.capitalize()}")
        for r in group:
            kinds = {}
            for g in r.guardrails:
                k = REGISTRY[g].kind if g in REGISTRY else "?"
                kinds[k] = kinds.get(k, 0) + 1
            lines.append(f"- **{r.name}** — {r.title} · {r.runtime}")
            lines.append(f"  mission: {r.mission.strip()}")
            if r.listens:
                lines.append("  on: " + ", ".join(f"{e} → {h}" for e, h in r.listens.items())
                             + (f"  ⇒ emits {', '.join(r.emits)}" if r.emits else ""))
            if r.consumes:
                lines.append("  receives: " + ", ".join(c["artifact"] for c in r.consumes))
            if r.produces:
                lines.append("  delivers: " + ", ".join(p["artifact"] for p in r.produces))
            lines.append(f"  tools: {len(r.tools)} · scripts: {len(r.scripts)} · guardrails: "
                         + ", ".join(f"{k} {n}" for k, n in sorted(kinds.items())))
        lines.append("")
    lines.append("## Event flow (a2a/choreography.py)")
    owner = {h: r.name for r in roles for h in r.listens.values()}
    for event, handlers in CHOREOGRAPHY.items():
        for h in handlers:
            em = sorted(_emits(h))
            lines.append(f"  {event:<18} → {owner.get(h.__name__, '?'):<11} {h.__name__}"
                         + (f"  ⇒ {' | '.join(em)}" if em else ""))
    lines.append("")
    total = sum(len(r.guardrails) for r in roles)
    lines.append(f"{len(roles)} roles · {len(REGISTRY)} guardrails in code · {total} role↔guardrail links")
    return "\n".join(lines)


def incidents(root: str = None) -> list:
    """[{date, title, guardrails, replay, file}] from evals/incidents/*.md — the ritual: an incident
    names the rules it produced and the replay case that keeps them honest (7 Nov 2026)."""
    import glob
    import yaml
    root = root or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "evals", "incidents")
    out = []
    for p in sorted(glob.glob(os.path.join(root, "*.md"))):
        with open(p, encoding="utf-8") as f:
            text = f.read()
        if not text.startswith("---"):
            continue
        head = text.split("---", 2)[1]
        meta = yaml.safe_load(head) or {}
        out.append({"date": str(meta.get("date", "")), "title": str(meta.get("title", "")),
                    "guardrails": list(meta.get("guardrails") or []), "replay": str(meta.get("replay", "")),
                    "file": os.path.basename(p)})
    return out


def render_incidents() -> str:
    from core.guardrails import REGISTRY
    lines = ["## Incidents → rules"]
    for inc in incidents():
        lines.append(f"- {inc['date']} {inc['title']} ({inc['file']}; replay: {inc['replay'] or '—'})")
        for g in inc["guardrails"]:
            lines.append(f"    {g}" + ("" if g in REGISTRY else "   ⚠️ not in the registry"))
    return "\n".join(lines) if len(lines) > 1 else "## Incidents → rules\nnone"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--agent", help="print one role card, as the model sees it")
    ap.add_argument("--incidents", action="store_true", help="which guardrails came from which incident")
    a = ap.parse_args()
    if a.incidents:
        print(render_incidents())
        return 0
    if a.agent:
        r = load_role(a.agent)
        print(r.identity + "\n\n" + render_role_card(r))
        return 0
    roles = all_roles()
    print(render_map(roles))
    f = findings(roles)
    print("\n## Findings")
    print("\n".join(f) if f else "none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
