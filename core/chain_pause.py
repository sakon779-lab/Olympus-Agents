"""A chain the provider's money stopped is paused, remembered and resumed (OLY-59, 30 Dec 2026).

ONODE-107 — a vulnerability fix card the daemon started on its own — met DeepSeek's 402
"Insufficient Balance" at Prometheus's first call on 29 Dec 05:29. The retry wrapper asked three
times, the chain resumed once 90 s later into the same 402, and the process was gone a minute after.
The balance was topped up that day; the card sat in To Do until a person asked what was left. No
resume inside a chain can cure a spent balance, and nothing outside one knew it had stopped.

Now:
  * `a2a.choreography._run_resuming` asks `llm_client.spent_since` after a halt. A spent quota is
    not resumed in the chain: the round is RECORDED here — card, agent, job id, the event being
    handled with its payload — and the card gets one comment.
  * `resume_pass()` (run_kb_sync's `paused` step, every round) starts `run_fullchain.py <KEY>
    --resume-paused` for each record once the provider answers again: DeepSeek's own
    `/user/balance` says `is_available` (free, no tokens); any other provider = the wait it named
    has passed. Never while another chain runs; never for a card already Done.
  * the resumed chain re-emits the recorded event with its payload, and the agent that halted
    continues its own job from its checkpoint (`take`), not a fresh round.

State: `logs/chain/paused.json` (`CHAIN_STATE_DIR`), one record per card, removed when consumed.
`python -m core.chain_pause` lists the records; `--resume` runs the pass by hand.
"""
import json
import os
import subprocess
import sys
import time
from typing import Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _file() -> str:
    base = os.getenv("CHAIN_STATE_DIR") or os.path.join(ROOT, "logs", "chain")
    return os.path.join(base, "paused.json")


def _load() -> Dict[str, dict]:
    try:
        with open(_file(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: Dict[str, dict]) -> None:
    path = _file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def record(key: str, agent: str, job_id: str, event: Optional[dict], spent: dict) -> dict:
    """Remember a round a spent quota halted. One record per card: the newest wins."""
    ev = event or {}
    payload = {k: v for k, v in (ev.get("payload") or {}).items() if k != "run_id"}
    payload.setdefault("issue_key", key)
    rec = {"key": key, "agent": agent, "job_id": job_id,
           "event": ev.get("type") or "design.requested", "payload": payload,
           "model": spent.get("model"), "base_url": spent.get("base_url"),
           "error": spent.get("error"), "until": spent.get("until"),
           "paused_at": time.time(), "attempts": 0}
    data = _load()
    if key in data:
        rec["attempts"] = data[key].get("attempts", 0)
    data[key] = rec
    _save(data)
    return rec


def pending() -> List[dict]:
    return list(_load().values())


def get(key: str) -> Optional[dict]:
    return _load().get(key)


def take(key: str, agent: str) -> Optional[str]:
    """The job id `agent` halted on for `key`, consumed — the resumed chain continues it."""
    data = _load()
    rec = data.get(key)
    if not rec or (rec.get("agent") or "").lower() != (agent or "").lower():
        return None
    del data[key]
    _save(data)
    return rec.get("job_id")


def clear(key: str) -> None:
    data = _load()
    if data.pop(key, None) is not None:
        _save(data)


def _mark_attempt(key: str) -> None:
    data = _load()
    if key in data:
        data[key]["attempts"] = data[key].get("attempts", 0) + 1
        data[key]["last_attempt"] = time.time()
        _save(data)


def _deepseek_available(base_url: str, api_key: str) -> Optional[bool]:
    """DeepSeek's balance endpoint (free): True / False, None when it cannot be asked."""
    if not base_url or "deepseek.com" not in base_url or not api_key:
        return None
    import core.network_fix  # noqa: F401
    import requests
    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]
    try:
        r = requests.get(f"{root}/user/balance", headers={"Authorization": f"Bearer {api_key}"},
                         timeout=15)
        if r.status_code != 200:
            return None
        return bool(r.json().get("is_available"))
    except Exception:  # noqa: BLE001
        return None


def provider_back(rec: dict, now: float = None, ask=None) -> bool:
    """Has the provider that stopped this round come back? DeepSeek: ask its balance. Any other
    provider (or DeepSeek not answering): the wait it named has passed."""
    now = now or time.time()
    ask = ask or _deepseek_available
    key = None
    try:
        from core.config import settings
        cfg = settings.get_llm_config(rec.get("agent"))
        key = cfg.get("api_key")
        base = rec.get("base_url") or cfg.get("base_url")
    except Exception:  # noqa: BLE001
        base = rec.get("base_url")
    answer = ask(base, key)
    if answer is not None:
        return answer
    return now >= float(rec.get("until") or 0)


def _card_done(key: str) -> bool:
    try:
        from core.tools.jira_ops import get_jira_issue
        status = (get_jira_issue(key) or {}).get("status") or ""
        return status.strip().lower() in ("done", "closed", "won't do", "cancelled")
    except Exception:  # noqa: BLE001
        return False


def _spawn(key: str) -> None:
    log_dir = os.path.join(ROOT, "logs", "chain")
    os.makedirs(log_dir, exist_ok=True)
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP \
            | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
    with open(os.path.join(log_dir, f"resumed_{key}.log"), "ab") as out:
        subprocess.Popen([sys.executable, os.path.join(ROOT, "run_fullchain.py"), key, "--resume-paused"],
                         cwd=ROOT, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         creationflags=flags, env={**os.environ, "PYTHONIOENCODING": "utf-8"})


def resume_pass(now: float = None, ask=None, spawn=None, done=None, lock_held=None) -> List[str]:
    """Start the paused chains whose provider answers again. Returns a line per record."""
    spawn = spawn or _spawn
    done = done or _card_done
    if lock_held is None:
        from core import chain_lock
        lock_held = chain_lock.held
    lines = []
    for rec in pending():
        key = rec["key"]
        if done(key):
            clear(key)
            lines.append(f"{key}: Done on the board — record dropped")
            continue
        if not provider_back(rec, now=now, ask=ask):
            lines.append(f"{key}: still paused ({rec.get('agent')} on {rec.get('model')} — provider not back)")
            continue
        if lock_held():
            lines.append(f"{key}: provider back, another chain runs — next round")
            continue
        _mark_attempt(key)
        spawn(key)
        lines.append(f"{key}: resumed ({rec.get('event')}, {rec.get('agent')} job {rec.get('job_id')})")
        break   # one chain at a time: the next record waits for the next round
    return lines


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--resume" in argv:
        for line in resume_pass():
            print(line)
        return 0
    recs = pending()
    if not recs:
        print("no paused chain")
    for r in recs:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(r.get("paused_at") or 0))
        print(f"{r['key']}: {r.get('agent')} job {r.get('job_id')} on {r.get('event')} — paused {when}, "
              f"attempts {r.get('attempts', 0)} — {str(r.get('error') or '')[:120]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
