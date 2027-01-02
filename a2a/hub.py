"""The home page's data (OLY-66): what waits for a person, what is in flight, the headline numbers.

Read by the gateway's /home/data inside the slim container (only psycopg2 and neo4j, no core/), so
everything here works from files under logs/ and rows handed in. The one part that needs a token,
GitHub, is a snapshot the HOST writes each KB sync round (`python -m a2a.hub --github`, step `hub`)
into logs/hub/github.json; the gateway only reads it. The gateway holds no GitHub or Jira token on
purpose (docker-compose.a2a.yml).

Every item in "waiting for you" comes from a record Olympus already keeps; nothing is inferred:
  paused    logs/chain/paused.json — a chain the provider's money stopped (core.chain_pause)
  incident  logs/daemon_incidents.jsonl — not yet acknowledged (tools.daemon_watchdog --ack)
  finding   logs/security/findings.jsonl — held for a person (refuted, or triage primitive/unclear)
  gate0     logs/gates/verdicts.jsonl — the card's newest verdict is gate 0 refusing it
  pr        logs/hub/github.json — PRs labelled needs-human-review / ai-merged / review-problem
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import subprocess
import sys
from typing import Dict, Iterable, List, Optional

_KEY_IN = re.compile(r"\b([A-Z][A-Z0-9]*-\d+)\b")

# The theme names (Greek) stay; the bracket says the job, for everyone outside the dev team.
ROLE_NAMES = {
    "Prometheus": "ออกแบบระบบ", "Themis": "ผู้ตรวจด่าน", "Athena": "ออกแบบเทส",
    "Hephaestus": "นักพัฒนา", "Hermes": "deploy", "Artemis": "รันเทส", "Ares": "red team",
    "Aegis": "blue team", "Apollo": "คลังความรู้", "Iris": "UX/UI",
}


def named(agent: str) -> str:
    return f"{agent} ({ROLE_NAMES[agent]})" if agent in ROLE_NAMES else agent


STAGES = ["ออกแบบ", "ตรวจ", "เทส + โค้ด", "deploy", "เทส QA", "โจมตี"]

# event type -> (stage index, what is happening now, in words a non-developer reads)
EVENT_STEP = {
    "design.requested": (0, f"{named('Prometheus')} เขียน contract"),
    "design.rejected": (0, f"ด่าน 1 ส่งกลับ — {named('Prometheus')} แก้ contract"),
    "ui.requested": (0, f"{named('Iris')} ออกแบบหน้าจอ"),
    "design.ready": (1, f"{named('Themis')} ตรวจ contract (ด่าน 1)"),
    "design.approved": (2, f"{named('Athena')} ออกแบบเทสเคส"),
    "testcsv.ready": (2, f"{named('Themis')} ตรวจเทสเคส (ด่าน 2)"),
    "testcsv.rejected": (2, f"ด่าน 2 ส่งกลับ — {named('Athena')} แก้เทสเคส"),
    "testcsv.approved": (2, f"{named('Hephaestus')} เขียนโค้ด"),
    "code.ready": (2, f"{named('Themis')} ตรวจโค้ด (ด่าน 3)"),
    "code.reviewed": (2, f"{named('Themis')} ตรวจโค้ดแล้ว"),
    "code.rejected": (2, f"ด่าน 3 ส่งกลับ — {named('Hephaestus')} แก้โค้ด"),
    "code.approved": (2, "ผ่านด่าน 3 — รอ merge"),
    "code.candidate": (3, f"{named('Hermes')} ขึ้น PR บนเครื่อง QA — ยังไม่ merge"),
    "code.merged": (3, f"{named('Hermes')} ขึ้นเครื่อง QA"),
    "deploy.done": (4, f"{named('Artemis')} รันเทสบน QA"),
    "tests.failed": (4, "เทส QA แดงหลัง merge"),
    "tests.passed": (5, f"{named('Ares')} โจมตีของที่ deploy"),
    "security.finding": (5, f"{named('Aegis')} triage finding"),
}
FINISHED = {"done", "won't do", "cancelled", "closed"}


def project_of(key: str) -> str:
    m = re.match(r"^([A-Z][A-Z0-9]*)-\d+$", key or "")
    return m.group(1) if m else ""


def parse_ts(ts) -> Optional[_dt.datetime]:
    """Bus events carry the emitting process's local time, 'YYYY-MM-DD HH:MM:SS' (a2a.bus)."""
    try:
        return _dt.datetime.strptime(str(ts)[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _read_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _read_jsonl(path: str, tail: int = 0) -> List[dict]:
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return []
    rows = []
    for ln in lines[-tail:] if tail else lines:
        try:
            rows.append(json.loads(ln))
        except ValueError:
            continue
    return rows


# Where a person acts on an item. The review queue is the claude.ai page where ai-merged PRs are read
# and marked (CLAUDE.md "The human side of the review"); Jira is where gate 0 and the chain comment.
REVIEW_QUEUE_URL = "https://claude.ai/artifact/4cWxCuWWADySwjLiy4Nde2"


def review_queue_url() -> str:
    return os.getenv("REVIEW_QUEUE_URL") or REVIEW_QUEUE_URL


def jira_link(card: str) -> str:
    base = (os.getenv("JIRA_URL") or "").rstrip("/")
    return f"{base}/browse/{card}" if base and card else ""


def _item(kind, roles, title, detail, card="", href="", cmd="", at="", label=""):
    """One thing a person must decide. `href` = where they act (button `label`), `jira` = the card on
    the board, `links` = the single records behind a grouped item. Every item has somewhere to go."""
    return {"kind": kind, "roles": roles, "title": title, "detail": detail, "card": card,
            "project": project_of(card), "href": href, "label": label or ("เปิด" if href else ""),
            "jira": jira_link(card), "links": [], "cmd": cmd, "at": at}


# ---------------------------------------------------------------- waiting for a person

def local_items(root: str, retired: Iterable[str] = ()) -> List[dict]:
    """Everything a person must decide that Olympus records in files the gateway can read."""
    retired = {p.strip().upper() for p in retired if p.strip()}
    logs = os.path.join(root, "logs")
    out: List[dict] = []

    paused = _read_json(os.path.join(os.getenv("CHAIN_STATE_DIR") or os.path.join(logs, "chain"), "paused.json"), {})
    for key, rec in (paused.items() if isinstance(paused, dict) else []):
        agent = rec.get("agent") or ""
        at = _dt.datetime.fromtimestamp(rec["paused_at"]).isoformat(timespec="seconds") if rec.get("paused_at") else ""
        out.append(_item("paused", ["ops", "po"], "Chain หยุดเพราะเงินของผู้ให้บริการ LLM หมด",
                         f"{key} · {named(agent.capitalize()) if agent else 'agent'} — จะรันต่อเองเมื่อเติมเงิน",
                         card=key, cmd="python -m core.chain_pause", at=at,
                         href=jira_link(key) or f"/trace/{key}", label="เปิดการ์ด"))

    for r in _read_jsonl(os.path.join(logs, "daemon_incidents.jsonl")):
        if r.get("acked"):
            continue
        what = f"{r.get('daemon', '?')}: {r.get('what', '?')}"
        detail = r.get("action") or r.get("cause") or ""
        if r.get("recovered"):
            detail = (detail + " · กลับมาแล้ว").strip(" ·")
        out.append(_item("incident", ["ops"], f"Incident ที่ยังไม่มีคนรับทราบ — {what}", detail,
                         cmd="python -m tools.daemon_watchdog --ack", at=str(r.get("at", "")),
                         href="/monitor", label="ดูสถานะระบบ"))

    for f in _read_jsonl(os.path.join(logs, "security", "findings.jsonl")):
        tri = f.get("triage") if isinstance(f.get("triage"), dict) else {}
        verdict = (tri or {}).get("verdict") or f.get("triage_verdict")
        held = f.get("status") == "refuted" or (f.get("status") == "open" and verdict in ("primitive", "unclear"))
        if not held or project_of(f.get("issue_key", "")) in retired:
            continue
        why = "Aegis ว่าไม่ใช่ช่องโหว่ แต่คนนอก replay ได้" if f.get("status") == "refuted" else f"triage = {verdict}"
        out.append(_item("finding", ["sec"], f"Finding รอคนตัดสิน — {f.get('id')}",
                         f"{f.get('title', '')[:110]} · {why}", card=f.get("issue_key", ""),
                         cmd=f"python -m tools.finding_decide {f.get('id')}", at=str(f.get("found_at", "")),
                         href=f"/trace/{f.get('issue_key')}" if f.get("issue_key") else "", label="ดูการ์ดที่ถูกโจมตี"))

    newest: Dict[str, dict] = {}
    for v in _read_jsonl(os.path.join(logs, "gates", "verdicts.jsonl"), tail=4000):
        k = v.get("issue_key") or ""
        if k and (k not in newest or (v.get("decided_at") or 0) >= (newest[k].get("decided_at") or 0)):
            newest[k] = v
    for k, v in newest.items():
        if v.get("gate") == "gate0" and v.get("verdict") == "REJECT" and v.get("blocking") \
                and project_of(k) not in retired:
            reasons = "; ".join(v.get("reasons") or [])[:160] or "ดูคอมเมนต์บนการ์ด"
            at = _dt.datetime.fromtimestamp(v["decided_at"]).isoformat(timespec="seconds") if v.get("decided_at") else ""
            out.append(_item("gate0", ["po"], "การ์ดยังไม่พร้อม — ด่าน 0 ไม่เริ่มงานให้", f"{k} · {reasons}",
                             card=k, cmd=f"python -m core.card_ready {k}", at=at,
                             href=jira_link(k) or f"/trace/{k}", label="แก้การ์ดใน Jira" if jira_link(k) else "ดูการ์ด"))
    return [i for i in out if i["project"] not in retired]


def github_items(snapshot: Optional[dict], retired: Iterable[str] = ()) -> List[dict]:
    """PRs a person must read, from the host's snapshot. ai-merged PRs are one item: a queue."""
    if not snapshot:
        return []
    retired = {p.strip().upper() for p in retired if p.strip()}
    out, queue = [], []
    for pr in snapshot.get("prs") or []:
        labels = set(pr.get("labels") or [])
        card = pr.get("card") or ""
        if project_of(card) in retired:
            continue
        ref = f"{pr.get('repo', '').split('/')[-1]}#{pr.get('number')}"
        if "needs-human-review" in labels and pr.get("state") == "OPEN":
            out.append(_item("pr-review", ["dev", "po"], "PR แตะฐานข้อมูล รอคนรีวิวก่อน merge",
                             f"{card or ref} · {ref} — {pr.get('title', '')[:90]}", card=card,
                             href=pr.get("url", ""), at=pr.get("createdAt", ""), label="เปิด PR"))
        if "review-problem" in labels:
            out.append(_item("pr-problem", ["dev"], "PR ที่คนรีวิวแล้วเจอปัญหา — ยังไม่มีการ์ดแก้",
                             f"{card or ref} · {ref} — {pr.get('title', '')[:90]}", card=card,
                             href=pr.get("url", ""), at=pr.get("mergedAt") or pr.get("createdAt", ""),
                             label="เปิด PR"))
        if "ai-merged" in labels:
            queue.append(pr)
    if queue:
        newest = max(queue, key=lambda p: p.get("mergedAt") or "")
        out.append(_item("pr-queue", ["dev"], f"PR ที่ AI merge แล้ว {len(queue)} ใบ ยังไม่มีคนย้อนดู",
                         "เรียงตามความเสี่ยงด้วย tools.review_queue — อ่านใบที่เสี่ยงสุดก่อน",
                         card=newest.get("card", ""), cmd="python -m tools.review_queue collect",
                         at=newest.get("mergedAt", ""), href=review_queue_url(), label="เปิดคิวรีวิว"))
        out[-1]["project"] = ""          # a queue across projects
        out[-1]["count"] = len(queue)
        out[-1]["jira"] = ""             # the newest card is not what the queue is about
        out[-1]["links"] = [{"text": f"{p.get('repo', '').split('/')[-1]}#{p.get('number')}"
                                     + (f" · {p['card']}" if p.get("card") else "")
                                     + f" — {p.get('title', '')[:70]}", "href": p.get("url", "")}
                            for p in sorted(queue, key=lambda p: p.get("mergedAt") or "", reverse=True)]
    return out


def github_snapshot(root: str) -> Optional[dict]:
    return _read_json(os.path.join(root, "logs", "hub", "github.json"), None)


# ---------------------------------------------------------------- in flight

NOT_BLOCKING = ("pr-queue", "pr-problem")      # reviews after the merge: the chain does not wait on them


def in_flight(events: List[dict], statuses: Dict[str, str], items: List[dict], now: _dt.datetime,
              window_days: int = 7, stall_h: float = 2.0, gate3: Optional[Dict[str, str]] = None) -> List[dict]:
    """One row per card with chain events in the window that is not finished on the board.

    The stage is the card's newest chain event; what blocks it is a record that says so (a paused
    chain, a PR waiting for a person, a held finding, a red QA run, an approved PR in a project
    whose gate 3 does not merge by itself) — or silence longer than `stall_h` while not finished.
    """
    gate3 = gate3 or {}
    since = now - _dt.timedelta(days=window_days)
    last: Dict[str, dict] = {}
    first: Dict[str, _dt.datetime] = {}
    for e in events:
        key = (e.get("payload") or {}).get("issue_key") or ""
        t = parse_ts(e.get("ts"))
        if not key or t is None or t < since or e.get("type") not in EVENT_STEP:
            continue
        first.setdefault(key, t)
        if key not in last or t >= last[key]["_t"]:
            last[key] = dict(e, _t=t)
    blockers: Dict[str, List[str]] = {}
    for i in items:
        # the ai-merged queue holds no card back — the AI merged and the card moves on; a person reads
        # after. It carries the newest card's key only to sort by (1 Jan 2027: ONODE-110, deploying,
        # was shown "blocked" by it, and Apollo repeated that to an executive)
        if i.get("card") and i.get("kind") not in NOT_BLOCKING:
            blockers.setdefault(i["card"], []).append(i["title"])
    rows = []
    for key, e in last.items():
        if (statuses.get(key) or "").strip().lower() in FINISHED:
            continue
        stage, doing = EVENT_STEP[e["type"]]
        age_s = max(0, int((now - e["_t"]).total_seconds()))
        blocked = list(blockers.get(key, []))
        if e["type"] == "tests.failed":
            blocked.append("เทส QA แดง — รอแก้")
        if e["type"] == "code.approved" and gate3.get(project_of(key), "").lower() != "auto":
            blocked.append("ผ่านด่าน 3 แล้ว — รอคน merge")
        if e.get("status") in ("failed", "dead"):
            blocked.append("ขั้นนี้ล้มเหลว — ดู dead-letter บนหน้า Live")
        stalled = not blocked and age_s > stall_h * 3600 and e["type"] != "tests.passed"
        rows.append({"key": key, "project": project_of(key), "stage": stage, "stage_name": STAGES[stage],
                     "doing": doing, "event": e["type"], "since": e["_t"].isoformat(timespec="seconds"),
                     "age_s": age_s, "started": first[key].isoformat(timespec="seconds"),
                     "blocked": blocked, "stalled": stalled})
    rows.sort(key=lambda r: (not r["blocked"], not r["stalled"], r["age_s"]))
    return rows


# ---------------------------------------------------------------- numbers

COST_BY_AGENT_SQL = ("SELECT agent, model, COALESCE(sum(input_tokens),0), COALESCE(sum(cached_input_tokens),0), "
                     "COALESCE(sum(output_tokens),0), count(*) FROM agent_token_usage "
                     "WHERE issue_key LIKE %s GROUP BY 1, 2")
WEEKS_SQL = ("SELECT to_char(date_trunc('week', ts), 'YYYY-MM-DD'), count(DISTINCT issue_key) FROM agent_token_usage "
             "WHERE issue_key LIKE %s AND ts >= now() - interval '12 weeks' GROUP BY 1 ORDER BY 1")

# "main now" for ONE project: the newest run that held this project's cases (not an infra failure),
# counted over those cases only. The home page showed the machine's newest run whatever project was
# picked — MVPIT read "green 432/432", ONODE's regression.
PROJECT_RUN_SQL = (
    "SELECT t.run_id, count(*), count(*) FILTER (WHERE r.status = 'PASS'), count(*) FILTER (WHERE r.status = 'FAIL'), "
    "t.started_at FROM test_case_results r JOIN test_runs t ON t.run_id = r.run_id "
    "WHERE split_part(r.issue_key, '-', 1) = %s AND t.run_id = ("
    " SELECT t2.run_id FROM test_runs t2 WHERE NOT t2.infra_failure AND t2.run_id IN "
    "  (SELECT run_id FROM test_case_results WHERE split_part(issue_key, '-', 1) = %s) "
    " ORDER BY t2.started_at DESC LIMIT 1) "
    "GROUP BY t.run_id, t.started_at")


def project_run(row) -> dict:
    """PROJECT_RUN_SQL's row → the shape ops.tests has ({} = this project has no run on record)."""
    if not row:
        return {}
    run_id, total, passed, failed, started = row
    return {"run_id": run_id, "total": int(total), "passed": int(passed), "failed": int(failed),
            "started_at": str(started)[:19]}


def cost_by_agent(rows, rates: Dict, price) -> List[dict]:
    agg: Dict[str, dict] = {}
    for agent, model, inp, cached, out, n in rows:
        a = agg.setdefault(agent, {"agent": agent, "role": ROLE_NAMES.get(agent, ""), "usd": 0.0,
                                   "calls": 0, "unpriced": []})
        u = price(model, inp, cached, out, rates)
        if u is None:
            a["unpriced"].append(model)
        else:
            a["usd"] += u
        a["calls"] += int(n)
    return sorted(agg.values(), key=lambda a: -a["usd"])


def headline(cards: List[dict], project: str) -> dict:
    mine = [c for c in cards if c.get("project") == project]
    done = [c for c in mine if (c.get("status") or "").lower() == "done"]
    priced = [c for c in mine if c.get("usd")]
    usd = sum(c["usd"] for c in priced)
    return {"cards": len(mine), "done": len(done), "usd": round(usd, 4),
            "per_card": round(usd / len(priced), 4) if priced else None,
            "cases": sum(c.get("cases") or 0 for c in mine), "pass": sum(c.get("pass") or 0 for c in mine),
            "fail": sum(c.get("fail") or 0 for c in mine)}


def recent_rejects(root: str, project: str, n: int = 6) -> List[dict]:
    """The newest blocking refusals of every gate for the project — what a tech lead reads first."""
    out = []
    for v in reversed(_read_jsonl(os.path.join(root, "logs", "gates", "verdicts.jsonl"), tail=3000)):
        if v.get("project") != project or v.get("verdict") != "REJECT" or not v.get("blocking"):
            continue
        out.append({"card": v.get("issue_key"), "gate": v.get("gate"), "engine": v.get("engine"),
                    "check": v.get("check"), "reasons": (v.get("reasons") or [])[:2],
                    "at": _dt.datetime.fromtimestamp(v["decided_at"]).isoformat(timespec="seconds")
                    if v.get("decided_at") else ""})
        if len(out) >= n:
            break
    return out


# ---------------------------------------------------------------- host: the GitHub snapshot

LABELS = (("needs-human-review", "open"), ("ai-merged", "all"), ("review-problem", "all"))


def _repos() -> List[str]:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from core.config import settings, env_value
    retired = {p.strip().upper() for p in (env_value("KB_RETIRED_PROJECTS") or "").split(",") if p.strip()}
    urls = {settings.QA_REPO_URL}
    for k, v in os.environ.items():
        if k.startswith("DEV_REPO_URL_") and v.strip() and k[len("DEV_REPO_URL_"):] not in retired:
            urls.add(v.strip())
    try:
        from core.config import ENV_FILE
        for ln in open(ENV_FILE, encoding="utf-8"):
            m = re.match(r"^\s*DEV_REPO_URL_([A-Z0-9]+)\s*=\s*(\S+)", ln)
            if m and m.group(1) not in retired:
                urls.add(m.group(2).strip().strip('"\''))
    except Exception:
        pass
    out = []
    for u in urls:
        m = re.search(r"github\.com[/:]([^/]+/[^/.\s]+)", u or "")
        if m:
            out.append(m.group(1))
    return sorted(set(out))


def write_github_snapshot(root: str, run=subprocess.run) -> dict:
    prs, errors, repos = {}, [], _repos()
    for repo in repos:
        for label, state in LABELS:
            cmd = ["gh", "pr", "list", "-R", repo, "--label", label, "--state", state, "--limit", "100",
                   "--json", "number,title,url,state,mergedAt,createdAt,headRefName,labels"]
            p = run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=60)
            if p.returncode != 0:
                errors.append(f"{repo} {label}: {(p.stderr or '').strip()[:160]}")
                continue
            for pr in json.loads(p.stdout or "[]"):
                m = _KEY_IN.search(pr.get("title", "")) or _KEY_IN.search(pr.get("headRefName", ""))
                pr["labels"] = [lb.get("name") for lb in pr.get("labels") or []]
                pr["repo"], pr["card"] = repo, (m.group(1) if m else "")
                prs[(repo, pr["number"])] = pr
    snap = {"at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"), "repos": repos,
            "prs": list(prs.values()), "errors": errors}
    path = os.path.join(root, "logs", "hub", "github.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return snap


if __name__ == "__main__":
    if "--github" in sys.argv:
        s = write_github_snapshot(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        print(f"github snapshot: {len(s['prs'])} PR(s) across {len(s['repos'])} repo(s), {len(s['errors'])} error(s)")
        for e in s["errors"]:
            print("  !", e)
        sys.exit(1 if s["errors"] and not s["prs"] else 0)
    print(__doc__)
