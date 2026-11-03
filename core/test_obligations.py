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


# ─────────────────────────────────────────────────────────── the acceptance layer (QA's CSV)
# How many acceptance rows may prove the SAME error. One is the rule (the deployed stack's
# parsing / validation / serialization is proven by any one of them); the second is room for an
# input that only exists at the HTTP boundary — "3" as a string, a malformed body — which a unit
# test of the function cannot even express. ONODE-4's CSV had four rows each for E4 and E6.
MAX_ROWS_PER_ERROR = 2
# A contract with no business rules still needs a happy path over the real interface; without a
# B id to cite, that many rows may cite worked examples (W) alone.
MAX_HAPPY_PATH_ROWS = 2


def covers_ids(cell) -> list:
    """The ids in a CSV `Covers` cell — `E2`, `B1, W3`, `[E4][X8]` all read the same way."""
    return list(dict.fromkeys(x.upper() for x in re.findall(r"\b[WEXB]\d+\b", str(cell or ""),
                                                           re.IGNORECASE)))


def acceptance_review(contract: Optional[dict], covers: Dict[str, str],
                      exempt: Iterable[str] = ()) -> Dict[str, list]:
    """Judge an acceptance suite by the ids its rows cite. `covers` = {case_id: Covers cell}.

    {"uncited":   [case_id]                       a row that cites nothing,
     "unknown":   [(case_id, [ids])]              ids the contract does not have,
     "unit_only": [(case_id, [ids])]              a row that only re-proves the developer's layer,
     "crowded":   [(id, [case_ids])]              one error proven by more than MAX_ROWS_PER_ERROR,
     "missing":   [Obligation]}                   an acceptance id no row cites
    Empty lists everywhere = the suite is the layer it should be. `exempt` ids are not required
    (an error only an environment the QA stack does not run with can produce)."""
    obs = {o.id: o for o in obligations(contract)}
    out = {"uncited": [], "unknown": [], "unit_only": [], "crowded": [], "missing": []}
    if not obs:
        return out
    no_rules = not any(o.acceptance and o.kind != "E" for o in obs.values())
    happy, cited_by = 0, {}
    for case, cell in covers.items():
        ids = covers_ids(cell)
        if not ids:
            out["uncited"].append(case)
            continue
        unknown = [i for i in ids if i not in obs]
        if unknown:
            out["unknown"].append((case, unknown))
        known = [i for i in ids if i in obs]
        for i in known:
            cited_by.setdefault(i, []).append(case)
        if known and not any(obs[i].acceptance for i in known):
            if no_rules and any(obs[i].kind == "W" for i in known) and happy < MAX_HAPPY_PATH_ROWS:
                happy += 1
                continue
            out["unit_only"].append((case, known))
    for oid, cases in cited_by.items():
        if obs[oid].kind == "E" and len(cases) > MAX_ROWS_PER_ERROR:
            out["crowded"].append((oid, cases))
    exempt = set(exempt)
    out["missing"] = [o for o in obs.values()
                      if o.acceptance and o.id not in cited_by and o.id not in exempt]
    return out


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
        unit_ids = [o.id for o in obligations(contract) if not o.acceptance]
        if unit_ids:
            shown = ", ".join(unit_ids[:40]) + (" …" if len(unit_ids) > 40 else "")
            head += (f"\nUnit layer only — do NOT write a row whose Covers cites nothing but these: "
                     f"{shown}. A W id may ride along on a row that proves a B or an E (it is the "
                     f"data that row uses).")
        head += (f"\nEvery row carries a `Covers` field with the id(s) it proves, e.g. \"E2\" or "
                 f"\"B1, W3\". At most {MAX_ROWS_PER_ERROR} rows per error id — the second only "
                 f"for an input that exists only at the HTTP boundary (a number sent as a string, "
                 f"a malformed body). Save refuses a missing id, a row that cites only unit ids, "
                 f"and a crowded error.")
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
