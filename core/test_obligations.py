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

    # layer "inherited" (24 Dec 2026, user's choice A): an error a DELIVERED card owns, restated
    # unchanged — neither this card's unit tests nor its QA rows; the owner's are on main.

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


def _id_map(contract: dict) -> dict:
    m = contract.get("obligation_ids")
    return m if isinstance(m, dict) else {}


def obligations(contract: Optional[dict]) -> List[Obligation]:
    """Every obligation with its id. The id comes from `obligation_ids` when the contract carries
    one (assigned by `assign_ids` at save, it travels with the item's TEXT across revisions —
    7 Nov 2026: ONODE-29's revisions re-ordered the rules and every citation downstream pointed
    at another rule), else from the item's position (every contract published before that day)."""
    if not isinstance(contract, dict):
        return []
    overrides = contract.get("test_layers") if isinstance(contract.get("test_layers"), dict) else {}
    idmap = _id_map(contract)
    # a fault inside the service is a UNIT obligation unless the contract says otherwise (and saying
    # otherwise is refused at the designer's save): three contracts delivered on 16 Nov 2026 left
    # such an error at the default layer, and their acceptance rows renamed the shared table
    try:
        faults = set(fault_only(contract))
    except Exception:  # noqa: BLE001
        faults = set()
    # a card that changes only dependency manifests and lockfiles has nothing QA can observe: its
    # proof is the repo's checks and the regression. ONODE-80 (27 Nov 2026), a glob bump: B8 ("no
    # behaviour change") fell to the acceptance default and the delivered QA row told the tester to
    # run the vulnerability scanner — a dispute, a revision and a second deploy for a row no QA run can prove
    try:
        from core.ui_contract import touches_dependencies_only
        deps_only = touches_dependencies_only(contract)
    except Exception:  # noqa: BLE001
        deps_only = False
    inherited = contract.get("inherited") if isinstance(contract.get("inherited"), dict) else {}
    out = []
    for kind, field, default in _KINDS:
        items = contract.get(field)
        if not isinstance(items, list):
            continue
        ids = idmap.get(field)
        ids = ids if isinstance(ids, list) and len(ids) == len(items) else None
        for i, item in enumerate(items, 1):
            oid = str(ids[i - 1]) if ids else f"{kind}{i}"
            if (kind == "E" and oid in inherited and not deps_only
                    and str(overrides.get(oid) or "").strip().lower() in ("", "both")):
                out.append(Obligation(oid, kind, INHERITED, _one_line(item)))
                continue
            base = "unit" if oid in faults else default
            layer = "unit" if deps_only else str(overrides.get(oid) or base).strip().lower()
            out.append(Obligation(oid, kind, layer if layer in LAYERS else base, _one_line(item)))
    return out


INHERITED = "inherited"
_CARD_KEY = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\b")
_UNCHANGED = re.compile(r"\bunchanged\b", re.IGNORECASE)


def _status_detail(e) -> tuple:
    if not isinstance(e, dict) or not isinstance(e.get("status"), int):
        return ()
    body = e.get("body")
    detail = body.get("detail") if isinstance(body, dict) else body
    return (e["status"], " ".join(str(detail).split())) if isinstance(detail, str) else ()


def inherited_errors(contract: Optional[dict], delivered: Optional[Dict[str, dict]]) -> Dict[str, str]:
    """{E-id: owning card} — the errors this contract restates UNCHANGED from a delivered card
    (24 Dec 2026, the user's choice after ONODE-94).

    Every card that touched POST /passes restated its whole error_contract, and every restated
    error fell to the E default (unit + one QA row): ONODE-46 carried 12 such errors into 24 rows,
    ONODE-61 13 into 26, and ONODE-94 — whose own behaviour is unit-only — 19 acceptance ids, all
    "UNCHANGED from ONODE-xx"; its test designer read twenty delivered CSVs to copy them and ran
    out of steps. The owner's rows and unit tests are on main and run in every regression.

    Machine-checked, never taken on the designer's word: the item's condition says "unchanged" and
    names a card, that card's DELIVERED contract declares the same status and detail, and the
    contract does not set the id's layer to something other than the default "both" (a designer
    who wants it proven again sets "acceptance" or "unit" in `test_layers`). Written into the contract as `inherited` at Prometheus's save."""
    if not isinstance(contract, dict) or not delivered:
        return {}
    own = str(contract.get("ticket") or "").strip().upper()
    overrides = contract.get("test_layers") if isinstance(contract.get("test_layers"), dict) else {}
    items = contract.get("error_contract") if isinstance(contract.get("error_contract"), list) else []
    out = {}
    for i, e in enumerate(items):
        sd = _status_detail(e)
        cond = str(e.get("condition") or "") if isinstance(e, dict) else ""
        if not sd or not _UNCHANGED.search(cond):
            continue
        oid = id_of(contract, "error_contract", i)
        # only a DEPARTURE from the error default pins it: ONODE-94's revision re-typed its whole
        # test_layers and wrote "both" (the default) for eight restated errors — Athena got eight
        # acceptance ids and ran out of steps again reading the owners' CSVs. To prove an inherited
        # error again, set it "acceptance" (or "unit") on purpose.
        if str(overrides.get(oid) or "").strip().lower() not in ("", "both"):
            continue
        for key in dict.fromkeys(k.upper() for k in _CARD_KEY.findall(cond)):
            if key == own or not isinstance(delivered.get(key), dict):
                continue
            theirs = delivered[key].get("error_contract")
            if isinstance(theirs, list) and any(_status_detail(x) == sd for x in theirs):
                out[oid] = key
                break
    return out


def id_of(contract: Optional[dict], field: str, index: int) -> str:
    """The id of `contract[field][index]` (0-based) — never build `E{i}` by hand."""
    kind = next((k for k, f, _ in _KINDS if f == field), None)
    if kind is None or not isinstance(contract, dict):
        return ""
    ids = _id_map(contract).get(field)
    items = contract.get(field) if isinstance(contract.get(field), list) else []
    if isinstance(ids, list) and len(ids) == len(items) and 0 <= index < len(ids):
        return str(ids[index])
    return f"{kind}{index + 1}"


def _num(oid: str) -> int:
    try:
        return int(str(oid)[1:])
    except ValueError:
        return 0


def assign_ids(contract: dict, published: Optional[dict] = None, min_ratio: float = 0.45):
    """Give every obligation the id that belongs to its TEXT. (contract copy, report).

    A first version gets positional ids and the `obligation_ids` map is written out, so from then
    on the id is explicit. A revision is matched item by item against the PUBLISHED contract —
    exact text first, then the best unused match above `min_ratio` (0.45: ONODE-29's masking rule
    scored 0.54 between two versions; the noise pairs sit at 0.35) — and carries that id; an item
    nothing matches is NEW and gets the next free number of its kind; a published id nothing
    matches is RETIRED and recorded (`obligation_ids.retired`), never re-used. Re-ordering,
    inserting and rewording stop re-labelling anything: the code owns the ids, the model owns the
    text. report = {"carried": n, "new": [ids], "retired": [ids]}."""
    import difflib
    out = dict(contract) if isinstance(contract, dict) else {}
    pub = {}
    if isinstance(published, dict):
        for o in obligations(published):
            pub.setdefault(o.kind, []).append((o.id, o.text))
    prev_retired = [str(r) for r in (_id_map(published).get("retired") or [])] if isinstance(published, dict) else []
    idmap, report = {}, {"carried": 0, "new": [], "retired": []}
    for kind, field, _ in _KINDS:
        items = out.get(field)
        if not isinstance(items, list):
            continue
        texts = [_one_line(it) for it in items]
        pool = list(pub.get(kind, []))
        used, assigned = set(), [None] * len(texts)
        for i, t in enumerate(texts):                       # pass 1: the same text
            for pid, pt in pool:
                if pid not in used and pt == t:
                    assigned[i], _ = pid, used.add(pid)
                    break
        # pass 2: the closest texts, BEST PAIR FIRST across the whole list — item by item, a rule
        # written in the same "NEW (…): …" boilerplate as its neighbour could grab the neighbour's
        # id before the neighbour was looked at (ONODE-29's masking rule became B20, then B30).
        # Similarity = the better of a character ratio and a token overlap (a long rule with one
        # clause moved scores 0.40 on characters and 0.87 on tokens).
        import re as _re

        def _tokens(t):
            return set(_re.findall(r"[a-z0-9_]+", t.lower()))

        def _sim(a, b):
            ta, tb = _tokens(a), _tokens(b)
            jac = len(ta & tb) / max(1, len(ta | tb))
            return max(jac, difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio())

        pairs = sorted(((_sim(t, pt), i, pid) for i, t in enumerate(texts) if not assigned[i]
                        for pid, pt in pool if pid not in used), reverse=True)
        for score, i, pid in pairs:
            if score < min_ratio:
                break
            if assigned[i] or pid in used:
                continue
            assigned[i], _ = pid, used.add(pid)
        taken = [_num(p) for p, _ in pool] + [_num(a) for a in assigned if a] + [_num(r) for r in prev_retired if r[:1] == kind]
        nxt = max(taken, default=0) + 1
        for i in range(len(texts)):                         # pass 3: new items
            if not assigned[i]:
                assigned[i] = f"{kind}{nxt}"
                report["new"].append(assigned[i])
                nxt += 1
        report["carried"] += len(used)
        report["retired"] += [pid for pid, _ in pool if pid not in used]
        idmap[field] = assigned
    retired = sorted(set(prev_retired) | set(report["retired"]), key=lambda s: (s[:1], _num(s)))
    if retired:
        idmap["retired"] = retired
    out["obligation_ids"] = idmap
    return out, report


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
            # the happy-path allowance is for a row that cites worked examples ALONE. ONODE-35 r4
            # (8 Nov 2026): TC-001 cited B1, X11, W1, W2 — every id moved to unit by the revision —
            # and passed as a "happy path" because one of them was a W; so did TC-002.
            if no_rules and all(obs[i].kind == "W" for i in known) and happy < MAX_HAPPY_PATH_ROWS:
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


def carry_layers(contract: dict, published: Optional[dict]):
    """An item REPLACED in place keeps the layer of the item it replaces. (contract copy, notes).

    A replacement whose text is new gets a new id (`assign_ids`: ids travel with their text) and
    the old id is retired — and `test_layers` still names the OLD id. The new one then fell back
    to its kind's default: ONODE-69 (16 Nov 2026) re-worded three code-structure rules ("the
    migrations/ folder does not exist", unit); they became B11–B13 at the business-rule default,
    ACCEPTANCE; the test designer was made to write QA rows for rules about the repo's files, and
    the QA run failed on them. Same position, old id retired, new id never seen before, the
    revision said nothing about its layer → it inherits. A layer the revision sets itself wins."""
    if not isinstance(contract, dict) or not isinstance(published, dict):
        return contract, []
    pub_layers = published.get("test_layers") if isinstance(published.get("test_layers"), dict) else {}
    if not pub_layers:
        return contract, []
    layers = dict(contract.get("test_layers") or {}) if isinstance(contract.get("test_layers"), dict) else {}
    old_by_kind, new_by_kind = {}, {}
    for o in obligations(published):
        old_by_kind.setdefault(o.kind, []).append(o.id)
    for o in obligations(contract):
        new_by_kind.setdefault(o.kind, []).append(o.id)
    seen_before = {i for ids in old_by_kind.values() for i in ids} | {str(r) for r in _id_map(published).get("retired") or []}
    retired = {str(r) for r in _id_map(contract).get("retired") or []}
    notes = []
    for kind, _field, _default in _KINDS:
        old, new = old_by_kind.get(kind, []), new_by_kind.get(kind, [])
        for was, now in zip(old, new):
            if was == now or was not in retired or now in seen_before or now in layers or was not in pub_layers:
                continue
            layers[now] = pub_layers[was]
            notes.append(f"{now} replaces {was} and keeps its layer: {pub_layers[was]}")
    if not notes:
        return contract, []
    out = dict(contract)
    out["test_layers"] = layers
    return out, notes


def brief(contract: Optional[dict], layer: str = "unit", limit: int = 60) -> str:
    """The list an agent is handed: its own layer's ids, one per line."""
    obs = [o for o in obligations(contract)
           if (o.unit if layer == "unit" else o.acceptance)]
    if not obs:
        if layer != "unit" and isinstance(contract, dict) and any(o.layer == INHERITED for o in obligations(contract)):
            # 24 Dec 2026, ONODE-94: nothing said the card had no rows of its own, so the test designer
            # looked for its CSV, then opened twenty other cards' CSVs one per turn and ran out of steps
            owned = contract.get("inherited") if isinstance(contract.get("inherited"), dict) else {}
            owners = sorted({str(v) for v in owned.values()})
            return ("## Test obligations — the acceptance layer: NONE of this card's own\n"
                    f"Every error it lists is restated UNCHANGED from a delivered card ({', '.join(owners)}) whose rows "
                    f"on main already prove it, and its own rules are at the unit layer. Write NO CSV for this card "
                    f"and do not open other cards' CSVs to look for work: your only rows are the ones listed under "
                    f"'amends other cards' delivered tests' below, if any; with none, end the round NOTHING TO DELIVER.")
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
        unit_ids = [o.id for o in obligations(contract) if not o.acceptance and o.layer != INHERITED]
        owned = (contract or {}).get("inherited") if isinstance((contract or {}).get("inherited"), dict) else {}
        inh = [o.id for o in obligations(contract) if o.layer == INHERITED]
        if inh:
            shown = ", ".join(f"{i} ({owned.get(i, '?')})" for i in inh[:40]) + (" …" if len(inh) > 40 else "")
            head += (f"\nRestated UNCHANGED from delivered cards — their rows on main already prove them; "
                     f"write NO row for these and do not read those cards' CSVs to copy them: {shown}.")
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


# ─────────────────────────────────────────────── what the QA stack is configured not to show
_ENV_NAME = re.compile(r"(?<![\w-])([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)(?![\w-])")
_STATUS_AFTER_ARROW = re.compile(r"→\s*(\d{3})\b")
_OUTCOME = re.compile(r'→\s*(\d{3})\s*"([^"]*)"')
_ERROR_STATUS = re.compile(r"(?<![\w./-])([45]\d\d)(?![\w./-])")


def lifted_on_qa(contract: Optional[dict]) -> set:
    """Environment variables the contract's own `shared_state[].qa_isolation` names — what the
    functional QA stack sets so a mechanism (a rate limiter, a breaker) stays out of the suite's
    reach. A behaviour that needs one of them is, by the contract's own words, not on QA."""
    out = set()
    for s in (contract or {}).get("shared_state") or []:
        if isinstance(s, dict):
            out |= set(_ENV_NAME.findall(str(s.get("qa_isolation") or "")))
    return out


_STOP = {"the", "that", "this", "with", "from", "every", "when", "into", "than", "more", "only", "each"}


def _stems(text) -> set:
    return {w[:5] for w in re.findall(r"[a-z][a-z0-9-]{3,}", str(text or "").lower()) if w not in _STOP}


def _describes(error_text: str, whats) -> bool:
    """An error is the mechanism a card's qa_isolation lifts when it names it in that card's own
    words: most of the `shared_state.what` stems ("the per-client rate limiter on POST /passes")
    appear in the error's condition ("the per-client rate limit on POST /passes is exceeded").
    ONODE-29's own 429 names no variable — this is how the project knows it is the lifted one."""
    have = _stems(error_text)
    for what in whats or []:
        want = _stems(re.sub(r"\(.*?\)", " ", str(what or "")))     # the name, not its parenthetical detail
        if len(want) >= 3 and len(want & have) / len(want) >= 0.75:
            return True
    return False


# A variable whose ABSENCE the contract designs — fail closed: "RECONCILIATION_TOKEN env var is
# unset → 503". ONODE-42 (9 Nov 2026) put E2/B2 (the not-configured 503) at the acceptance layer and
# the token check itself (B1) at unit: upside down. The functional QA stack must RUN WITH the
# variable — otherwise every acceptance test of the endpoint meets the not-configured answer — and
# an environment is fixed when its container starts, so the not-set behaviour is a unit test's.
_UNSET_ENV = re.compile(r"(?<![\w-])([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)(?![\w-])"
                        r"(?:\s+(?i:env(?:ironment)?\s+var(?:iable)?))?"
                        r"\s+(?i:(?:is|are)\s+)?(?i:unset|not\s+set|missing|empty)\b")
_QA_ENV_NAME = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")


def required_env(contract: Optional[dict]) -> List[str]:
    """Variables an error_contract entry says the service refuses to work without — the ones the
    QA stack must set (`qa_env`) for the card's endpoint to answer at all."""
    out = []
    for o in obligations(contract):
        if o.kind == "E":
            for n in _UNSET_ENV.findall(o.text):
                if n not in out:
                    out.append(n)
    return out


def qa_env_gaps(contract: Optional[dict]) -> List[str]:
    """The contract gate (`contract.qa_env_declared`): every variable the error_contract fails
    closed without has the value the functional QA stack runs with in `qa_env` {NAME: value} — the
    value QA's tests send (a token) and Hermes's deploy checks the compose sets."""
    c = contract if isinstance(contract, dict) else {}
    raw = c.get("qa_env")
    out = []
    if raw is not None and not isinstance(raw, dict):
        return ["`qa_env` must be an object {\"NAME\": \"value\"} — the configuration the functional QA "
                "stack runs this card with."]
    env = raw or {}
    for k, v in env.items():
        if not _QA_ENV_NAME.fullmatch(str(k)):
            out.append(f"qa_env key {k!r} is not an environment variable name (UPPER_SNAKE).")
        elif not isinstance(v, str) or not v.strip():
            out.append(f"qa_env.{k} needs a non-empty string value — the value QA's stack sets.")
    for name in required_env(c):
        if name not in env:
            out.append(f"{name}: the error_contract says the service fails without it, so the functional "
                       f"QA stack must run WITH it. Declare the value QA uses: \"qa_env\": {{\"{name}\": "
                       f"\"<a QA-only value, never a production one>\"}}. Without it every acceptance test "
                       f"of this endpoint meets the not-configured answer, and the deploy cannot check "
                       f"that the compose sets it.")
    return out


# A fault INSIDE the service — "the database throws", "an unexpected exception is raised" — that
# the contract answers with a 5xx. The functional QA stack can only show it by breaking the
# database every parallel test shares. The designer's skill has said "send it to unit" since
# ONODE-10; four delivered contracts did, and three written on 16 Nov 2026 did not (ONODE-58 E5,
# ONODE-60 E17, ONODE-61 E18). Their rows were automated as `ALTER TABLE passes RENAME TO …` and
# back; with three such tests in one fully-parallel suite, ONODE-58's TC-011 met "relation
# "passes" does not exist" on both attempts and ONODE-61's QA round ended BLOCKED on it.
# Measured on every delivered ONODE contract: the seven 5xx errors this reads as a service fault
# are exactly the seven that are one; no gateway (502/503) error is.
_SERVICE_FAULT = re.compile(
    r"\b(database|db|table|repository|sql|query|storage)\b[^.;()]{0,80}"
    r"\b(throws?|raises?|fails?|failure|unavailable|down|errors?|missing)\b"
    r"|\b(genuine|unexpected|unhandled)\s+(server[- ]side\s+)?(fault|exception|error)\b", re.IGNORECASE)


def fault_only(contract: Optional[dict]) -> Dict[str, str]:
    """{error id: reason} for every declared 5xx whose condition is a fault of the service's own
    internals — nothing a request (or a stubbed dependency) can cause."""
    out = {}
    for i, e in enumerate((contract or {}).get("error_contract") or []):
        if not isinstance(e, dict) or not isinstance(e.get("status"), int) or e["status"] < 500:
            continue
        if _SERVICE_FAULT.search(str(e.get("condition") or "")):
            out[id_of(contract, "error_contract", i)] = (
                "it is a fault inside the service (the database raising, an unexpected exception): QA can "
                "only cause it by breaking the database every parallel test shares, and no request or "
                "stubbed dependency does — a unit test with a failing fake proves it")
    return out


def not_on_qa(contract: Optional[dict], delivered: Optional[dict] = None) -> Dict[str, str]:
    """{id: reason} for every obligation the deployed QA stack cannot show: what the contract's
    qa_isolation lifts (`_lifted_not_on_qa`), the behaviour of a variable it fails closed
    without being unset (`required_env` — QA must run with it), and a fault inside the service
    itself (`fault_only`)."""
    out = dict(fault_only(contract))
    required = set(required_env(contract))
    if required:
        for o in obligations(contract):
            hit = sorted(set(_UNSET_ENV.findall(o.text)) & required)
            if hit:
                out[o.id] = (f"it needs {', '.join(hit)} unset, and the QA stack must run WITH it "
                             f"(qa_env) for the endpoint to answer at all")
    for k, v in _lifted_not_on_qa(contract, delivered).items():
        out.setdefault(k, v)
    for k, v in off_interface(contract).items():
        out.setdefault(k, v)
    return out


HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
_HTTP_CALL = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(/[^\s,;'\"`)\]]*)")


def off_interface(contract: Optional[dict]) -> Dict[str, str]:
    """{id: reason} for a business rule or error QA has no way to reach (24 Dec 2026, ONODE-95).

    ONODE-95's whole surface was an operator SCRIPT and a changelog file; its contract declared no
    HTTP endpoint and left thirteen rules at acceptance. The test designer wrote rows that "run the
    script" or "read the changelog" and expect an HTTP 200, the tester found no such route (404 on
    all four he tried) and disputed ten rows; a person had to decide. Only when the contract's own
    endpoints are ALL non-HTTP (SCRIPT, …) — and then only a rule whose text names no `METHOD
    /path` it could be observed through (B10 there named the delivered cancel endpoint and stays)."""
    if not isinstance(contract, dict):
        return {}
    eps = [e for e in (contract.get("endpoints") or []) if isinstance(e, dict)]
    if not eps or any(str(e.get("method") or "").strip().upper() in HTTP_METHODS for e in eps):
        return {}
    mods = contract.get("modifies") if isinstance(contract.get("modifies"), dict) else {}
    if mods.get("cards"):
        return {}      # a card that amends QA rows (test maintenance, ONODE-40): its rules ARE rows
    surface = ", ".join(sorted({f"{str(e.get('method') or '?').upper()} {e.get('path') or ''}".strip()
                                for e in eps}))[:160]
    out = {}
    for o in obligations(contract):
        if o.kind in ("B", "E") and o.acceptance and not _HTTP_CALL.search(o.text):
            out[o.id] = (f"this card declares no endpoint QA can call (its surface: {surface}) and the "
                         f"rule names no METHOD /path it could be observed through")
    return out


def _lifted_not_on_qa(contract: Optional[dict], delivered: Optional[dict] = None) -> Dict[str, str]:
    """{id: reason} for every obligation the deployed QA stack cannot show because the contract's
    own qa_isolation lifts what it needs: its text names a lifted variable, or it expects a status
    that only errors naming a lifted variable produce (X1 "the 61st is 429" when every 429 in the
    error_contract is the limiter QA lifts). ONODE-35 r3 (8 Nov 2026): X1/X11/B1 sat at the
    acceptance layer, Covers made Athena write rows for them, the run disputed them all.
    Computable cases only — a fault QA cannot induce (the database raising) still needs a person
    or the dispute route to name it.

    `delivered` = {KEY: contract} already on the project's main. What the QA stack lifts is a
    PROJECT fact, declared by whichever card first needed it: ONODE-31 (8 Nov 2026) re-stated
    ONODE-29's rate limit as E13 ("more than 30 requests … → 429 too many requests"), naming no
    variable and with no qa_isolation of its own, and Artemis's run disputed its row. An error
    whose status AND detail are those of a delivered error that needs a lifted variable is the
    same mechanism."""
    me = str((contract or {}).get("ticket") or "").upper()
    others = [c for k, c in (delivered or {}).items()
              if isinstance(c, dict) and str(k).upper() != me]
    lifted = lifted_on_qa(contract)                 # this card's own claim: its variables are lifted
    project_lifted = set(lifted)
    for c in others:
        project_lifted |= lifted_on_qa(c)
    if not project_lifted:
        return {}
    # From OTHER cards only a signature counts — a (status, detail) that EVERY delivered error
    # carrying it ties to a lifted variable. A variable another card names is not proof it is
    # lifted (a timeout is LOWERED so QA can test it), and a signature some other error also
    # answers (502 "payment gateway unavailable" for a gateway 500) is one QA can induce.
    from collections import Counter
    tied, untied = Counter(), Counter()
    for c in others:
        lifted_whats = [s.get("what") for s in (c.get("shared_state") or [])
                        if isinstance(s, dict) and _ENV_NAME.search(str(s.get("qa_isolation") or ""))]
        for o in obligations(c):
            if o.kind == "E":
                sig = set(_OUTCOME.findall(o.text))
                names_var = bool(set(_ENV_NAME.findall(o.text)) & project_lifted)
                (tied if names_var or _describes(o.text, lifted_whats) else untied).update(sig)
    # by majority: a card that re-states the mechanism without its own qa_isolation (ONODE-31's
    # E13) must not cancel the cards that declared it; a signature other errors mostly answer
    # (502 "payment gateway unavailable" for a gateway 500) stays testable
    signatures = {sig for sig, n in tied.items() if n > untied.get(sig, 0)}
    obs = obligations(contract)
    lifted_status, other_status = set(), set()
    for o in obs:
        if o.kind != "E":
            continue
        codes = set(_STATUS_AFTER_ARROW.findall(o.text))
        same = bool(set(_ENV_NAME.findall(o.text)) & lifted) or bool(set(_OUTCOME.findall(o.text)) & signatures)
        (lifted_status if same else other_status).update(codes)
    only_lifted = lifted_status - other_status
    out = {}
    for o in obs:
        names = sorted(set(_ENV_NAME.findall(o.text)) & lifted)
        if names:
            out[o.id] = f"it needs {', '.join(names)}, which the project's qa_isolation lifts on QA"
            continue
        sig = sorted(set(_OUTCOME.findall(o.text)) & signatures) if o.kind == "E" else []
        if sig:
            out[o.id] = (f"it answers {sig[0][0]} \"{sig[0][1]}\" — the mechanism a delivered contract "
                         f"says the QA stack lifts")
            continue
        if o.kind == "B":
            # a business rule lists several outcomes ("400, or 503 while the breaker is open") —
            # judged only when EVERY error status it states is one only the lifted mechanism
            # produces. ONODE-86 (20 Dec 2026): E1 (the shared limiter's 429) went to unit, B2 said
            # "a refused request answers 429 … before any validation" and stayed acceptance; Covers
            # made Athena write a burst row, and Artemis spent his whole round failing to trip a
            # limiter QA lifts on purpose.
            codes = set(_ERROR_STATUS.findall(o.text))
            if codes and only_lifted and codes <= only_lifted:
                out[o.id] = (f"every outcome it states ({', '.join(sorted(codes))}) is one only the "
                             f"mechanism the project's qa_isolation lifts on QA produces")
            continue
        if o.kind != "X":
            # only a single-scenario edge case is judged by the status it expects
            continue
        hit = sorted(c for c in only_lifted if re.search(rf"\b{c}\b", o.text))
        if hit:
            out[o.id] = (f"it expects {', '.join(hit)}, which only the mechanism the contract's "
                         f"qa_isolation lifts on QA produces")
    return out


def acceptance_not_on_qa(contract: Optional[dict], delivered: Optional[dict] = None) -> List[str]:
    """The contract gate (`contract.acceptance_on_qa`): an obligation at the acceptance layer that
    the project says QA cannot show is a layer error, refused at Prometheus's save."""
    bad = not_on_qa(contract, delivered)
    out = []
    for o in obligations(contract):
        if o.acceptance and o.id in bad:
            out.append(f"{o.id} is at the {o.layer} layer, but QA cannot show it: {bad[o.id]}. Set "
                       f"\"test_layers\": {{\"{o.id}\": \"unit\"}} — unit tests with an injected fake prove "
                       f"it, and a security finding's replay runs on the security stack, where the "
                       f"mechanism is real. Otherwise the Covers gate makes the test designer write a "
                       f"row the deployed suite can never pass. ({o.text[:140]})")
    return out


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
