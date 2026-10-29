# -*- coding: utf-8 -*-
"""SCRUM-59: merge watcher — PR ที่ merge แล้วต้องถูก deploy เสมอ แต่ห้าม deploy ซ้ำ/ย้อนประวัติ

หลัก: _decide เป็น pure function — ตัดสินจาก (PR list, state, gate) โดยไม่แตะ network
"""
import os
import sys
from datetime import datetime, timedelta, timezone

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from run_merge_watcher import _decide, _extract_key, _repo_slug

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


NOW = datetime.now(timezone.utc)


def pr(num, title="", branch="", merged_min_ago=5, body=""):
    return {"number": num, "title": title, "head": {"ref": branch}, "body": body,
            "merged_at": (NOW - timedelta(minutes=merged_min_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")}


def state(watermark_min_ago=60, seen=None):
    return {"seen": dict(seen or {}),
            "watermark": (NOW - timedelta(minutes=watermark_min_ago)).isoformat()}


GATE_CLOSED = lambda k: (False, "no deploy signal")  # noqa: E731
GATE_OPEN = lambda k: (True, "already deployed")     # noqa: E731

print("== key extraction: title / branch / body (regex เดียวกับ webhook) ==")
check("from title", _extract_key(pr(1, title="PLRS-103: leaflet maps")) == "PLRS-103")
check("from branch", _extract_key(pr(1, branch="feature/PLRS-99-hephaestus")) == "PLRS-99")
check("from body", _extract_key(pr(1, body="closes SCRUM-58")) == "SCRUM-58")
check("no key -> None", _extract_key(pr(1, title="chore: tidy readme")) is None)

print("== decide: merge ใหม่ที่ QA ยังไม่มี -> action ==")
st = state()
acts = _decide([pr(10, title="PLRS-50 browser tests")], st, GATE_CLOSED)
check("new merge behind closed gate -> deploy action",
      [(n, k) for n, k, _d in acts] == [("10", "PLRS-50")])
check("decided PR is remembered", "10" in st["seen"])

print("== ห้าม deploy ซ้ำ: gate เปิด (โค้ดอยู่บน QA แล้ว เช่นเส้น gate3 auto) -> ข้าม ==")
st = state()
acts = _decide([pr(11, title="PLRS-51 done")], st, GATE_OPEN)
check("already-live merge -> no action", acts == [])
check("...but still remembered (no re-decide next round)", "11" in st["seen"])

print("== ห้าม replay ประวัติ: merge เก่ากว่า watermark -> ข้าม ==")
st = state(watermark_min_ago=10)
acts = _decide([pr(12, title="PLRS-40 old", merged_min_ago=30)], st, GATE_CLOSED)
check("pre-watermark merge -> no action", acts == [])

print("== idempotent: PR ที่เคยตัดสินแล้วไม่ถูกตัดสินซ้ำ ==")
st = state(seen={"13": "whenever"})
acts = _decide([pr(13, title="PLRS-41 seen already")], st, GATE_CLOSED)
check("seen PR -> no action", acts == [])

print("== PR ไม่มี ticket key -> จดแล้วข้าม ==")
st = state()
acts = _decide([pr(14, title="chore: bump deps")], st, GATE_CLOSED)
check("keyless merge -> no action, remembered", acts == [] and "14" in st["seen"])

print("== หลาย PR ผสมกัน -> เฉพาะที่เข้าเงื่อนไข ตามลำดับ ==")
st = state(seen={"20": "x"})
acts = _decide([
    pr(20, title="PLRS-1 seen"),
    pr(21, title="PLRS-2 live"),
    pr(22, title="PLRS-3 needs deploy"),
    pr(23, title="no key here"),
], st, lambda k: (k == "PLRS-2", "detail"))
check("only the undeployed keyed new PR survives",
      [(n, k) for n, k, _d in acts] == [("22", "PLRS-3")])

print("== repo slug parse ==")
check("owner/repo from DEV_REPO_URL", "/" in _repo_slug())

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
