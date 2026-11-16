# -*- coding: utf-8 -*-
"""How strictly a guardrail applies to a project — the team's switch (7 Nov 2026).

Olympus ships its guardrails ON. A team that adopts it meets work Olympus never saw: different
business rules, a lighter process, a stack with other habits. Before this module the only way to
relax a rule was to edit Olympus's code — a fix for one project became every team's constraint.
Now every registered guardrail has a MODE per project:

    enforce   the rule refuses (the default for everything)
    advisory  the rule speaks — its refusal becomes a note the agent reads — but does not stop
    off       the rule does not run for this project

Resolution, first hit wins:
    1. env  OLYMPUS_POLICY_<ID>   (this machine; `.` and `-` → `_`, upper-case) — an emergency switch
    2. the project repo's `.olympus/project.json`  "policy": {"<guardrail id>": "<mode>"}
       and a group key: "policy": {"revision.*": "advisory"} applies to every id with that prefix
    3. the guardrail's own default (enforce)

PLATFORM INVARIANTS cannot be lowered by a project: they protect the machine, the secrets, the
other teams and the evidence (`INVARIANTS` below). A project asking for one of them gets
`enforce` and a warning — the request is ignored, loudly.

The idea is not new: AWS's AI-DLC keeps its workflow as rule files a team edits in its repo, Kiro
loads per-workspace steering over global defaults, GitHub Spec Kit keeps a project
"constitution", and policy-as-code tools grade each policy enforced / advisory. Olympus keeps the
rule in code (so it is a CHECK, not a hope) and lets the repo choose how hard it bites.
"""
import logging
import os
from typing import Optional

logger = logging.getLogger("Policy")

MODES = ("enforce", "advisory", "off")

# What no project can switch off. Every one guards something outside the card itself.
INVARIANTS = frozenset({
    "runtime.token_cap",              # spending
    "runtime.role_tools",             # an agent only has the tools its role grants
    "tool.no_push_protected",         # nobody pushes to main
    "tool.push_never_overwrites",     # nobody forces a push over someone else's commits
    "tool.dangerous_command",         # the machine
    "tool.visual_baseline_immutable", # a changed baseline is a person's call
    "security.close_requires_replay", # a finding closes on evidence
    "security.dismiss_not_reachable", # …and is not dismissed while the attacker can reproduce it
    "tool.untrusted_fenced",          # card text never speaks as the operator
})


def _env_key(gid: str) -> str:
    return "OLYMPUS_POLICY_" + "".join(c if c.isalnum() else "_" for c in gid).upper()


def _project_policy(issue_key: Optional[str]) -> dict:
    if not issue_key:
        try:
            from core.agent_context import get_issue_key
            issue_key = get_issue_key()
        except Exception:  # noqa: BLE001
            issue_key = None
    if not issue_key:
        return {}
    try:
        from core.roles import declared_project
        pol = declared_project(issue_key).get("policy")
    except Exception:  # noqa: BLE001 — an unreadable manifest is the default, never a crash
        return {}
    return pol if isinstance(pol, dict) else {}


def mode_for(gid: str, issue_key: Optional[str] = None, default: str = "enforce") -> str:
    """The mode of guardrail `gid` for the card's project — see the module docstring."""
    env = (os.getenv(_env_key(gid)) or "").strip().lower()
    chosen, source = None, None
    if env in MODES:
        chosen, source = env, "env"
    else:
        pol = _project_policy(issue_key)
        val = str(pol.get(gid) or "").strip().lower()
        if val not in MODES:
            # the longest matching group key: "revision.*" covers "revision.ids_stable"
            groups = sorted((k for k in pol if isinstance(k, str) and k.endswith("*") and gid.startswith(k[:-1])),
                            key=len, reverse=True)
            val = str(pol.get(groups[0]) or "").strip().lower() if groups else ""
        if val in MODES:
            chosen, source = val, "project"
    if chosen is None:
        return default
    if gid in INVARIANTS and chosen != "enforce":
        logger.warning(f"⚠️ policy: {gid} is a platform invariant — '{chosen}' from the {source} is ignored")
        return "enforce"
    return chosen
