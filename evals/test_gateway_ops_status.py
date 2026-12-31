"""No-LLM gate: /monitor's ops chips have a working source (`GET /ops/status`).

**Why (31 Dec 2026).** c88a047 (29 Oct) rewrote the gateway's `.env` finders and, in the same
sweep, the two loops in `ops_status` that look for `logs/merge_watcher_state.json` and
`logs/kb_sync_state.json`. Those loops stopped defining `base`, so every call raised NameError
and answered 500. /monitor showed "ops: gateway ไม่ตอบ" for two months and nobody read it as a
bug: the chip looked like the gateway being down, not like a crash.

This drives the real endpoint in-process against a temporary root holding the two state files.

    python evals/test_gateway_ops_status.py
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from fastapi.testclient import TestClient  # noqa: E402

import a2a.gateway as g  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(("  ✅ " if ok else "  ❌ ") + name + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


print("§1 /ops/status answers, and reads the state files under the root")
with tempfile.TemporaryDirectory() as root:
    os.makedirs(os.path.join(root, "logs"))
    with open(os.path.join(root, "logs", "merge_watcher_state.json"), "w", encoding="utf-8") as f:
        json.dump({"seen": {"1": 1, "2": 1}, "watermark": "2026-12-31T10:00:00Z"}, f)
    with open(os.path.join(root, "logs", "kb_sync_state.json"), "w", encoding="utf-8") as f:
        json.dump({"ok": True, "drift_clean": True}, f)
    real = g._state_roots
    g._state_roots = lambda: ("/nonexistent-olympus-root", root)
    try:
        r = TestClient(g.app).get("/ops/status")
    finally:
        g._state_roots = real
    check("status 200", r.status_code == 200, f"got {r.status_code}")
    d = r.json() if r.status_code == 200 else {}
    w, kb = d.get("watcher", {}), d.get("kb_sync", {})
    check("merge watcher read (fresh file = alive, 2 PRs seen)",
          w.get("alive") is True and w.get("seen_prs") == 2, str(w))
    check("kb sync read (fresh file = alive, ok, drift clean)",
          kb.get("alive") is True and kb.get("ok") is True and kb.get("drift_clean") is True, str(kb))

print("§2 no state files anywhere = not alive, still 200")
with tempfile.TemporaryDirectory() as root:
    real = g._state_roots
    g._state_roots = lambda: (root,)
    try:
        r = TestClient(g.app).get("/ops/status")
    finally:
        g._state_roots = real
    check("status 200", r.status_code == 200, f"got {r.status_code}")
    d = r.json() if r.status_code == 200 else {}
    check("watcher and kb sync not alive",
          d.get("watcher", {}).get("alive") is False and d.get("kb_sync", {}).get("alive") is False, str(d))

print("§3 gate 3's mode is shown per project (THEMIS_<P>_GATE3_MODE), retired projects left out")
os.environ["THEMIS_ZZTEST_GATE3_MODE"] = "auto"
os.environ["THEMIS_ZZOLD_GATE3_MODE"] = "blocking"
os.environ["KB_RETIRED_PROJECTS"] = "ZZOLD"
try:
    r = TestClient(g.app).get("/ops/status")
finally:
    for k in ("THEMIS_ZZTEST_GATE3_MODE", "THEMIS_ZZOLD_GATE3_MODE", "KB_RETIRED_PROJECTS"):
        os.environ.pop(k, None)
gp = r.json().get("gate3_projects", {}) if r.status_code == 200 else {}
check("a project's own mode is listed", gp.get("ZZTEST") == "auto", str(gp))
check("a retired project is not", "ZZOLD" not in gp, str(gp))
check("the global key is not read as a project", "" not in gp and "THEMIS" not in gp, str(gp))
html = open(os.path.join(os.path.dirname(g.__file__), "monitor.html"), encoding="utf-8").read()
check("the monitor chip reads gate3_projects", "gate3_projects" in html)

print()
if failures:
    print(f"❌ {len(failures)} failed: {failures}")
    sys.exit(1)
print("✅ all passed")
