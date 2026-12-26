"""Gates a target repo declares for itself, run by Olympus before an agent's work can count as done.

Why this exists (SOB2, 16 Oct 2026): GitHub branch protection is unavailable on a private repo on
the free plan, so a repo's own checks (protected spec files, an executable spec) only REPORTED on a
PR — nothing enforced them. Gate 3 could not carry them either: it only runs inside the chain, and
a card fired through MCP or the runner never passes through it. And a human review is not a gate:
PR #1 went green 35/35 and was merged by Claude with a bug the spec did not cover.

The repo, not Olympus, knows which files are its spec — so it declares them in `.olympus/gates.json`:

    {"gates": [
      {"name": "protected-paths", "run": "node scripts/check-protected-paths.mjs origin/main"},
      {"name": "answer-spec", "run": "node server/answer/spec/run-spec.mjs",
       "if_exists": "server/answer/index.mjs"}
    ]}

Every gate must exit 0. `if_exists` skips a gate until the file it checks exists. PR_TITLE is forced
empty, so a human-only override such as `[allow-protected]` can never be used by an agent.
No file → no gates (and the result says so, rather than pretending something passed).

CLI (what Claude runs before merging):  python -m core.tools.repo_gates <repo path>
"""
import json
import os
import time
import subprocess
import sys

GATES_FILE = os.path.join(".olympus", "gates.json")
_TAIL = 1500


def load_gates(workspace: str):
    """The repo's declared gates, [] when it declares none, or raises ValueError on a broken file
    (a gates file nobody can read must fail loudly — silently skipping it is the bug we are fixing)."""
    path = os.path.join(workspace, GATES_FILE)
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            gates = json.load(f).get("gates", [])
    except (OSError, ValueError, AttributeError) as e:
        raise ValueError(f"{GATES_FILE} is unreadable: {e}")
    if not isinstance(gates, list) or not all(isinstance(g, dict) and g.get("run") for g in gates):
        raise ValueError(f"{GATES_FILE}: every gate needs a 'run' command")
    return gates


def _changed_under(workspace: str, prefix: str):
    """True/False: does this branch change anything under `prefix` vs origin/main (committed or
    not)? None when git cannot answer — the caller then runs the gate (fail safe, never skip)."""
    try:
        def git(*a):
            r = subprocess.run(["git", *a], cwd=workspace, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=60)
            if r.returncode != 0:
                raise RuntimeError(r.stderr)
            return r.stdout
        out = git("diff", "--name-only", "origin/main...HEAD") + git("status", "--porcelain",
                                                                      "--untracked-files=all")
    except Exception:  # noqa: BLE001
        return None
    want = prefix.replace("\\", "/").lstrip("./")
    for line in out.splitlines():
        path = line.strip().split()[-1].replace("\\", "/") if line.strip() else ""
        if path.startswith(want):
            return True
    return False


def _covers(scope: str, always_under) -> bool:
    """True when a when_changed scope and one of `always_under` share a prefix either way
    (tests/node_demo_mobile/ vs tests/node_demo_mobile/ONODE-14/)."""
    s = str(scope or "").replace("\\", "/").strip("/") + "/"
    for p in always_under or ():
        q = str(p or "").replace("\\", "/").strip("/") + "/"
        if q != "/" and (s.startswith(q) or q.startswith(s)):
            return True
    return False


def _machine_use(who: str):
    """core.environments.machine_use, or nothing when the lock cannot be read — a lock that cannot
    be read never blocks a gate."""
    try:
        from core.environments import machine_use
        return machine_use(who)
    except Exception:  # noqa: BLE001
        import contextlib
        return contextlib.nullcontext("")


def run_repo_gates(workspace: str, timeout: int = 300, all_gates: bool = False,
                   always_under=()) -> dict:
    """Run every declared gate in `workspace`. Returns
    {"ok": bool, "declared": bool, "results": [{"name", "status": passed|failed|skipped, "output"}]}

    A gate may carry `"when_changed": "<path>"`: it then runs only when the branch changes
    something under that path — the QA repo's Maestro suite needs an emulator with the app on it,
    which an API card's round never has. `all_gates=True` (the regression of record, on main where
    nothing is "changed") runs them all. `always_under` = paths whose gates run whatever the diff
    says: the card's OWN suite folder in Artemis's round (ONODE-14 revision, 5 Nov 2026 — the
    flows were already on the branch, the gate skipped, and Artemis edited a flow just to make the
    folder "changed" so the suite would run; the round's suite is never a bystander)."""
    try:
        gates = load_gates(workspace)
    except ValueError as e:
        return {"ok": False, "declared": True,
                "results": [{"name": GATES_FILE, "status": "failed", "output": str(e)}]}
    env = dict(os.environ, PR_TITLE="")   # agents never get the human override
    # `python` ใน shell subprocess = **system python** ไม่ใช่ interpreter ที่ Olympus รันอยู่
    # (เรียก .venv/Scripts/python.exe ตรงๆ ไม่ได้ใส่ venv ลง PATH เหมือน activate) ผลคือด่านที่
    # ต้องใช้ dependency ของโปรเจกต์ตอบ ModuleNotFoundError แล้ว ok=False ซึ่ง**อ่านเหมือนเทสแดง**
    # วัดแล้ว 31 ต.ค. 2026: ด่าน pytest ของ PLRS-scaffold แดงด้วยสาเหตุนี้ ไม่ใช่เพราะเทสผิด
    # แดงที่มาจากสภาพแวดล้อมไม่ใช่หลักฐานว่าเจอของผิด — repo บอกว่า "รันอะไร" Olympus ต้องให้
    # สภาพแวดล้อมที่รันได้
    env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + env.get("PATH", "")
    results = []
    started = time.time()          # the visual gates compare only screenshots THIS run wrote
    # the functional gates never run beside an exclusive (performance) run on this machine
    try:
        from core.environments import wait_for_exclusive
        note = wait_for_exclusive()
        if note:
            print(note)
    except Exception:  # noqa: BLE001 — a lock that cannot be read never blocks a gate
        pass
    for i, g in enumerate(gates):
        name = g.get("name") or f"gate-{i + 1}"
        cond = g.get("if_exists")
        if cond and not os.path.exists(os.path.join(workspace, cond)):
            results.append({"name": name, "status": "skipped", "output": f"{cond} does not exist yet"})
            continue
        scope = g.get("when_changed")
        if scope and not all_gates and not _covers(scope, always_under) \
                and _changed_under(workspace, scope) is False:
            results.append({"name": name, "status": "skipped",
                             "output": f"this branch changes nothing under {scope}"})
            continue
        # a gate may declare its own budget ("timeout_s"): a device suite (Maestro relaunches the
        # app per flow) needs minutes where a unit run needs seconds — ONODE-14's 12 flows hit the
        # flat 300 s on every attempt, and a timeout reads as a red suite
        g_timeout = max(int(g.get("timeout_s") or 0), timeout)
        try:
            # registered as a SHARED use while it runs: a load test that wants the machine waits
            # for it to finish, and it waits for a load test already measuring (core/environments)
            with _machine_use(f"gate {name} ({os.path.basename(workspace.rstrip(os.sep))})"):
                r = subprocess.run(g["run"], shell=True, cwd=workspace, env=env, capture_output=True,
                                   text=True, encoding="utf-8", errors="replace", timeout=g_timeout)
            out = ((r.stdout or "") + (r.stderr or "")).strip()
            status = "passed" if r.returncode == 0 else "failed"
        except subprocess.TimeoutExpired:
            out, status = f"timed out after {g_timeout}s", "failed"
        except OSError as e:
            out, status = str(e), "failed"
        # `output` is the tail a report shows; `ran` keeps enough of it to say WHICH test files a
        # passing run collected (a 1500-char tail of a long suite drops the first files)
        results.append({"name": name, "status": status, "output": out[-_TAIL:], "ran": out[-60000:]})
    # visual regression (core/visual.py, 5 Nov 2026): the screenshots the suites just wrote against
    # the baselines a person approved — declared by the repo in the same file ("visual": [...]).
    # needs-approval (a picture with no baseline yet) is not ok: the gate waits for a person.
    try:
        from core.visual import run_visual_gates
        results.extend(run_visual_gates(workspace, since=started))
    except ValueError as e:
        results.append({"name": "visual", "status": "failed", "output": str(e)})
    except Exception as e:  # noqa: BLE001 — a comparer that cannot run says so, loudly, as not-ok
        results.append({"name": "visual", "status": "failed", "output": f"visual check could not run: {str(e)[:200]}"})
    results.extend(_commit_claim_results(workspace))
    declared = bool(gates) or any(r["name"] != "commit-claim" and r["status"] != "skipped" for r in results)
    return {"ok": all(r["status"] not in ("failed", "needs-approval") for r in results), "declared": declared,
            "results": results}


def _commit_claim_results(workspace: str) -> list:
    """ด่านฝั่ง Olympus: ข้อความ commit ของ branch นี้ตรงกับ diff มั้ย (core.tools.commit_claim)

    ต่อไว้ตรงนี้เพราะ run_repo_gates เป็นจุดเดียวที่ทั้งสามเส้นทางผ่าน — ก่อน create_pr และ
    task_complete ของ Hephaestus, gate 3 ใน choreography, และ run_project_checks() ของ Artemis
    ต่อที่เดียวจึงครอบทุกทางที่การ์ดเดินได้ ไม่ต้องไล่แก้สามที่แล้วลืมที่สี่

    **สถานะ "failed" — บล็อกจริงตั้งแต่ 23 ต.ค. 2026** (เดิมเป็น "warned" ที่ไม่บล็อก)

    ที่ยอมให้บล็อกได้เพราะ **สิ่งที่มันบล็อกคือข้อความ ไม่ใช่โค้ด** — ทางออกคือเขียนข้อความใหม่
    ให้ตรงกับสิ่งที่ diff ทำจริง ซึ่งเป็นงานไม่กี่วินาทีและเป็นสิ่งที่ควรทำอยู่แล้ว ต่างจากด่านที่
    บล็อกเพราะเทสต์แดง ซึ่งอาจต้องรื้องานทั้งรอบ · และ commit ที่ "เปิดทางให้ X ด้วยการลบตัวขวาง"
    ก็ผ่านได้ด้วยการพูดถึงการลบนั้นในข้อความ ไม่ต้องมีช่องยกเว้นให้ agent กดข้าม

    วัดก่อนเปิด: 60 commit จริงของรีโปนี้ จับ 1 ตัว (eb84ff3 ซึ่งเป็นของจริง) false positive 0

    ไม่ใช่ gate ที่ประกาศใน gates.json เพราะรีโปปลายทางไม่มี python ของ Olympus ให้เรียก
    """
    try:
        from core.tools.commit_claim import check_range
        # เฉพาะ commit ที่ branch นี้เพิ่มเข้ามา ไม่ใช่ทั้งประวัติ
        rev = "origin/main..HEAD"
        try:
            subprocess.run(["git", "-C", workspace, "rev-parse", "--verify", "origin/main"],
                           capture_output=True, check=True)
        except (subprocess.CalledProcessError, OSError):
            rev = "HEAD"
        flagged = [r for r in check_range(workspace, rev) if r["findings"]]
    except Exception as e:
        # ด่านเสริมพังต้องไม่ทำให้ด่านของรีโปพังตาม — แต่ต้องเห็นว่ามันไม่ได้ทำงาน
        return [{"name": "commit-claim", "status": "skipped", "output": f"ตรวจไม่ได้: {str(e)[:200]}"}]
    if not flagged:
        return [{"name": "commit-claim", "status": "passed", "output": ""}]
    lines = []
    for r in flagged:
        lines.append(f"{r['sha']} +{r['insertions']}/-{r['deletions']}  {r['subject']}")
        lines += [f"    → {f}" for f in r["findings"]]
    lines.append("")
    lines.append("วิธีผ่านด่านนี้: ข้อความต้องพูดถึงการลบที่ diff ทำ (remove/delete/drop/ลบ …) · "
                 "ยังไม่ push = `git commit --amend` · push แล้ว (amend ไม่ช่วย: force push ถูกห้าม และ commit "
                 "เก่ากลับมาจาก origin) = commit ใหม่ที่เอ่ย sha ของตัวที่ผิด commit ว่างก็ได้ เช่น "
                 "`git commit --allow-empty -m \"<KEY>: correct <sha> — it removes …\"` แล้ว push · "
                 "ด่านนี้ไม่ได้ห้ามลบ มันห้ามข้อความที่ไม่ตรงกับการลบ")
    return [{"name": "commit-claim", "status": "failed", "output": "\n".join(lines)[-_TAIL:]}]


def format_gate_report(res: dict) -> str:
    # ⚠️ เช็คทุกสถานะที่ "มีอะไรจะบอก" ไม่ใช่ไล่ชื่อสถานะทีละตัว — เคยพลาดมาแล้วสองรอบ:
    # รอบแรกรายงานกลืนคำเตือนของ Olympus เมื่อรีโปไม่ประกาศ gate (เห็นแค่ประโยคเดียว)
    # รอบสองพอเปลี่ยน commit-claim จาก warned เป็น failed มันก็กลืนอีก เพราะเงื่อนไขเช็คแต่ warned
    notable = [r for r in res["results"] if r["status"] in ("failed", "warned")]
    if not res["declared"]:
        head = f"(no {GATES_FILE} in this repo — no repo gates declared)"
        if not notable:
            return head
        lines = [head]
    else:
        warned = [r for r in notable if r["status"] == "warned"]
        lines = [f"Repo gates: {'PASSED' if res['ok'] else 'FAILED'}"
                 + (f" (มีคำเตือน {len(warned)} ข้อ ไม่บล็อก)" if warned else "")]
    for r in res["results"]:
        if not res["declared"] and r["status"] not in ("warned", "failed"):
            continue
        lines.append(f"- {r['name']}: {r['status']}")
        if r["status"] in ("failed", "warned"):
            lines.append("  " + r["output"].replace("\n", "\n  "))
    return "\n".join(lines)


if __name__ == "__main__":
    ws = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
    res = run_repo_gates(ws)
    sys.stdout.reconfigure(encoding="utf-8")
    print(format_gate_report(res))
    sys.exit(0 if res["ok"] else 1)
