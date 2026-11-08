# -*- coding: utf-8 -*-
"""Offline unit tests for the endpoint-reuse compatibility gate (no LLM, no DB needed).

The gate this covers is what PLRS-55 walked straight through: a contract that reuses a delivered
endpoint's URL but redefines its response. Every other design gate judges a contract against
ITSELF, so only this one can catch it.

Run after any change to core/contract_compat.py:
    python evals/test_contract_compat.py
"""
import json
import os
import shutil
import sys
import tempfile

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from core.contract_compat import (  # noqa: E402
    check_endpoint_compat, normalize_path, load_prior_contracts,
)

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  PASS {name}")
    else:
        failures.append(name)
        print(f"  FAIL {name} {detail}")


# The delivered POST /bookings, copied from PLRS-5's real contract (which matches the shipped code).
DELIVERED = {
    "ticket": "PLRS-5",
    "endpoints": [{"method": "POST", "path": "/bookings"}],
    "success": {"status": 201, "body": {
        "reservation_id": "int > 0", "spot_id": "int > 0", "status": "SOFT_LOCKED",
        "lock_ttl_sec": 300, "price": "int"}},
    "error_contract": [
        {"condition": "driver_id missing", "status": 400, "body": {"detail": "Driver ID is required"}},
        {"condition": "no spot", "status": 409,
         "body": {"detail": "No free spot available for the requested window"}},
    ],
}


def extending(**success_body):
    """A PLRS-55-shaped contract reusing POST /bookings, with a caller-supplied success body."""
    return {
        "ticket": "PLRS-55",
        "endpoints": [{"method": "POST", "path": "/bookings"}],
        "success": {"status": 201, "body": success_body},
        "error_contract": list(DELIVERED["error_contract"]),
    }


workdir = tempfile.mkdtemp(prefix="contract_compat_")
try:
    with open(os.path.join(workdir, "PLRS-5.json"), "w", encoding="utf-8") as f:
        json.dump(DELIVERED, f)

    print("== 1. path normalisation ==")
    check("query string ignored", normalize_path("/lots/{id}?from=&to=") == "/lots/{}")
    check("param NAME ignored", normalize_path("/lots/{lot_id}/spots") == normalize_path("/lots/{id}/spots"))
    check("trailing slash ignored", normalize_path("/bookings/") == "/bookings")

    print("\n== 2. the PLRS-55 regression: every field renamed ==")
    broken = extending(id="int", driver_id="int", lot_id="int", spot_id="int",
                       start_time="string", end_time="string", total_price="int",
                       status="string 'CONFIRMED'")
    errs = check_endpoint_compat(broken, workdir)
    blob = " ".join(errs)
    check("rejected", bool(errs), errs)
    check("names the dropped fields", all(k in blob for k in
                                          ("reservation_id", "lock_ttl_sec", "price")), blob)
    check("names the prior ticket", "PLRS-5" in blob, blob)
    check("quotes the delivered body so it can be copied back", '"reservation_id": "int > 0"' in blob, blob)
    check("catches the SOFT_LOCKED -> CONFIRMED flip",
          any("SOFT_LOCKED" in e and "CONFIRMED" in e for e in errs), blob)

    print("\n== 3. a reworded error string is a breaking change ==")
    reworded = extending(**DELIVERED["success"]["body"])
    reworded["error_contract"] = [
        {"condition": "driver_id missing", "status": 400, "body": {"detail": "Driver is required"}},
        {"condition": "no spot", "status": 409,
         "body": {"detail": "No free spot available for the requested window"}},
    ]
    errs = check_endpoint_compat(reworded, workdir)
    check("rejected", bool(errs), errs)
    check("names the lost message", "Driver ID is required" in " ".join(errs), errs)

    print("\n== 4. a genuine EXTENSION passes ==")
    extended = extending(reservation_id="int > 0", spot_id="int > 0", status="SOFT_LOCKED",
                         lock_ttl_sec=300, price="int", overnight="bool (echoed)")
    check("adding a field is allowed", check_endpoint_compat(extended, workdir) == [], "")

    print("\n== 5. an added error case passes ==")
    more_errors = extending(**DELIVERED["success"]["body"])
    more_errors["error_contract"] = DELIVERED["error_contract"] + [
        {"condition": "flag contradicts times", "status": 400,
         "body": {"detail": "Overnight booking requires an end time at or before the start time"}}]
    check("adding an error case is allowed", check_endpoint_compat(more_errors, workdir) == [], "")

    print("\n== 6. a brand-new endpoint has nothing to preserve ==")
    fresh = {"ticket": "PLRS-56", "endpoints": [{"method": "GET", "path": "/health"}],
             "success": {"status": 200, "body": {"ok": "bool"}}, "error_contract": []}
    check("unrelated endpoint passes", check_endpoint_compat(fresh, workdir) == [], "")

    print("\n== 7. a declared break is allowed through ==")
    declared = extending(id="int", spot_id="int", status="SOFT_LOCKED",
                         lock_ttl_sec=300, price="int")
    declared["breaking_changes"] = [{
        "field": "reservation_id",
        "reason": "the API is being versioned to v2 and every resource id is renamed to `id`"}]
    check("declared rename passes", check_endpoint_compat(declared, workdir) == [], "")
    declared["breaking_changes"] = [{"field": "reservation_id", "reason": "why not"}]
    check("a too-short reason is not a declaration",
          bool(check_endpoint_compat(declared, workdir)), "")

    print("\n== 8. direction: only EARLIER tickets are 'already shipping' ==")
    # Re-validating the delivered contract must not flag it against its own successor.
    with open(os.path.join(workdir, "PLRS-55.json"), "w", encoding="utf-8") as f:
        json.dump(broken, f)
    check("PLRS-5 is not judged against PLRS-55", check_endpoint_compat(DELIVERED, workdir) == [], "")
    check("PLRS-55 is still judged against PLRS-5", bool(check_endpoint_compat(broken, workdir)), "")
    os.remove(os.path.join(workdir, "PLRS-55.json"))

    print("\n== 9. cross-project contracts never compare ==")
    scrum = {"ticket": "SCRUM-29", "endpoints": [{"method": "POST", "path": "/bookings"}],
             "success": {"status": 200, "body": {"score": "int"}}, "error_contract": []}
    check("SCRUM is not measured against PLRS", check_endpoint_compat(scrum, workdir) == [], "")
    check("prior loading is project-scoped", load_prior_contracts(workdir, "SCRUM-29") == [], "")

    print("\n== 10. malformed input degrades quietly, never raises ==")
    for junk in (None, [], {"endpoints": "nope"}, {"ticket": "PLRS-9", "endpoints": [{}]},
                 {"ticket": "PLRS-9", "endpoints": [{"method": "POST", "path": "/bookings"}],
                  "success": "prose, not a dict"}):
        try:
            check_endpoint_compat(junk, workdir)
        except Exception as e:  # noqa: BLE001
            check(f"no crash on {junk!r}", False, repr(e))
    check("no crash on malformed contracts", True)
    check("missing directory is not an error", check_endpoint_compat(DELIVERED, "/nope/nope") == [], "")

    print("\n== 11. the top-level body speaks only for ITS endpoint (ONODE-35, 8 Nov 2026) ==")
    # ONODE-29 shape: POST /passes 201 (prose per endpoint) + GET reconciliation 200; the
    # top-level body describes the POST.
    post_body = {"price": "quotePass price as an integer (THB)", "currency": "always \"THB\"",
                 "txn_id": "the gateway txn_id on a SUCCESS charge, echoed exactly (NOT trimmed)",
                 "status": "always the literal string \"ACTIVE\""}
    onode29 = {"ticket": "ONODE-29",
               "endpoints": [{"method": "POST", "path": "/passes", "success": {"status": 201, "body": "prose"}},
                             {"method": "GET", "path": "/passes/reconciliation",
                              "success": {"status": 200, "body": "prose"}}],
               "success": {"status": 201, "body": post_body}}
    get_body = {"price": "stored price — unchanged from ONODE-32", "currency": "always \"THB\"",
                "txn_id": "the stored txn_id MASKED; NEVER the clear value — unchanged from ONODE-32",
                "status": "stored status, e.g. \"ACTIVE\""}
    onode32 = {"ticket": "ONODE-32",
               "endpoints": [{"method": "GET", "path": "/passes/{id}", "success": {"status": 200, "body": "prose"}}],
               "success": {"status": 200, "body": dict(get_body)}}
    priors = {"ONODE-29": onode29, "ONODE-32": onode32}

    def onode35(top_body, get_status=200, post_status=201):
        return {"ticket": "ONODE-35",
                "endpoints": [{"method": "GET", "path": "/passes/{id}",
                               "success": {"status": get_status, "body": "UNCHANGED from ONODE-32"}},
                              {"method": "POST", "path": "/passes",
                               "success": {"status": post_status, "body": "UNCHANGED from ONODE-29"}}],
                "success": {"status": 200, "body": top_body}}

    errs = check_endpoint_compat(onode35(dict(get_body)), priors)
    check("a GET body is never judged as the POST's", errs == [], str(errs))
    changed = dict(get_body, status="always \"EXPIRED\"")
    errs = check_endpoint_compat(onode35(changed), priors)
    check("the GET it describes is still judged (ACTIVE -> EXPIRED caught)",
          len(errs) == 1 and "GET /passes/{}" in errs[0] and "status" in errs[0], str(errs))
    errs = check_endpoint_compat(onode35(changed, post_status=200), priors)
    check("two endpoints on the same status: the top-level body speaks for neither", errs == [], str(errs))
    one = {"ticket": "ONODE-36", "endpoints": [{"method": "GET", "path": "/passes/{id}"}],
           "success": {"status": 200, "body": changed}}
    check("a single-endpoint contract still uses its top-level body",
          len(check_endpoint_compat(one, priors)) == 1, "")
    # prose emphasis and card keys are not values
    single29 = {"ticket": "ONODE-29", "endpoints": [{"method": "POST", "path": "/passes"}],
                "success": {"status": 201, "body": post_body}}
    reworded = {"ticket": "ONODE-35", "endpoints": [{"method": "POST", "path": "/passes"}],
                "success": {"status": 201, "body": dict(
                    post_body, txn_id="the gateway txn_id — UNCHANGED from ONODE-29, MUST stay clear here",
                    price="quotePass price — unchanged from ONODE-29")}}
    errs = check_endpoint_compat(reworded, {"ONODE-29": single29})
    check("NOT / UNCHANGED / MUST and 'ONODE-29' are not enum values", errs == [], str(errs))
finally:
    shutil.rmtree(workdir, ignore_errors=True)

print()
if failures:
    print(f"FAILED: {len(failures)} -> {failures}")
    sys.exit(1)
print("ALL TESTS PASSED")
