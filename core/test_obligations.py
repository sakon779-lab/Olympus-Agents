"""Test obligations — what the design contract says must be PROVEN, with an id and a layer
(2 Nov 2026).

Why: a contract's worked examples, error contract and edge cases were proven twice, by people who
never compared notes. ONODE-2: Hephaestus's unit tests ran all 12 worked examples, and Athena's 18-row CSV
ran 8 of them again plus 10 validation rows — over HTTP, on a deployed stack, for a pure function.
And nothing proved that either side covered ALL of them: a missing case was only found by reading.

Every item gets a stable id derived from the contract itself (no new field to fill in):

    W<n>  worked_examples[n-1]   input → exact expected output
    E<n>  error_contract[n-1]    a condition → status + detail, verbatim
    X<n>  edge_cases[n-1]        a boundary or an ordering the card calls out
    B<n>  business_rules[n-1]    a rule of the domain

and a layer — who must prove it:

    unit        the developer's tests, in-process (every W, every X): the exhaustive layer
    both        unit exhaustively, AND acceptance once over the real deployed interface (every E:
                the deployed stack has layers a unit test can bypass — body parsing,
                content-type, the framework's validation, the error serializer, a proxy)
    acceptance  QA, on the deployed system (every B: at least one acceptance case per rule)

The overlap on E is intended: one acceptance case per distinct error response, never the whole
validation matrix again. A contract may move any id with `"test_layers": {"W4": "both"}`.

Ids are cited in test NAMES — `it("[W4] car 6 months → 8100")`, `def test_w4_…` is not enough,
the bracketed form is what is checked — and `unit_coverage()` reads them back from the test files.
"""
import json
import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional

LAYERS = ("unit", "both", "acceptance")
_KINDS = (("W", "worked_examples", "unit"), ("E", "error_contract", "both"),
          ("X", "edge_cases", "unit"), ("B", "business_rules", "acceptance"))

# [W4]  [W4, E1]  [W4/X2]  [w4]  — an id list inside one pair of brackets
_TAG = re.compile(r"\[\s*([WEXB]\d+(?:\s*[,/;\s]\s*[WEXB]\d+)*)\s*\]", re.IGNORECASE)


@dataclass(frozen=True)
class Obligation:
    id: str
    kind: str          # W | E | X | B
    layer: str         # unit | both | acceptance
    text: str          # one line, for a prompt or a rejection

    @property
    def unit(self) -> bool:
        return self.layer in ("unit", "both")

    @property
    def acceptance(self) -> bool:
        return self.layer in ("acceptance", "both")


def _one_line(item) -> str:
    if isinstance(item, str):
        return " ".join(item.split())
    if isinstance(item, dict):
        if "input" in item and "expected" in item:
            return (f"{json.dumps(item['input'], ensure_ascii=False)} → "
                    f"{json.dumps(item['expected'], ensure_ascii=False)}")
        if "condition" in item:
            body = item.get("body")
            detail = body.get("detail") if isinstance(body, dict) else body
            return f"{item['condition']} → {item.get('status', '?')} {json.dumps(detail, ensure_ascii=False)}"
    return json.dumps(item, ensure_ascii=False)


def obligations(contract: Optional[dict]) -> List[Obligation]:
    if not isinstance(contract, dict):
        return []
    overrides = contract.get("test_layers") if isinstance(contract.get("test_layers"), dict) else {}
    out = []
    for kind, field, default in _KINDS:
        items = contract.get(field)
        if not isinstance(items, list):
            continue
        for i, item in enumerate(items, 1):
            oid = f"{kind}{i}"
            layer = str(overrides.get(oid) or default).strip().lower()
            out.append(Obligation(oid, kind, layer if layer in LAYERS else default, _one_line(item)))
    return out


def cited_ids(text: str) -> set:
    """Every obligation id cited in bracket form anywhere in `text`."""
    found = set()
    for m in _TAG.finditer(text or ""):
        found.update(x.upper() for x in re.findall(r"[WEXB]\d+", m.group(1), re.IGNORECASE))
    return found


def unit_coverage(contract: Optional[dict], test_texts: Iterable[str]) -> Dict[str, list]:
    """{"required": [ids], "missing": [Obligation]} for the unit layer, given the test files."""
    req = [o for o in obligations(contract) if o.unit]
    cited = set()
    for t in test_texts:
        cited |= cited_ids(t)
    return {"required": [o.id for o in req], "missing": [o for o in req if o.id not in cited]}


def brief(contract: Optional[dict], layer: str = "unit", limit: int = 60) -> str:
    """The list an agent is handed: its own layer's ids, one per line."""
    obs = [o for o in obligations(contract)
           if (o.unit if layer == "unit" else o.acceptance)]
    if not obs:
        return ""
    lines = [f"- [{o.id}] {o.text[:220]}" for o in obs[:limit]]
    if len(obs) > limit:
        lines.append(f"- … and {len(obs) - limit} more (see the contract)")
    if layer == "unit":
        head = ("## Test obligations — your unit tests must prove every one of these\n"
                "Ids come from the design contract (W = worked example, E = error, X = edge case). "
                "Put the id(s) a test proves in its NAME, in brackets — e.g. `[W4] car 6 months "
                "→ 8100` or `[E2][X6] unknown vehicle → 400`. The Definition of Done reads them "
                "back and refuses completion while any id is not cited by a test.\n"
                "Errors (E) are also checked once over HTTP by QA on the deployed service; that "
                "overlap is intended — the exhaustive validation matrix is yours.")
    else:
        head = ("## Test obligations — the acceptance layer\n"
                "Ids come from the design contract. Every error (E) once over the real interface, "
                "every business rule (B) at least once; the developer's unit tests already prove "
                "every worked example (W) and edge case (X) exhaustively.")
    return head + "\n" + "\n".join(lines)


# ─────────────────────────────────────────────────────────────── the project's testing policy
_MODES = ("enforce", "advisory", "off")


def policy(issue_key: Optional[str], name: str, default: str = "enforce") -> str:
    """`tdd` / `obligations` mode for a card: env OLYMPUS_<NAME> (this machine, an emergency
    switch) → the project's `.olympus/project.json` "testing": {"<name>": …} → `default`.
    The repo decides how strict its own testing is, like it decides its stack and its gates."""
    import os
    env = (os.getenv(f"OLYMPUS_{name.upper()}") or "").strip().lower()
    if env in _MODES:
        return env
    try:
        from core.roles import declared_project
        testing = declared_project(issue_key or "").get("testing") or {}
        val = str(testing.get(name) or "").strip().lower() if isinstance(testing, dict) else ""
        if val in _MODES:
            return val
    except Exception:  # noqa: BLE001 — an unreadable declaration is the default, never a crash
        pass
    return default
