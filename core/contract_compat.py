"""Endpoint-reuse compatibility gate — a contract that EXTENDS a delivered endpoint may not
silently redefine it.

Why this exists (PLRS-55). The ticket said "extend POST /bookings to allow overnight windows —
backward compat สูง, error detail strings เดิมห้ามเปลี่ยน". Prometheus is told to derive the
contract from the ticket text ONLY, and it has no tool that can read what POST /bookings already
returns. So it invented a plausible-looking response from scratch: `reservation_id` became `id`,
`price` became `total_price`, `lock_ttl_sec` vanished, `status` flipped SOFT_LOCKED -> CONFIRMED,
and six error strings were reworded. Every existing gate passed — the contract was internally
consistent, its rules_code computed rather than looked up, its SQL matched the live schema. It was
simply a contract for a DIFFERENT endpoint that happens to share a URL. Themis approved it, Athena
designed 18 cases against it, and implementing it would have broken PLRS-5, PLRS-13 and PLRS-47,
all delivered and green.

The oracle is the earlier contract. Every endpoint that exists in the app got there through an
approved contract, and that contract's `success.body` keys and error `detail` strings are the
shipped surface. Comparing the two is deterministic, offline, and needs no live API — so it runs at
save time and cannot be talked past.

Deliberately NOT flagged: added keys (extending a response is additive and fine), added error
cases, and prose type descriptions ("int > 0" vs "int (DB-assigned)"), which say nothing about
compatibility. Only three things are breaking, and each one is a fact rather than a judgement:
a key that DISAPPEARS, an enum-ish literal value that is REPLACED, and an error message that STOPS
being produced.
"""
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

_PARAM_RE = re.compile(r"\{[^}]*\}")
# An "enum-ish literal": a bare SCREAMING_CASE token like SOFT_LOCKED / CONFIRMED / PAID. Three
# chars minimum so HH:MM's "HH" and a stray "ID" never register.
# A card key's prefix ("ONODE" in "unchanged from ONODE-32") is a reference, not a value: a token
# followed by -<digit> is never a literal.
_LITERAL_RE = re.compile(r"\b[A-Z][A-Z0-9_]{2,}\b(?!-\d)")
# Words that look like literals but are vocabulary, not values.
_NOT_LITERALS = {"HTML", "JSON", "ISO", "UTC", "SQL", "API", "URL", "HTTP", "HTTPS",
                 "DB", "UUID", "CSV", "NULL", "TRUE", "FALSE", "GET", "POST", "PUT",
                 "PATCH", "DELETE", "INT", "STR",
                 # prose emphasis: contracts shout these in field descriptions ("NOT trimmed",
                 # "NEVER the clear value", "UNCHANGED from …") — they say nothing about the value
                 "NOT", "NEVER", "ONLY", "MUST", "NEW", "AND", "ALL", "ANY", "EXACTLY",
                 "UNCHANGED", "ALWAYS", "NONE", "SAME"}


def normalize_path(path: str) -> str:
    """`/lots/{id}/spots?x=1` and `/lots/{lot_id}/spots` are the SAME endpoint.

    Contracts name path params inconsistently ({id} vs {lot_id}) and sometimes carry an example
    query string in the path. Neither changes which handler is being described.
    """
    p = (path or "").split("?", 1)[0].strip().rstrip("/") or "/"
    return _PARAM_RE.sub("{}", p)


def endpoint_keys(contract: dict) -> List[Tuple[str, str]]:
    """[(METHOD, normalized_path), …] for every endpoint the contract declares."""
    out = []
    for ep in contract.get("endpoints") or []:
        if isinstance(ep, dict) and ep.get("method") and ep.get("path"):
            out.append((str(ep["method"]).strip().upper(), normalize_path(str(ep["path"]))))
    return out


def _status_of(success) -> Optional[int]:
    try:
        return int(success.get("status")) if isinstance(success, dict) else None
    except (TypeError, ValueError):
        return None


def _success_body(contract: dict, key: Optional[Tuple[str, str]] = None) -> Optional[dict]:
    """The response body dict for `key`, preferring the endpoint's own `success` over the
    contract-level one (multi-endpoint contracts carry a `success` inside each endpoint object).

    The contract-level body stands in for an endpoint only when it is ABOUT that endpoint: the
    contract declares one endpoint, or the top-level status is that endpoint's own status and no
    other endpoint answers with it. ONODE-35 (8 Nov 2026): its top-level body described
    GET /passes/{id} (200), its POST /passes body was prose, and the gate compared that GET body
    with ONODE-29's POST body — "price is ['THB'] … but ['ONODE'] in yours" — three rejections of
    a card that changes no response, and the round ended BLOCKED."""
    endpoints = [ep for ep in contract.get("endpoints") or [] if isinstance(ep, dict)]
    mine = None
    if key:
        for ep in endpoints:
            if (str(ep.get("method", "")).upper(), normalize_path(str(ep.get("path", "")))) != key:
                continue
            mine = ep
            body = (ep.get("success") or {}).get("body") if isinstance(ep.get("success"), dict) else None
            if isinstance(body, dict):
                return body
    top = contract.get("success") if isinstance(contract.get("success"), dict) else None
    body = top.get("body") if top else None
    if not isinstance(body, dict):
        return None
    if key is None or mine is None or len(endpoints) <= 1:
        return body
    my_status, top_status = _status_of(mine.get("success")), _status_of(top)
    if my_status is None or top_status != my_status:
        return None
    if sum(1 for ep in endpoints if _status_of(ep.get("success")) == my_status) > 1:
        return None
    return body


def _literals(value: Any) -> set:
    """SCREAMING_CASE tokens inside a field's description — the enum values it can take."""
    if not isinstance(value, str):
        return set()
    return {t for t in _LITERAL_RE.findall(value) if t not in _NOT_LITERALS}


def _error_details(contract: dict) -> set:
    out = set()
    for e in contract.get("error_contract") or []:
        if isinstance(e, dict) and isinstance(e.get("body"), dict):
            detail = e["body"].get("detail")
            if isinstance(detail, str) and detail.strip():
                out.add(detail.strip())
    return out


def _declared_breaks(contract: dict) -> set:
    """Names the contract explicitly declares it is breaking, via `breaking_changes`.

    Same shape as `no_error_cases_reason`: an escape hatch that requires the author to NAME the
    thing and say why, so a deliberate break reads differently from an accidental one and Themis
    sees it flagged rather than hidden.
    """
    declared = set()
    for item in contract.get("breaking_changes") or []:
        if isinstance(item, dict):
            name, reason = item.get("field") or item.get("name"), item.get("reason")
            if isinstance(name, str) and isinstance(reason, str) and len(reason.strip()) >= 20:
                declared.add(name.strip())
    return declared


def _iter_contracts(source):
    """(key, contract) pairs from either a {key: contract} mapping — what
    `core.contract_store.delivered_contracts` yields, i.e. the project's origin/main — or a
    directory of <KEY>.json files. Both callers of the compat gate (Prometheus's save, Themis's
    review) must see the SAME priors; the mapping form is what lets a process with no clone
    ask the identical question."""
    if isinstance(source, dict):
        for key, data in source.items():
            yield str(key), data
        return
    if not source or not os.path.isdir(source):
        return
    for fname in os.listdir(source):
        if not fname.endswith(".json"):
            continue
        try:
            with open(os.path.join(source, fname), encoding="utf-8") as f:
                yield fname[:-5], json.load(f)
        except (OSError, ValueError):
            continue


def load_prior_contracts(contract_dir, ticket: str) -> List[dict]:
    """Contracts from the same project that came BEFORE this ticket, newest-first.

    `contract_dir` is a {key: contract} mapping (delivered_contracts) or a directory path.

    Same project only: a PLRS card must not be measured against SCRUM's `/check-password`.
    EARLIER only: a card that extends an endpoint always carries a higher number than the card
    that created it, so "already ships" means a lower number. Without that bound, re-validating a
    delivered contract flags it against its own successor — PLRS-5 would be told it breaks
    PLRS-55, which is exactly backwards. Newest-first so the most recent definition of a shared
    surface wins.
    """
    ticket = (ticket or "").strip().upper()
    project = ticket.split("-")[0] if "-" in ticket else ticket
    if not project:
        return []
    try:
        my_number = int(ticket.rsplit("-", 1)[1])
    except (IndexError, ValueError):
        return []

    loaded = []
    for key, data in _iter_contracts(contract_dir):
        key = key.strip().upper()
        if key == ticket or not key.startswith(project + "-"):
            continue
        if not isinstance(data, dict):
            continue
        try:
            number = int(key.rsplit("-", 1)[1])
        except (IndexError, ValueError):
            continue
        if number >= my_number:
            continue
        data.setdefault("ticket", key)
        loaded.append((number, data))
    return [d for _, d in sorted(loaded, key=lambda t: -t[0])]


def check_endpoint_compat(contract: dict, contract_dir) -> List[str]:
    """Compare each reused endpoint against the contract that already defined it.

    Returns a list of error strings (empty = pass). Every message quotes the prior definition
    verbatim, because the fix is almost always "copy that back in" and the model cannot copy what
    it was never shown.
    """
    if not isinstance(contract, dict):
        return []
    mine = endpoint_keys(contract)
    if not mine:
        return []

    priors = load_prior_contracts(contract_dir, contract.get("ticket") or "")
    if not priors:
        return []

    declared = _declared_breaks(contract)
    my_details = _error_details(contract)
    errors: List[str] = []
    seen: set = set()

    for key in mine:
        if key in seen:
            continue
        seen.add(key)
        prior = next((p for p in priors if key in endpoint_keys(p)), None)
        if prior is None:
            continue                                  # brand-new endpoint — nothing to preserve
        prior_key = prior.get("ticket", "?")
        method, path = key

        # ── 1. a response key that disappears is a rename or a drop, never an extension ──────
        old_body, new_body = _success_body(prior, key), _success_body(contract, key)
        if isinstance(old_body, dict) and isinstance(new_body, dict):
            lost = [k for k in old_body if k not in new_body and k not in declared]
            if lost:
                errors.append(
                    f"{method} {path} already ships (defined by {prior_key}), and your `success.body` "
                    f"DROPS the field(s) {lost}. Every client of that response breaks. The delivered "
                    f"body is:\n      {json.dumps(old_body, ensure_ascii=False)}\n"
                    f"    Keep those keys with those names and ADD yours alongside them. If a rename "
                    f"is genuinely the deliverable, declare it: "
                    f"\"breaking_changes\": [{{\"field\": \"{lost[0]}\", \"reason\": \"<why the old "
                    f"name cannot stay, >= 20 chars>\"}}].")

            # ── 2. an enum value that is REPLACED (SOFT_LOCKED -> CONFIRMED) ────────────────
            for field, old_value in old_body.items():
                if field in declared or field not in new_body:
                    continue
                old_lits, new_lits = _literals(old_value), _literals(new_body[field])
                if old_lits and new_lits and not (old_lits & new_lits):
                    errors.append(
                        f"{method} {path}: `success.body.{field}` is {sorted(old_lits)} in the "
                        f"delivered contract ({prior_key}) but {sorted(new_lits)} in yours. A "
                        f"response VALUE that already ships cannot change — if the new value is "
                        f"reached through a LATER step (a confirm call, a sweep), this endpoint "
                        f"still returns the old one. State the state machine in business_rules "
                        f"instead of redefining the response.")

        # ── 3. an error message that stops being produced ───────────────────────────────────
        # Only when the prior contract describes exactly ONE endpoint: its error_contract is then
        # unambiguously about THIS endpoint. A multi-endpoint prior cannot attribute its messages.
        if len(endpoint_keys(prior)) == 1:
            lost_msgs = sorted(d for d in _error_details(prior)
                               if d not in my_details and d not in declared)
            if lost_msgs:
                errors.append(
                    f"{method} {path}: error message(s) that already ship are missing from your "
                    f"`error_contract` — " + "; ".join(f'"{m}"' for m in lost_msgs) +
                    f" (from {prior_key}). Tests assert these strings verbatim, so rewording one is "
                    f"a breaking change even when the status code is unchanged. Copy the delivered "
                    f"wording exactly and add new conditions alongside it.")

    return errors
