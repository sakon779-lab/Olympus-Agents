# -*- coding: utf-8 -*-
"""One deployment per KIND of test, so they cannot disturb each other.

The functional suite is many small atomic tests running in parallel; it needs a stack nobody else
is breaking. The red team breaks things on purpose (opens breakers, floods, sends garbage). A load
test measures time, and anything else running on the machine is noise in its numbers. Before this
module all three shot at the same QA stack (ONODE: :8006, one Postgres, one MockServer).

`.olympus/project.json` declares the extra stacks; the functional one is `deploy` as always:

    "environments": {
      "security": {"project": "onode_sec", "url": "http://localhost:8016",
                   "mock_url": "http://localhost:1097",
                   "db_url": "postgresql://onode:onode@127.0.0.1:5452/onode",
                   "env": {"APP_PORT": "8016", "DB_PORT": "5452", "MOCK_PORT": "1097",
                           "BREAKER_THRESHOLD": "5"}},
      "perf":     {..., "exclusive": true}
    }

Hermes deploys the same merged code to every declared environment (same compose file, its own
compose project and ports — `env` is handed to `docker compose` as variables), applies the card's
schema_changes to each environment's database, and health-checks it. Ares attacks `security`, k6
measures `perf`. An `exclusive` environment holds a machine-wide lock while its run is in progress;
the functional gates and the red team wait for it, and it waits for every gate and probe already
running to finish (`machine_use`) — its numbers are only worth something alone.

`"fresh": true` = the environment starts from an EMPTY database on every deploy (`docker compose
down -v` first; the schema history is replayed onto it). The functional suite cleans up after
itself test by test; the red team cannot — it attacks through the API, has no delete endpoint and
reads the database read-only by design, and its attacks on the code BEFORE a fix leave exactly the
rows the hole produces. ONODE's security stack (8 Nov 2026) held 129 passes, 55 of them in 9
duplicate-txn_id groups (RACE1 ×28, BURST1 ×11, a replay's constant id ×9), so ONODE-23's UNIQUE
index could never be created there and every deploy reported the same failure. A fresh stack per
deploy is the atomic rule applied to an environment whose tests cannot clean up row by row.
"""
import os
import subprocess
import time
from contextlib import contextmanager
from typing import Dict, List, Optional

KINDS = ("security", "perf")
_KEYS = ("project", "url", "mock_url", "db_url", "env", "exclusive", "health_path", "fresh")
EXCLUSIVE_LOCK = "env_exclusive"


def environments(issue_key: str) -> Dict[str, Dict]:
    """The card's project's extra environments, validated ({} when none are declared)."""
    from core.roles import declared_project
    envs = (declared_project(issue_key) or {}).get("environments")
    if envs is None:
        return {}
    if not isinstance(envs, dict):
        raise ValueError("environments must be an object of {kind: environment}")
    out = {}
    for kind, e in envs.items():
        if kind not in KINDS:
            raise ValueError(f"environments.{kind}: unknown kind — known: {list(KINDS)}")
        if not isinstance(e, dict) or not e.get("project") or not e.get("url"):
            raise ValueError(f"environments.{kind} needs at least project and url")
        unknown = sorted(set(e) - set(_KEYS))
        if unknown:
            raise ValueError(f"environments.{kind}: unknown key(s) {unknown} — known: {list(_KEYS)}")
        if not isinstance(e.get("env", {}), dict):
            raise ValueError(f"environments.{kind}.env must be an object of variables")
        out[kind] = dict(e, url=str(e["url"]).rstrip("/"))
    return out


def env_for(issue_key: str, kind: str) -> Optional[Dict]:
    try:
        return environments(issue_key).get(kind)
    except ValueError:
        raise


def _up(workspace: str, compose: str, e: Dict) -> tuple:
    env = dict(os.environ, **{k: str(v) for k, v in (e.get("env") or {}).items()})
    cmd = ["docker", "compose", "-p", e["project"], "-f", compose, "up", "-d", "--build"]
    try:
        r = subprocess.run(cmd, cwd=workspace, env=env, capture_output=True, text=True,
                           timeout=600, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return False, "docker compose up timed out after 600s"
    return r.returncode == 0, ((r.stdout or "") + (r.stderr or ""))[-600:]


def _down_volumes(workspace: str, compose: str, e: Dict) -> tuple:
    """`docker compose down -v` for ONE environment's compose project — its containers and its
    volumes (the database), nothing of any other project."""
    env = dict(os.environ, **{k: str(v) for k, v in (e.get("env") or {}).items()})
    cmd = ["docker", "compose", "-p", e["project"], "-f", compose, "down", "-v"]
    try:
        r = subprocess.run(cmd, cwd=workspace, env=env, capture_output=True, text=True,
                           timeout=300, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return False, "docker compose down -v timed out after 300s"
    return r.returncode == 0, ((r.stdout or "") + (r.stderr or ""))[-600:]


def _healthy(url: str, timeout_s: int = 150) -> bool:
    import requests
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            if requests.get(url, timeout=5).status_code == 200:
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(3)
    return False


def deploy_all(issue_key: str, workspace: str, compose: str, health_path: str,
               schema_stmts=None, breaking=None) -> List[str]:
    """Deploy the merged code to every declared extra environment. One report line each; a
    failure is reported, never hidden — and never blocks the functional deploy that already passed."""
    from core.schema_gate import apply_schema_changes
    # a NEW environment has an empty database: it needs every table the delivered cards created,
    # not only this card's — every statement is idempotent by gate rule, so the whole history is
    # replayed oldest first on every deploy
    history = _schema_history(issue_key)
    schema_stmts = history + [s for s in (schema_stmts or []) if s not in history]
    # …and each replayed statement keeps the justification ITS card gave. ONODE-23 (9 Nov 2026):
    # ONODE-31's DROP CONSTRAINT (the widened CHECK) carries its breaking_changes in ONODE-31's
    # contract; the batch was judged against ONODE-23's alone, refused whole, and the fresh security
    # stack came up with no UNIQUE index — Ares then "found" the backstop missing.
    if history:
        breaking = list(breaking or []) + [b for b in _breaking_history(issue_key) if b not in (breaking or [])]
    from core import migrations as _mg
    try:
        versioned = _mg.declared(issue_key)
    except ValueError:
        versioned = None                # the functional deploy already halted on it
    lines = []
    for kind, e in environments(issue_key).items():
        fresh = ""
        if e.get("fresh") is True:
            if e["project"] in _protected_projects(issue_key):
                lines.append(f"❌ {kind} ({e['project']}): fresh refused — it is the functional QA project")
                continue
            d_ok, d_log = _down_volumes(workspace, compose, e)
            if not d_ok:
                lines.append(f"❌ {kind} ({e['project']}): fresh reset failed — {d_log[-300:]}")
                continue
            fresh = " · fresh (empty database)"
        ok, log = _up(workspace, compose, e)
        if not ok:
            lines.append(f"❌ {kind} ({e['project']}): docker compose up failed — {log[-300:]}")
            continue
        if not _healthy(e["url"] + (e.get("health_path") or health_path)):
            lines.append(f"❌ {kind} ({e['project']}): up, but {e['url']} never became healthy")
            continue
        schema = ""
        if versioned and e.get("db_url"):
            # the project versions its database: this environment is brought up to the same
            # changelog, by the same tool — a fresh (empty) one is built from the first card on
            s_ok, s_rep = _mg.update(issue_key, workspace, uri=e["db_url"], cfg=versioned)
            schema = f" · schema: {s_rep[:140]}" if s_ok else f" · ❌ schema: {s_rep[:220]}"
        elif schema_stmts and e.get("db_url"):
            s_ok, s_rep = apply_schema_changes(issue_key, schema_stmts, breaking, uri=e["db_url"])
            schema = f" · schema: {s_rep[:120]}" if s_ok else f" · ❌ schema: {s_rep[:200]}"
        lines.append(f"✅ {kind} ({e['project']}) @ {e['url']}{fresh}{schema}")
    return lines


def _protected_projects(issue_key: str) -> set:
    """The functional QA stack's compose project: `fresh` never wipes it, whatever a file says."""
    try:
        from core.roles import declared_project
        d = (declared_project(issue_key) or {}).get("deploy") or {}
        return {str(d.get("project"))} if isinstance(d, dict) and d.get("project") else set()
    except Exception:  # noqa: BLE001
        return set()


def _schema_history(issue_key: str) -> List[str]:
    """Every delivered contract's schema_changes, oldest card first (what main's schema IS)."""
    try:
        from core.contract_store import delivered_contracts
        rows = delivered_contracts(issue_key.split("-")[0])
    except Exception:  # noqa: BLE001
        return []
    out = []
    for _key, contract, _when in reversed(rows):           # delivered_contracts is newest-first
        for s in (contract or {}).get("schema_changes") or []:
            if isinstance(s, str) and s.strip() and s not in out:
                out.append(s)
    return out


def _breaking_history(issue_key: str) -> list:
    """Every delivered contract's breaking_changes — the reasons that go with the history replayed."""
    try:
        from core.contract_store import delivered_contracts
        rows = delivered_contracts(issue_key.split("-")[0])
    except Exception:  # noqa: BLE001
        return []
    out = []
    for _key, contract, _when in reversed(rows):
        for b in (contract or {}).get("breaking_changes") or []:
            if b and b not in out:
                out.append(b)
    return out


USERS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs", "env_users")
USE_MAX_AGE_S = int(os.getenv("MACHINE_USE_MAX_AGE_S", "10800"))   # a registration older than this is a leak


class Hold:
    """What `exclusive()` yields: truthy when the machine is this run's alone. `why` says what it
    waited for, or why it could not have it."""

    def __init__(self, held: bool, why: str = "", waited_s: int = 0):
        self.held, self.why, self.waited_s = held, why, waited_s

    def __bool__(self):
        return self.held


def _alive(pid: int) -> bool:
    try:
        import psutil
        return psutil.pid_exists(pid)
    except Exception:  # noqa: BLE001 — cannot tell = assume alive (never measure beside a guess)
        return True


def machine_users(exclude_pid: Optional[int] = None) -> List[Dict]:
    """Every shared use of the machine in progress right now (a functional gate, a red-team probe),
    from any process. A registration whose process is gone, or older than USE_MAX_AGE_S, is a leak
    and is swept."""
    import json
    out = []
    try:
        names = os.listdir(USERS_DIR)
    except OSError:
        return out
    for n in names:
        path = os.path.join(USERS_DIR, n)
        try:
            with open(path, encoding="utf-8") as f:
                row = json.load(f)
            pid = int(row["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if not _alive(pid) or time.time() - float(row.get("since") or 0) > USE_MAX_AGE_S:
            try:
                os.remove(path)
            except OSError:
                pass
            continue
        if pid != exclude_pid:
            out.append(row)
    return out


def _register(who: str) -> str:
    import json
    import uuid
    os.makedirs(USERS_DIR, exist_ok=True)
    path = os.path.join(USERS_DIR, f"{os.getpid()}-{uuid.uuid4().hex[:8]}.use")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "who": who, "since": time.time()}, f)
    return path


def _unregister(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


@contextmanager
def machine_use(who: str, wait_s: int = 1800, poll_s: float = 5.0):
    """A SHARED use of the machine — a functional gate's run, one red-team probe. Many may run at
    once; none runs beside an exclusive (performance) run.

    It registers FIRST and only then looks for an exclusive holder; seeing one, it steps back
    (unregisters) and waits. `exclusive()` takes its lock first and then waits for every
    registration to leave. Whichever order the two meet in, one of them sees the other — so a
    measurement never starts while a gate is still running (Jenkins perf #1, 23 Nov 2026, began
    while Artemis's ONODE-78 gates were finishing: the old lock only kept NEW gates from starting).
    Yields '' or a note saying what it waited for."""
    from core.daemon_lock import holder
    t0, note = time.time(), ""
    while True:
        path = _register(who)
        h = holder(EXCLUSIVE_LOCK)
        if h is None or h == os.getpid():
            break
        _unregister(path)
        if time.time() - t0 >= wait_s:
            note = f"⚠️ an exclusive run still holds the machine after {wait_s}s — running anyway"
            path = _register(who)
            break
        time.sleep(poll_s)
    if not note and time.time() - t0 >= poll_s:
        note = f"⏳ waited {int(time.time() - t0)}s for an exclusive (performance) run to finish"
    try:
        yield note
    finally:
        _unregister(path)


@contextmanager
def exclusive(kind: str, wait_s: int = 1800, poll_s: float = 10.0):
    """Hold the machine for an exclusive environment's run (a load test): first the lock (no new
    shared use starts), then every shared use already running is waited out. Yields a `Hold` —
    truthy when the machine is this run's alone; falsy, with `why`, when it could not be had in
    `wait_s` (a measurement beside a running suite measures the suite)."""
    from core.daemon_lock import acquire, release
    t0 = time.time()
    deadline = t0 + wait_s
    held = acquire(EXCLUSIVE_LOCK)
    while not held and time.time() < deadline:
        time.sleep(poll_s)
        held = acquire(EXCLUSIVE_LOCK)
    if not held:
        hold = Hold(False, f"another exclusive run held the machine for {wait_s}s")
    else:
        users = machine_users(exclude_pid=os.getpid())
        while users and time.time() < deadline:
            time.sleep(poll_s)
            users = machine_users(exclude_pid=os.getpid())
        waited = int(time.time() - t0)
        if users:
            release(EXCLUSIVE_LOCK)
            held = False
            hold = Hold(False, f"still in use after {wait_s}s by " + ", ".join(
                sorted({str(u.get('who')) for u in users})), waited)
        else:
            hold = Hold(True, f"waited {waited}s for the machine" if waited else "", waited)
    try:
        yield hold
    finally:
        if held:
            release(EXCLUSIVE_LOCK)


def wait_for_exclusive(wait_s: int = 1800) -> str:
    """For everything that is NOT exclusive (the functional gates, the red team): wait while an
    exclusive run holds the machine. '' when free; a note when it waited or gave up."""
    from core.daemon_lock import holder
    if holder(EXCLUSIVE_LOCK) is None:
        return ""
    t0, deadline = time.time(), time.time() + wait_s
    while holder(EXCLUSIVE_LOCK) is not None and time.time() < deadline:
        time.sleep(10)
    if holder(EXCLUSIVE_LOCK) is not None:
        return f"⚠️ an exclusive run still holds the machine after {wait_s}s — running anyway"
    return f"⏳ waited {int(time.time() - t0)}s for an exclusive (performance) run to finish"
