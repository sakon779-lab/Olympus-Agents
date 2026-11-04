# -*- coding: utf-8 -*-
"""Several apps in one repo — each card works in ITS app's stack; a single-app repo is unchanged.

`.olympus/project.json` may declare "apps": {name: partial manifest} + "default_app". The card's
app is its design contract's `app`; an app entry is laid over the top level one level deep. ONODE
is the proof: its real manifest, rewritten as apps {api (default), mobile}, must answer an API
card EXACTLY as the single-app manifest does today.
"""
import json
import os
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import settings  # noqa: E402

settings.CURRENT_AGENT_NAME = "Hephaestus"
import core.contract_store as cs  # noqa: E402
import core.roles as roles  # noqa: E402
import core.tools.project_manifest as pm  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


ONODE = {  # origin/main of olympus-node-demo, 4 Nov 2026
    "stack": {"app": "node-ts", "e2e": "playwright"},
    "deploy": {"project": "onode_qa", "compose": "docker-compose.qa.yml", "url": "http://localhost:8006",
               "health_path": "/health", "mock_url": "http://localhost:1087"},
    "qa": {"service": "node_demo"},
    "ci": {"kind": "jenkins", "regression": "Olympus-ONODE-Regression"},
}
MONO = {
    "deploy": ONODE["deploy"], "ci": ONODE["ci"],
    "apps": {
        "api": {"root": ".", "stack": ONODE["stack"], "qa": ONODE["qa"]},
        "mobile": {"root": "mobile/", "stack": {"app": "react-native", "e2e": "maestro"},
                   "qa": {"service": "node_demo_mobile"},
                   "toolchain": {"test": "npm --prefix mobile test"},
                   "ci": {"kind": "none"}},
    },
    "default_app": "api",
}
CONTRACT_APP = {}
orig_cfg = cs.contract_from_git
cs.contract_from_git = lambda key, base_branch="main": {"app": CONTRACT_APP[key]} if key in CONTRACT_APP else None
try:
    print("== 1. a single-app repo is untouched ==")
    check("no apps → the manifest comes back as it was", pm.for_card(dict(ONODE), "ONODE-4") == ONODE)

    print("\n== 2. ONODE as a monorepo: an API card sees exactly what it sees today ==")
    api = pm.for_card(MONO, "ONODE-4")          # no contract app → default_app
    same = {k: api.get(k) for k in ONODE} == ONODE
    check("every key an API card reads (stack, deploy, qa, ci) is identical", same,
          {k: (api.get(k), ONODE[k]) for k in ONODE if api.get(k) != ONODE[k]})
    check("...and it knows which app it is, and which apps exist",
          api["app"] == "api" and api["apps_declared"] == ["api", "mobile"])
    CONTRACT_APP["ONODE-12"] = "api"
    check("a contract that says app=api → the same view", {k: pm.for_card(MONO, "ONODE-12").get(k) for k in ONODE} == ONODE)

    print("\n== 3. a mobile card works in the mobile app's stack ==")
    CONTRACT_APP["ONODE-20"] = "mobile"
    mob = pm.for_card(MONO, "ONODE-20")
    check("stack = react-native + maestro", mob["stack"] == {"app": "react-native", "e2e": "maestro"}, mob["stack"])
    check("an object key merges, the app's value wins (ci.kind none, regression kept)",
          mob["ci"] == {"kind": "none", "regression": "Olympus-ONODE-Regression"}, mob["ci"])
    check("its own QA folder and toolchain", mob["qa"] == {"service": "node_demo_mobile"}
          and mob["toolchain"]["test"] == "npm --prefix mobile test")
    check("shared keys it does not override stay shared (deploy)", mob["deploy"] == ONODE["deploy"])

    print("\n== 4. loud on what cannot be honoured ==")
    CONTRACT_APP["ONODE-21"] = "watch"
    for name, data, key in (("a contract naming an undeclared app", MONO, "ONODE-21"),
                            ("default_app not in apps", {**MONO, "default_app": "web"}, "ONODE-4"),
                            ("apps that are not objects", {"apps": {"api": "node-ts"}}, "ONODE-4")):
        try:
            pm.for_card(data, key)
            check(f"{name} → ValueError", False)
        except ValueError:
            check(f"{name} → ValueError", True)

    print("\n== 5. the stack every agent resolves follows the card's app (real git-less workspace) ==")
    tmp = tempfile.mkdtemp()
    ws = os.path.join(tmp, "onode_Hephaestus")
    os.makedirs(os.path.join(ws, ".git"))
    os.makedirs(os.path.join(ws, ".olympus"))
    with open(os.path.join(ws, ".olympus", "project.json"), "w", encoding="utf-8") as f:
        json.dump(MONO, f)
    S = type(settings)                       # pydantic: patch the method on the class
    orig_ws = S.workspace_for
    S.workspace_for = lambda self, agent, key: ws if agent == "Hephaestus" else os.path.join(tmp, "none")
    try:
        roles.forget_declared()
        check("API card → Hephaestus node-ts, Artemis playwright",
              roles.stack_for("Hephaestus", "ONODE-4") == "node-ts" and roles.stack_for("Artemis", "ONODE-4") == "playwright")
        check("mobile card → Hephaestus react-native, Artemis maestro",
              roles.stack_for("Hephaestus", "ONODE-20") == "react-native"
              and roles.stack_for("Artemis", "ONODE-20") == "maestro")
        check("declared_project carries the app's qa (Artemis's folder)",
              roles.declared_project("ONODE-20")["qa"]["service"] == "node_demo_mobile")
        check("load_manifest(workspace, key) answers as the card's app too",
              pm.load_manifest(ws, "ONODE-20")["stack"]["app"] == "react-native")

        print("\n== 6. the designer chooses the app, and the choice is checked ==")
        from agents.prometheus.agent import _apps_brief, _check_app
        check("Prometheus is told the apps", "['api', 'mobile']" in _apps_brief("Design ONODE-30"))
        check("a contract without app is refused", _check_app({"ticket": "ONODE-30"}) != [])
        check("app=mobile is accepted", _check_app({"ticket": "ONODE-30", "app": "mobile"}) == [])
    finally:
        S.workspace_for = orig_ws
        roles.forget_declared()

    print("\n== 7. publishing a contract drops the cached copies (same-process chain) ==")
    cs._FROM_GIT_CACHE[("ws", "ONODE-20")] = (0, {"app": "api"})
    cs.forget("ONODE-20")
    check("contract_store.forget clears the card's git cache", ("ws", "ONODE-20") not in cs._FROM_GIT_CACHE)
finally:
    cs.contract_from_git = orig_cfg

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
