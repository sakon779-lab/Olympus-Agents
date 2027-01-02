"""What Apollo knows about Olympus itself (OLY-68, 1 Jan 2027).

Apollo answered from the KB (cards, code, tests) and six SQL tables. Asked from the home page, a
person's first questions are about Olympus: what waits for me, what is running and why is it stuck,
what does gate 2 check, who is Themis. Two tools, no LLM:

- `olympus_status(project)` — the home page's own data (/home/data on the gateway): headline numbers,
  what waits for a person, cards in flight, the daemon and regression state. One source with the page,
  so Apollo never says something the page contradicts.
- `explain_olympus(topic)` — Olympus's own documentation (CLAUDE.md, every agent's role.md), the
  paragraphs that match the topic, each with its `file:line` so the answer can be followed back.
"""
import json
import os
import re
import urllib.request
from typing import Callable, Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GATEWAY = os.getenv("A2A_GATEWAY_URL") or "http://127.0.0.1:8100"


# ---------------------------------------------------------------- the home page's data

def _service_token() -> str:
    try:
        from core.config import settings
        return str(getattr(settings, "GATEWAY_SERVICE_TOKEN", "") or "")
    except Exception:  # noqa: BLE001
        return ""


def _fetch(project: str) -> dict:
    url = f"{GATEWAY.rstrip('/')}/home/data" + (f"?project={project}" if project else "")
    req = urllib.request.Request(url)
    token = _service_token()
    if token:   # the gateway asks who is reading (OLY-71); a program reads as the service
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=20) as r:          # noqa: S310 — our own gateway
        return json.loads(r.read().decode("utf-8"))


def _ago(s) -> str:
    if s is None:
        return "?"
    s = int(s)
    return f"{s // 3600} h {s % 3600 // 60} min" if s >= 3600 else f"{s // 60} min"


def olympus_status(project: str = "", fetch: Callable[[str], dict] = None) -> str:
    """The state of Olympus now, as the home page shows it."""
    try:
        d = (fetch or _fetch)((project or "").strip().upper())
    except Exception as e:                                          # noqa: BLE001
        return f"Error: the gateway's /home/data did not answer ({str(e)[:160]}) — is the gateway running?"
    h = d.get("headline") or {}
    lines = [f"🔗 Reference: {GATEWAY}/home (project {d.get('project')}; projects: {', '.join(d.get('projects') or [])})",
             f"Project {d.get('project')}: {h.get('done')} of {h.get('cards')} cards delivered; LLM cost "
             f"${h.get('usd', 0):.2f} in all, ${h.get('per_card', 0):.2f} per card; QA cases of its cards "
             f"{h.get('pass')}/{h.get('cases')} passing ({h.get('fail')} failing)."]
    w = d.get("waiting") or []
    lines.append(f"\nWaiting for a person ({len(w)}):" if w else "\nNothing is waiting for a person.")
    for i in w:
        lines.append(f"- [{i.get('kind')}] {i.get('title')} — {i.get('detail')}"
                     + (f" · open: {i['href']}" if i.get("href") else "")
                     + (f" · command: {i['cmd']}" if i.get("cmd") else ""))
        for ln in (i.get("links") or [])[:8]:
            lines.append(f"    · {ln.get('text')} {ln.get('href')}")
    f = d.get("in_flight") or []
    lines.append(f"\nIn flight ({len(f)}): a card with chain events in the last 7 days, not Done" if f
                 else "\nNo card is in flight.")
    for c in f:
        state = ("BLOCKED: " + "; ".join(b.get("text", str(b)) if isinstance(b, dict) else str(b)
                                          for b in c.get("blocked") or [])) if c.get("blocked") else \
            (f"silent for {_ago(c.get('age_s'))} (no chain event since {c.get('since')})" if c.get("stalled")
             else f"last event {_ago(c.get('age_s'))} ago")
        lines.append(f"- {c.get('key')} {c.get('summary', '')[:90]} — stage {c.get('stage_name')}: "
                     f"{c.get('doing')} (event {c.get('event')}); {state} · trace: {GATEWAY}/trace/{c.get('key')}")
    o = d.get("ops") or {}
    kb, t = o.get("kb_sync") or {}, o.get("tests") or {}
    if kb or t:
        lines.append("\nOperations:")
        if kb:
            lines.append(f"- KB sync: {'running' if kb.get('alive') else 'NOT running'}, steps "
                         f"{'ok' if kb.get('ok') else 'failing'}, drift {'clean' if kb.get('drift_clean') else 'NOT clean'}"
                         + (f", last round {_ago(kb.get('last_round_age_s'))} ago" if kb.get("last_round_age_s") is not None else ""))
        if t:
            lines.append(f"- regression: {t.get('passed')}/{t.get('total')} ({t.get('run_id', '')})")
    if d.get("errors"):
        lines.append("\nWhat the page could not read: " + "; ".join(map(str, d["errors"]))[:400])
    return "\n".join(lines)


# ---------------------------------------------------------------- Olympus's own documentation

# Thai words a person uses for Olympus's parts, and the English the docs use
_ALIASES = {
    "ด่าน": "gate", "ด่าน0": "gate 0", "ด่าน1": "gate 1", "ด่าน2": "gate 2", "ด่าน3": "gate 3",
    "ผู้ตรวจ": "themis", "ออกแบบระบบ": "prometheus", "ออกแบบเทส": "athena", "นักพัฒนา": "hephaestus",
    "รันเทส": "artemis", "คลังความรู้": "apollo", "ดีพลอย": "deploy hermes", "ช่องโหว่": "vulnerability",
    "ค่าใช้จ่าย": "cost rates", "เงินหมด": "quota spent balance paused", "หยุด": "paused stopped", "สัญญา": "contract", "การ์ด": "card",
    "เทสเคส": "test case csv", "ภาพ": "screenshot baseline visual", "ฐานข้อมูล": "database migrations liquibase",
    "แดง": "red failing", "เขียว": "green passing", "รีวิว": "review", "ทีมแดง": "red team ares",
    "ทีมน้ำเงิน": "blue team aegis",
}
_STOP = {"the", "a", "an", "is", "are", "what", "how", "does", "do", "of", "to", "in", "and", "or", "why",
         "คือ", "อะไร", "ยังไง", "ทำไม", "ของ", "ที่", "และ", "ไหม", "มั้ย"}


def _terms(topic: str) -> List[str]:
    t = topic.lower()
    for th, en in _ALIASES.items():
        if th in t.replace(" ", "") or th in t:
            t += " " + en
    t = re.sub(r"gate\s+(\d)", r"gate\1", t)
    words = [w for w in re.findall(r"[a-z0-9_.\-]+|[\u0e00-\u0e7f]+", t) if w not in _STOP and len(w) > 1]
    return list(dict.fromkeys(words))


def _paragraphs(path: str) -> List[Tuple[int, str]]:
    """(first line number, text) per paragraph: a blank line or a new top-level bullet starts one."""
    out, start, buf = [], 0, []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            starts = line.startswith(("- ", "#")) or re.match(r"\s{1,4}\*\*[A-Z]", line)
            if (not line.strip() or starts) and buf:
                out.append((start, "".join(buf)))
                buf = []
            if line.strip():
                if not buf:
                    start = n
                buf.append(line)
    if buf:
        out.append((start, "".join(buf)))
    return out


def _docs() -> List[str]:
    files = [os.path.join(ROOT, "CLAUDE.md")]
    adir = os.path.join(ROOT, "agents")
    for a in sorted(os.listdir(adir)) if os.path.isdir(adir) else []:
        p = os.path.join(adir, a, "role.md")
        if os.path.isfile(p):
            files.append(p)
    return files


def explain_olympus(topic: str, top: int = 3, files: Optional[List[str]] = None) -> str:
    """The paragraphs of Olympus's docs that best match `topic`, each with file:line."""
    terms = _terms(topic or "")
    if not terms:
        return "Error: say what to explain (an agent, a gate, a word on the page)."
    scored = []
    for path in files or _docs():
        try:
            rel = os.path.relpath(path, ROOT).replace("\\", "/")
        except ValueError:                       # another drive (Windows)
            rel = path.replace("\\", "/")
        for line, text in _paragraphs(path):
            low = re.sub(r"gate\s+(\d)", r"gate\1", text.lower())
            hits = [w for w in terms if w in low]
            if not hits:
                continue
            # every distinct term counts, a term in the paragraph's opening (its bold title) counts
            # double; among equals the shorter paragraph is the more specific one
            score = 2 * len(hits) + sum(1 for w in hits if w in low[:200]) - len(low) / 20000
            scored.append((score, rel, line, text.strip()))
    if not scored:
        return f"Nothing in Olympus's docs (CLAUDE.md, agents/*/role.md) matches {topic!r}."
    scored.sort(key=lambda s: -s[0])
    out = []
    for score, rel, line, text in scored[:top]:
        out.append(f"🔗 Reference: {rel}:{line}\n{text[:1400]}" + (" …" if len(text) > 1400 else ""))
    return "\n\n".join(out)


# ---------------------------------------------------------------- the test runs that failed

def _bkk(iso: str) -> str:
    """An ISO time (UTC in the graph) as Bangkok local, the time a person here reads."""
    import datetime as _dt
    try:
        t = _dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        return t.astimezone(_dt.timezone(_dt.timedelta(hours=7))).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(iso)


def _graph_failures(project: str, runs: int) -> List[dict]:
    """The newest TestRuns with failed cases and each case's error text — the KB keeps every run and, on
    the EXECUTED edge, the error of every failed case (tools/sync_test_results, since Jul 2026)."""
    from neo4j import GraphDatabase
    from core.config import settings
    d = GraphDatabase.driver(settings.NEO4J_URI, auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))
    try:
        with d.session() as s:
            q = """MATCH (r:TestRun)-[e:EXECUTED]->(tc:TestCase) WHERE toUpper(e.status) IN ['FAIL','FAILED']
                   AND ($p = '' OR tc.tc_uid STARTS WITH $p + '-')
                   WITH r, collect({uid: tc.tc_uid, title: tc.title, file: tc.robot_file, error: e.error_message}) AS cases
                   ORDER BY r.started_at DESC LIMIT $n
                   OPTIONAL MATCH (g:TestRun) WHERE g.started_at > r.started_at AND g.failed = 0
                   WITH r, cases, g ORDER BY g.started_at
                   WITH r, cases, collect(g)[0] AS green
                   RETURN properties(r) AS run, cases, green.started_at AS green_at, green.run_id AS green_run
                   ORDER BY run.started_at DESC"""
            return [dict(x) for x in s.run(q, p=project, n=runs)]
    finally:
        d.close()


def _errors_of(run_id: str) -> Dict[str, str]:
    """tc_uid -> the error text from Postgres — only for a case whose KB edge has none (Postgres keeps
    TEST_RESULTS_RETENTION_DAYS of runs; the KB keeps them all)."""
    try:
        import sqlalchemy as sa
        from core.config import settings
        e = sa.create_engine(settings.DATABASE_URI)
        with e.connect() as c:
            rows = c.execute(sa.text("SELECT tc_uid, error_message FROM test_case_results WHERE run_id = :r "
                                     "AND upper(status) IN ('FAIL','FAILED') AND error_message IS NOT NULL"),
                             {"r": run_id}).fetchall()
        return {r[0]: r[1] for r in rows}
    except Exception:  # noqa: BLE001 — no error text is not an error
        return {}


def _merged_before(project: str, started_iso: str, minutes: int = 90) -> List[str]:
    """Commits that reached the project's main in the `minutes` before a run — a lead, never proof."""
    import datetime as _dt
    import subprocess
    from core.config import env_value, settings
    if not project or not env_value(f"DEV_REPO_URL_{project}"):
        return []
    repo = settings.workspace_for("Apollo", f"{project}-1")
    try:
        t = _dt.datetime.fromisoformat(str(started_iso).replace("Z", "+00:00"))
        since = (t - _dt.timedelta(minutes=minutes)).isoformat()
        out = subprocess.run(["git", "-C", repo, "log", "origin/main", "--first-parent", f"--since={since}",
                              f"--until={t.isoformat()}", "--format=%h|%cI|%s"],
                             capture_output=True, text=True, encoding="utf-8", timeout=20)
        rows = [ln.split("|", 2) for ln in out.stdout.splitlines() if ln.count("|") >= 2]

        def gap(when):
            try:
                return f"{int((t - _dt.datetime.fromisoformat(when)).total_seconds() // 60)} min before the run"
            except ValueError:
                return ""
        return [f"{h} {_bkk(when)[-5:]} ({gap(when)}) {subj}" for h, when, subj in rows][:8]
    except Exception:  # noqa: BLE001
        return []


_NAMED = re.compile(r'\b(constraint|relation|column|table|index|function|trigger)\s+"([A-Za-z_][A-Za-z0-9_]{2,62})"', re.I)


def named_objects(errors: List[str]) -> List[Tuple[str, str]]:
    """(kind, name) of every database object an error names in quotes — `violates foreign key constraint
    "x_fkey"`, `relation "y" does not exist` — most named first."""
    seen: Dict[Tuple[str, str], int] = {}
    for e in errors:
        found = [(k.lower(), n) for k, n in _NAMED.findall(str(e or ""))]
        # "insert on table T violates constraint C": the constraint is the news, the table only its host
        specific = any(k not in ("table", "relation", "column") for k, _ in found)
        for kind, name in found:
            if specific and kind in ("table", "relation"):
                continue
            seen[(kind, name)] = seen.get((kind, name), 0) + 1
    return [k for k, _ in sorted(seen.items(), key=lambda x: -x[1])][:4]


def _introduced_by(project: str, name: str, before_iso: str) -> str:
    """The first commit on the project's main (before the run) whose diff adds or removes `name` — git's
    own pickaxe, no guess: "which change brought in the thing this error names"."""
    import datetime as _dt
    import subprocess
    from core.config import env_value, settings
    if not project or not env_value(f"DEV_REPO_URL_{project}"):
        return ""
    repo = settings.workspace_for("Apollo", f"{project}-1")
    try:
        t = _dt.datetime.fromisoformat(str(before_iso).replace("Z", "+00:00"))
        out = subprocess.run(["git", "-C", repo, "log", "origin/main", "--reverse", f"--until={t.isoformat()}",
                              f"-S{name}", "--format=%h|%cI|%s", "--name-only"],
                             capture_output=True, text=True, encoding="utf-8", timeout=30)
        lines = [ln for ln in out.stdout.splitlines()]
        for i, ln in enumerate(lines):
            if ln.count("|") >= 2:
                h, when, subj = ln.split("|", 2)
                files = [f for f in lines[i + 1:i + 6] if f and "|" not in f][:3]
                return f"{h} {_bkk(when)} {subj}" + (f" ({', '.join(files)})" if files else "")
    except Exception:  # noqa: BLE001
        pass
    return ""


def recent_failures(project: str = "", runs: int = 3, graph: Callable = None, errors: Callable = None,
                    merged: Callable = None, introduced: Callable = None) -> str:
    """The newest test runs that had red cases: when, which cases of which cards, their error text while
    it is kept, when the suite was green again, and what merged on main just before. 1 Jan 2027 (OLY-68):
    asked "what was the last failing run about", Apollo looked only at the current (green) state and said
    no failure was on record — 468 runs were in the KB with every failed case's error, the newest red one
    the ONODE-102 double-key merge ("violates foreign key constraint …_quarantine_fkey")."""
    project = re.sub(r"[^A-Z0-9]", "", (project or "").upper())
    runs = max(1, min(int(runs or 3), 10))
    try:
        found = (graph or _graph_failures)(project, runs)
    except Exception as e:                                          # noqa: BLE001
        return f"Error: the KB's test runs could not be read ({str(e)[:160]})."
    if not found:
        return f"No test run in the KB has a failed case{' of ' + project if project else ''}."
    out = []
    for f in found:
        r, cases = f["run"], f["cases"]
        cards: Dict[str, int] = {}
        for c in cases:
            k = str(c.get("uid") or "").split("::")[0]
            cards[k] = cards.get(k, 0) + 1
        errs = {c["uid"]: c["error"] for c in cases if c.get("error")}
        if len(errs) < len(cases):
            errs = {**(errors or _errors_of)(r.get("run_id")), **errs}
        head = (f"RUN {r.get('run_id')} ({r.get('source')}) at {_bkk(r.get('started_at'))} Bangkok: "
                f"{r.get('failed')} of {r.get('total')} failed" + (" — marked an INFRASTRUCTURE failure"
                                                                   if r.get("infra_failure") else ""))
        lines = [head, "  cards hit: " + ", ".join(f"{k} ({n})" for k, n in sorted(cards.items(), key=lambda x: -x[1]))]
        # EVIDENCE first: what the errors name, and the commit that brought it in; then what merged just before
        projs = sorted({k.split("-")[0] for k in cards if "-" in k})
        objs = named_objects(list(errs.values()))
        for kind, name in objs:
            for p in projs:
                by = (introduced or _introduced_by)(p, name, r.get("started_at"))
                if by:
                    n = sum(1 for e in errs.values() if name in str(e))
                    lines.append(f"  EVIDENCE: {n} of the errors name {kind} \"{name}\" — it was brought into {p} "
                                 f"main by {by}. A schema object is the app's own change, not the environment.")
                    break
        for p in projs:
            m = (merged or _merged_before)(p, r.get("started_at"))
            if m:
                lines.append(f"  merged on {p} main shortly before (searched 90 min back; a lead, not proof): " + " | ".join(m))
        for c in cases[:20]:
            err = " ".join(str(errs.get(c.get("uid")) or "").split())
            lines.append(f"  - {c.get('uid')}: {str(c.get('title') or '')[:110]}"
                         + (f"\n      error: {err[:240]}" if err else ""))
        if len(cases) > 20:
            lines.append(f"  … {len(cases) - 20} more")
        if not errs:
            lines.append("  (no error text was recorded for this run's failed cases)")
        lines.append(f"  green again: {_bkk(f['green_at'])} ({f['green_run']})" if f.get("green_at")
                     else "  not green again since (no later run without failures)")
        for k in list(cards)[:4]:
            lines.append(f"  🔗 Reference: {GATEWAY}/trace/{k}")
        out.append("\n".join(lines))
    return "\n\n".join(out)
