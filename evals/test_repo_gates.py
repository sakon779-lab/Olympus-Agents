"""No-LLM eval: a repo's declared gates (.olympus/gates.json) decide, and an agent cannot override them.

    python evals/test_repo_gates.py
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.tools.repo_gates import format_gate_report, run_repo_gates  # noqa: E402
from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

PY = f'"{sys.executable}"'
failures = []


def check(name, cond):
    print(("  PASS " if cond else "  FAIL ") + name)
    if not cond:
        failures.append(name)


def repo(gates=None, raw=None, files=()):
    ws = tempfile.mkdtemp()
    for f in files:
        open(os.path.join(ws, f), "w").close()
    if gates is not None or raw is not None:
        os.makedirs(os.path.join(ws, ".olympus"))
        with open(os.path.join(ws, ".olympus", "gates.json"), "w", encoding="utf-8") as fh:
            fh.write(raw if raw is not None else json.dumps({"gates": gates}))
    return ws


res = run_repo_gates(repo())
check("no gates file -> ok, but says nothing was declared", res["ok"] and not res["declared"]
      and "no .olympus" in format_gate_report(res).replace("\\", "/"))

res = run_repo_gates(repo([{"name": "green", "run": f"{PY} -c \"print('fine')\""}]))
check("a passing gate passes", res["ok"] and res["results"][0]["status"] == "passed")

res = run_repo_gates(repo([{"name": "green", "run": f"{PY} -c \"pass\""},
                           {"name": "spec", "run": f"{PY} -c \"import sys; print('2 fail'); sys.exit(1)\""}]))
check("one failing gate fails the whole run", not res["ok"])
check("the report names the failing gate and its output",
      "spec: failed" in format_gate_report(res) and "2 fail" in format_gate_report(res))

res = run_repo_gates(repo([{"name": "answer-spec", "run": f"{PY} -c \"import sys; sys.exit(1)\"",
                            "if_exists": "index.mjs"}]))
check("if_exists skips a gate whose target does not exist yet",
      res["ok"] and res["results"][0]["status"] == "skipped")
res = run_repo_gates(repo([{"name": "answer-spec", "run": f"{PY} -c \"import sys; sys.exit(1)\"",
                            "if_exists": "index.mjs"}], files=["index.mjs"]))
check("...and runs it once the target exists", not res["ok"])

os.environ["PR_TITLE"] = "fix [allow-protected]"
res = run_repo_gates(repo([{"name": "override", "run":
                            f"{PY} -c \"import os, sys; sys.exit(1 if 'allow-protected' in os.environ.get('PR_TITLE','') else 0)\""}]))
check("PR_TITLE is forced empty: an agent cannot use the human [allow-protected] override", res["ok"])
del os.environ["PR_TITLE"]

res = run_repo_gates(repo(raw="{not json"))
check("an unreadable gates file FAILS loudly instead of being skipped", not res["ok"] and res["declared"])
res = run_repo_gates(repo(gates=[{"name": "no-run"}]))
check("a gate without a 'run' command fails the file", not res["ok"])

# ── commit-claim ต่อเข้า repo_gates แล้ว (22 ต.ค. 2026) ───────────────────────
# ต่อที่ run_repo_gates เพราะเป็นจุดเดียวที่ทั้งสามเส้นทางผ่าน: create_pr/task_complete ของ
# Hephaestus, gate 3, และ run_project_checks() ของ Artemis
print("\n== commit-claim ใน repo_gates ==")
import subprocess as _sp  # noqa: E402
import tempfile as _tf, shutil as _sh, os as _os  # noqa: E402
from core.tools.repo_gates import run_repo_gates, format_gate_report  # noqa: E402


def _mk(msg, lines):
    with open(_os.path.join(_r, "f.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))
    _sp.run(["git", "-C", _r, "add", "f.txt"], capture_output=True)
    _sp.run(["git", "-C", _r, "commit", "-m", msg], capture_output=True)


_r = _tf.mkdtemp()
try:
    _sp.run(["git", "-C", _r, "init", "-q"], capture_output=True)
    _sp.run(["git", "-C", _r, "config", "user.email", "t@t"], capture_output=True)
    _sp.run(["git", "-C", _r, "config", "user.name", "t"], capture_output=True)
    _mk("seed", ["a", "b", "c", "d"])

    res = run_repo_gates(_r)
    names = [x["name"] for x in res["results"]]
    check("commit-claim ถูกเรียกแม้รีโปไม่ประกาศ gate เลย", "commit-claim" in names)
    check("รีโปที่ไม่ประกาศ gate ยังนับว่า declared=False", res["declared"] is False)

    _mk("Chore: allow the new thing", ["a"])          # อ้างว่าเพิ่ม แต่ลบ
    res = run_repo_gates(_r)
    cc = [x for x in res["results"] if x["name"] == "commit-claim"][0]
    # 23 ต.ค. 2026: เปลี่ยนจาก warned เป็น failed — บล็อกจริง
    # ที่ยอมให้บล็อกเพราะสิ่งที่มันบล็อกคือ "ข้อความ" ซึ่งแก้ได้ใน git commit --amend
    # ไม่ใช่โค้ดที่ต้องรื้อทั้งรอบ
    check("ข้อความไม่ตรง diff -> status 'failed'", cc["status"] == "failed")
    check("**failed ต้องทำให้ ok เป็น False** (บล็อกจริง ไม่ใช่แค่เตือน)", res["ok"] is False)
    check("บอกวิธีผ่านด่าน ไม่ใช่แค่บอกว่าผิด", "amend" in cc["output"])
    check("บอกชัดว่าไม่ได้ห้ามลบ ห้ามข้อความที่ไม่ตรง", "ไม่ได้ห้ามลบ" in cc["output"])
    check("รายงานแสดงคำเตือนออกมาให้เห็น", "commit-claim" in format_gate_report(res))
    check("...พร้อมเหตุผล ไม่ใช่แค่ชื่อด่าน", "ติดลบ" in format_gate_report(res))

    _mk("Feat: add three lines", ["a", "x", "y", "z"])  # อ้างว่าเพิ่ม และเพิ่มจริง
    res2 = run_repo_gates(_r)
    cc2 = [x for x in res2["results"] if x["name"] == "commit-claim"][0]
    check("commit ที่ข้อความตรงกับ diff -> passed", cc2["status"] == "passed")
finally:
    _sh.rmtree(_r, ignore_errors=True)


print("\n✅ all checks passed" if not failures else f"\n❌ {len(failures)} failed")
sys.exit(1 if failures else 0)
