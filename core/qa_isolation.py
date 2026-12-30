# -*- coding: utf-8 -*-
"""A contract's QA-isolation claims are true of the QA compose — checked where the contract is WRITTEN.

`shared_state[].qa_isolation` says how the parallel functional suite stays independent of state the
service keeps ("the QA compose sets PASSES_GET_RATE_LIMIT_MAX high"), and `qa_env` names what QA runs
with. Hermes checked both against the compose it deploys (deploy.qa_isolation, 7 Nov 2026) — AFTER the
code had merged. ONODE-106 (29 Dec 2026): a revision wrote "a high RATE_LIMIT value"; no such variable
exists (the compose sets PASSES_GET_RATE_LIMIT_MAX, as ONODE-72/102/104 name it). Every gate passed, the
PR merged, Liquibase ran, and the deploy halted on a word — main red until another design round. The
same check now runs at Prometheus's save against the compose on the project's origin/main
(contract.qa_isolation_set, OLY-57); Hermes keeps his, on the file he really deploys.
"""
import os
import re

# A real setting is UPPER_SNAKE with at least one underscore. ONODE-35 (8 Nov 2026): a bare `MAX`
# in prose ("the MAX=0 kill switch") was read as a setting the compose lacked.
_ENV_NAME = r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+"
_ENV_CLAIM = re.compile(r"(?<![\w-])(" + _ENV_NAME + r")\s*=\s*([\w.\-]+)")
_ENV_MENTION = re.compile(r"(?<![\w-])(" + _ENV_NAME + r")(?![\w-])")
# A bare name is a claim only where its sentence SETS something and the name comes after the verb
# (OLY-60, 30 Dec 2026). ONODE-15's "QA proves only the timeout path (mock gateway slower than
# PAYMENT_GATEWAY_TIMEOUT_MS -> 502)" names a variable to explain a test, and the gate read it as a
# setting the compose lacked — a revision of ONODE-15 would have been refused, and Hermes would halt.
_SET_VERB = re.compile(r"\b(?:sets?|setting|raises?|raised|lifts?|lifted|configur\w*|overrides?|"
                       r"exports?|pins?|pinned)\b", re.I)
_SENTENCE = re.compile(r"(?<=[.;!?])\s+|\n+")


def _set_mentions(text: str):
    """UPPER_SNAKE names a sentence claims to set ("sets X and Y high"), in order."""
    for sentence in _SENTENCE.split(text or ""):
        verb = _SET_VERB.search(sentence)
        if not verb:
            continue
        for m in _ENV_MENTION.finditer(sentence):
            if m.start() > verb.start():
                yield m.group(1)


def gaps(contract: dict, compose_text: str, compose_name: str = "the QA compose") -> list:
    """Every qa_isolation claim / qa_env variable the compose text does not set ([] = all hold, or
    nothing claimed, or no compose text to judge)."""
    claims, named = [], set()
    for s in (contract or {}).get("shared_state") or []:
        if isinstance(s, dict):
            text = str(s.get("qa_isolation") or "")
            what = str(s.get("what") or "")[:60]
            for m in _ENV_CLAIM.finditer(text):
                claims.append((m.group(1), m.group(2), what))
                named.add(m.group(1))
            # a variable the claim NAMES without a value ("sets X and Y high enough") is a claim
            # about the compose too: it must set it, whatever value it picks
            for name in _set_mentions(text):
                if name not in named:
                    claims.append((name, None, what))
                    named.add(name)
    # `qa_env` (ONODE-42, 9 Nov 2026): the configuration the card's endpoint needs to answer at
    # all — a token QA's tests send. The compose must set it TO THAT VALUE (a default is enough);
    # the value is never printed (it may be a credential).
    qa_env = (contract or {}).get("qa_env")
    qa_env = {k: v for k, v in qa_env.items() if isinstance(k, str) and isinstance(v, str)} \
        if isinstance(qa_env, dict) else {}
    if (not claims and not qa_env) or not str(compose_text or "").strip():
        return []
    text = compose_text
    out = []
    for name, value in qa_env.items():
        lines = [ln for ln in text.splitlines() if re.search(r"\b" + re.escape(name) + r"\s*[:=]", ln)]
        if not lines:
            out.append(f"{name} (qa_env) — the contract says the QA stack runs with it; "
                       f"{compose_name} never sets it, so the endpoint answers not-configured to every test")
        elif not any(value in ln for ln in lines):
            out.append(f"{name} (qa_env) — {compose_name} sets it, but not to the value the contract "
                       f"declares, so QA's tests are refused")
    claims = [c for c in claims if c[0] not in qa_env]
    for name, value, what in claims:
        if not re.search(r"\b" + re.escape(name) + r"\s*[:=]", text):
            out.append(f"{name}{'=' + value if value else ''} ({what}) — the contract says the QA stack sets it; "
                       f"{compose_name} never does, so the functional suite meets the real behaviour")
    return out


def compose_set(compose_text: str) -> list:
    """The UPPER_SNAKE variables a compose text sets (for the refusal's 'it sets: …')."""
    return sorted({m.group(1) for m in re.finditer(r"(?m)^\s*-?\s*(" + _ENV_NAME + r")\s*[:=]",
                                                   str(compose_text or ""))})


def compose_on_main(issue_key: str):
    """(text, name) of the card's QA compose as the project's origin/main has it — through the dev
    clone that already exists (Hephaestus's, else Prometheus's), never a checkout. (None, None) when
    the project declares no compose or no clone can show it: unknown is not refused (Hermes still
    checks at deploy)."""
    key = str(issue_key or "").strip().upper()
    if not key:
        return None, None
    try:
        from core.roles import declared_project
        rel = str(((declared_project(key) or {}).get("deploy") or {}).get("compose") or "").strip()
    except Exception:  # noqa: BLE001
        rel = ""
    if not rel:
        return None, None
    rel = rel.replace("\\", "/")
    if rel.startswith("./"):
        rel = rel[2:]
    from core.config import settings
    from core.tools.git_ops import run_git_cmd
    for agent in ("Hephaestus", "Prometheus"):
        ws = settings.workspace_for(agent, key)
        if not os.path.isdir(os.path.join(ws, ".git")):
            continue
        try:
            text = run_git_cmd(f'git show "origin/main:{rel}"', cwd=ws, check=False)
        except Exception:  # noqa: BLE001
            text = ""
        if str(text or "").strip():
            return str(text), os.path.basename(rel)
    return None, None


def problems(contract: dict) -> list:
    """contract.qa_isolation_set — the save-time gate (Prometheus)."""
    key = str((contract or {}).get("ticket") or "").strip().upper()
    if not key:
        try:
            from core.agent_context import get_issue_key
            key = str(get_issue_key() or "").strip().upper()
        except Exception:  # noqa: BLE001
            key = ""
    text, name = compose_on_main(key)
    if not text:
        return []
    found = gaps(contract, text, name)
    if not found:
        return []
    have = compose_set(text)
    hint = (f" — {name} on origin/main sets: {', '.join(have[:20])}" if have else "")
    return [g + hint for g in found]
