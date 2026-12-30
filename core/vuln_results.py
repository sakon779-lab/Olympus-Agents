# -*- coding: utf-8 -*-
"""Every vulnerability round and every red-team proof is kept — results, not only a verdict (27 Nov 2026).

The user, the day the KB began proving holes on QA: these runs need results and a report kept,
like functional and performance tests. Functional results are TestRun nodes; every k6 run is
in core/perf_results. The vulnerability KB had a state file (the latest picture, overwritten
every round) and a ledger of exposures that appeared or went away — nothing that says what a
round asked, what it found, what was done about it, or what Ares showed on QA.

Two records, each in three places (the same layout as perf runs and security findings):
  * a ROUND (`tools/vuln_watch`): dependencies read, what changed upstream, what OSV was asked,
    exposures by project and severity, new / gone, fix cards opened or moved, errors.
      logs/security/vuln_rounds.jsonl · Postgres `vuln_rounds` (+ `vuln_exposures`, the current
      picture, one row per exposure, rewritten each round) · Neo4j `(:VulnRound)`
  * a PROOF (`tools/vuln_prove`): the card, the package version, the advisories, the outcome
    (proven / not-shown / not-an-attack), the findings it recorded, Ares's round (probes, steps,
    outcome), what Ares concluded, the log.
      logs/security/vuln_proofs.jsonl · Postgres `vuln_proofs` ·
      Neo4j `(:VulnProof)-[:FOR]->(:Ticket)`, `-[:TRIED]->(:Advisory)`, `-[:RECORDED]->(:SecurityFinding)`

    python -m core.vuln_results [PROJECT|CARD]     # the report: rounds (trend) + proofs

The jsonl line is written first; the Postgres and graph copies are best-effort and loud.
`VULN_RESULTS_STORES=0` keeps the jsonl only (evals).
"""
import json
import os
import uuid
from collections import Counter
from datetime import datetime, timezone
from typing import Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _dir() -> str:
    return os.getenv("VULN_DIR") or os.path.join(ROOT, "logs", "security")


def rounds_path() -> str:
    return os.path.join(_dir(), "vuln_rounds.jsonl")


def proofs_path() -> str:
    return os.path.join(_dir(), "vuln_proofs.jsonl")


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _append(path: str, rec: Dict) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"⚠️ vuln result {rec.get('id')}: could not write {path}: {e}")


def _stores() -> bool:
    return os.getenv("VULN_RESULTS_STORES", "1") != "0"


# ── a round ──────────────────────────────────────────────────────────────────

def record_round(report: Dict, cards: Optional[List[Dict]] = None, source: str = "vuln_watch") -> Dict:
    exp = report.get("exposures") or []
    by_repo: Dict[str, Dict[str, int]] = {}
    for e in exp:
        r = by_repo.setdefault(e["repo"], {})
        sev = (e.get("severity") or "UNKNOWN").upper()
        r[sev] = r.get(sev, 0) + 1
        if e.get("kev"):
            r["KEV"] = r.get("KEV", 0) + 1
        if e.get("dev"):
            r["dev"] = r.get("dev", 0) + 1
    rec = {"id": f"vr-{uuid.uuid4().hex[:10]}", "ts": report.get("at") or _now(), "source": source,
           "baseline": bool(report.get("baseline")), "deps": report.get("deps", 0),
           "delta": report.get("delta") or {}, "asked": report.get("asked", 0), "fetched": report.get("fetched", 0),
           "exposures": len(exp), "by_repo": by_repo,
           "new": [_slim(e) for e in report.get("new") or []][:200],
           "gone": [_slim(e) for e in report.get("gone") or []][:200],
           "now_blocking": [{**_slim(e), "why_now": e.get("why_now")} for e in report.get("now_blocking") or []][:200],
           "cards": [{k: d.get(k) for k in ("group", "card", "action", "auto", "proof", "start") if k in d}
                     for d in cards or []],
           "errors": list(report.get("errors") or [])[:20], "ok": not report.get("errors")}
    _append(rounds_path(), rec)
    if _stores():
        _round_to_postgres(rec, exp)
        _round_to_graph(rec)
    return rec


def _slim(e: Dict) -> Dict:
    return {k: e.get(k) for k in ("repo", "package", "version", "id", "severity", "kev", "dev", "direct", "fixed")}


_PG_ROUNDS = """CREATE TABLE IF NOT EXISTS vuln_rounds (
    round_id VARCHAR PRIMARY KEY, ran_at TIMESTAMPTZ, source VARCHAR, baseline BOOLEAN, deps INTEGER,
    asked INTEGER, fetched INTEGER, exposures INTEGER, new_count INTEGER, gone_count INTEGER,
    cards_opened INTEGER, ok BOOLEAN, errors TEXT, by_repo TEXT)"""
_PG_EXPOSURES = """CREATE TABLE IF NOT EXISTS vuln_exposures (
    project VARCHAR, eco VARCHAR, package VARCHAR, version VARCHAR, advisory VARCHAR, severity VARCHAR,
    kev BOOLEAN, dev BOOLEAN, direct BOOLEAN, file VARCHAR, fixed VARCHAR, summary TEXT, url VARCHAR,
    first_seen TIMESTAMPTZ, round_id VARCHAR, PRIMARY KEY (project, eco, package, version, advisory))"""
_PG_PROOFS = """CREATE TABLE IF NOT EXISTS vuln_proofs (
    proof_id VARCHAR PRIMARY KEY, ran_at TIMESTAMPTZ, issue_key VARCHAR, project VARCHAR, package VARCHAR,
    version VARCHAR, advisories TEXT, outcome VARCHAR, findings TEXT, probes INTEGER, steps INTEGER,
    ares_outcome VARCHAR, target VARCHAR, conclusion TEXT, log VARCHAR)"""


def _engine():
    from sqlalchemy import create_engine
    from core.config import settings
    return create_engine(settings.DATABASE_URI)


def _round_to_postgres(rec: Dict, exp: List[Dict]) -> None:
    try:
        from sqlalchemy import text
        with _engine().begin() as c:
            c.execute(text(_PG_ROUNDS))
            c.execute(text(_PG_EXPOSURES))
            c.execute(text("""INSERT INTO vuln_rounds VALUES (:id, :ts, :src, :b, :deps, :asked, :fetched, :exp,
                              :new, :gone, :cards, :ok, :err, :by) ON CONFLICT (round_id) DO NOTHING"""),
                      {"id": rec["id"], "ts": rec["ts"], "src": rec["source"], "b": rec["baseline"], "deps": rec["deps"],
                       "asked": rec["asked"], "fetched": rec["fetched"], "exp": rec["exposures"],
                       "new": len(rec["new"]), "gone": len(rec["gone"]),
                       "cards": sum(1 for d in rec["cards"] if d.get("action") == "opened"), "ok": rec["ok"],
                       "err": "\n".join(rec["errors"]), "by": json.dumps(rec["by_repo"], ensure_ascii=False)})
            # the current picture: a round that could not read a repo keeps that repo's rows (vuln_kb
            # carries its exposures over), so the table is rewritten from the round's own list
            c.execute(text("DELETE FROM vuln_exposures"))
            for e in exp:
                c.execute(text("""INSERT INTO vuln_exposures VALUES (:p, :eco, :pkg, :ver, :id, :sev, :kev, :dev,
                                  :direct, :file, :fixed, :sum, :url, :fs, :rid) ON CONFLICT DO NOTHING"""),
                          {"p": e["repo"], "eco": e["eco"], "pkg": e["package"], "ver": e["version"], "id": e["id"],
                           "sev": e.get("severity"), "kev": bool(e.get("kev")), "dev": bool(e.get("dev")),
                           "direct": bool(e.get("direct")), "file": e.get("file"),
                           "fixed": ", ".join(e.get("fixed") or []), "sum": (e.get("summary") or "")[:500],
                           "url": e.get("url"), "fs": e.get("first_seen"), "rid": rec["id"]})
    except Exception as e:                       # noqa: BLE001
        print(f"⚠️ vuln round {rec['id']}: Postgres copy failed: {str(e)[:160]}")


def _graph(query: str, **params) -> None:
    from core.tools.neo4j_ops import get_neo4j_driver
    d = get_neo4j_driver()
    try:
        with d.session() as s:
            s.run(query, **params)
    finally:
        d.close()


def _round_to_graph(rec: Dict) -> None:
    try:
        _graph("""MERGE (r:VulnRound {id: $id})
                  SET r.ran_at = $ts, r.deps = $deps, r.asked = $asked, r.exposures = $exp, r.new = $new,
                      r.gone = $gone, r.ok = $ok, r.by_repo = $by""",
               id=rec["id"], ts=rec["ts"], deps=rec["deps"], asked=rec["asked"], exp=rec["exposures"],
               new=len(rec["new"]), gone=len(rec["gone"]), ok=rec["ok"], by=json.dumps(rec["by_repo"]))
        # a proof is usually kept before its fix card reaches the KB (the Jira sweep syncs new cards
        # later, and no writer here may create a Ticket) — every round links the ones whose card now exists
        _graph("""MATCH (p:VulnProof) WHERE p.issue_key IS NOT NULL AND NOT (p)-[:FOR]->(:Ticket)
                  MATCH (t:Ticket {id: p.issue_key}) MERGE (p)-[:FOR]->(t)""")
    except Exception as e:                       # noqa: BLE001
        print(f"⚠️ vuln round {rec['id']}: graph copy failed: {str(e)[:160]}")


# ── a proof ──────────────────────────────────────────────────────────────────

def conclusion_from_log(path: str) -> str:
    """What Ares concluded: its "NOT REACHABLE:" paragraph, else the end of its round's output."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return ""
    i = text.rfind("NOT REACHABLE:")
    if i >= 0:
        return text[i:i + 1500].strip()
    j = text.rfind("Findings recorded this round")
    return text[max(0, (j if j >= 0 else len(text)) - 1200):(j if j >= 0 else len(text)) + 400].strip()


def record_proof(card: str, es: List[Dict], outcome: str, findings: List[Dict], ares_round: Optional[Dict],
                 target: str = "", log: str = "") -> Dict:
    e0 = es[0] if es else {}
    rec = {"id": f"vp-{uuid.uuid4().hex[:10]}", "ts": _now(), "issue_key": card, "project": card.split("-")[0],
           "package": e0.get("package"), "version": e0.get("version"), "eco": e0.get("eco"),
           "advisories": [{"id": e["id"], "severity": e.get("severity"), "kev": bool(e.get("kev"))} for e in es],
           "outcome": outcome,
           "findings": [{"id": f["id"], "severity": f.get("severity"), "title": f.get("title")} for f in findings],
           "ares": {k: (ares_round or {}).get(k) for k in ("job_id", "outcome", "probes", "steps")},
           "target": target, "log": log,
           "conclusion": conclusion_from_log(os.path.join(ROOT, log)) if log else ""}
    _append(proofs_path(), rec)
    if _stores():
        _proof_to_postgres(rec)
        _proof_to_graph(rec)
    return rec


def _proof_to_postgres(rec: Dict) -> None:
    try:
        from sqlalchemy import text
        with _engine().begin() as c:
            c.execute(text(_PG_PROOFS))
            c.execute(text("""INSERT INTO vuln_proofs VALUES (:id, :ts, :k, :p, :pkg, :ver, :adv, :out, :f, :probes,
                              :steps, :ao, :tg, :con, :log) ON CONFLICT (proof_id) DO NOTHING"""),
                      {"id": rec["id"], "ts": rec["ts"], "k": rec["issue_key"], "p": rec["project"], "pkg": rec["package"],
                       "ver": rec["version"], "adv": ", ".join(a["id"] for a in rec["advisories"]), "out": rec["outcome"],
                       "f": ", ".join(f["id"] for f in rec["findings"]), "probes": rec["ares"].get("probes"),
                       "steps": rec["ares"].get("steps"), "ao": rec["ares"].get("outcome"), "tg": rec["target"],
                       "con": rec["conclusion"][:4000], "log": rec["log"]})
    except Exception as e:                       # noqa: BLE001
        print(f"⚠️ vuln proof {rec['id']}: Postgres copy failed: {str(e)[:160]}")


def _proof_to_graph(rec: Dict) -> None:
    try:
        _graph("""MERGE (p:VulnProof {id: $id})
                  SET p.ran_at = $ts, p.outcome = $out, p.package = $pkg, p.version = $ver, p.probes = $probes,
                      p.conclusion = $con, p.log = $log, p.issue_key = $key
                  WITH p OPTIONAL MATCH (t:Ticket {id: $key})
                  FOREACH (_ IN CASE WHEN t IS NULL THEN [] ELSE [1] END | MERGE (p)-[:FOR]->(t))
                  WITH p UNWIND $advs AS aid OPTIONAL MATCH (a:Advisory {id: aid})
                  FOREACH (_ IN CASE WHEN a IS NULL THEN [] ELSE [1] END | MERGE (p)-[:TRIED]->(a))
                  WITH DISTINCT p UNWIND (CASE WHEN size($fids) = 0 THEN [null] ELSE $fids END) AS fid
                  OPTIONAL MATCH (f:SecurityFinding {id: fid})
                  FOREACH (_ IN CASE WHEN f IS NULL THEN [] ELSE [1] END | MERGE (p)-[:RECORDED]->(f))""",
               id=rec["id"], ts=rec["ts"], out=rec["outcome"], pkg=rec["package"], ver=rec["version"],
               probes=rec["ares"].get("probes"), con=rec["conclusion"][:4000], log=rec["log"], key=rec["issue_key"],
               advs=[a["id"] for a in rec["advisories"]], fids=[f["id"] for f in rec["findings"]])
    except Exception as e:                       # noqa: BLE001
        print(f"⚠️ vuln proof {rec['id']}: graph copy failed: {str(e)[:160]}")


# ── the report ───────────────────────────────────────────────────────────────

def _read(path: str) -> List[Dict]:
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def rounds(scope: str = "") -> List[Dict]:
    return _read(rounds_path())


def proofs(scope: str = "") -> List[Dict]:
    scope = str(scope or "").upper()
    return [p for p in _read(proofs_path())
            if not scope or p.get("issue_key") == scope or str(p.get("issue_key", "")).startswith(scope + "-")]


def report(scope: str = "", last: int = 10) -> str:
    scope = str(scope or "").upper()
    rs, ps = rounds(), proofs(scope)
    lines = [f"vulnerability results{' for ' + scope if scope else ''} — {len(rs)} round(s), {len(ps)} proof(s) kept"]
    if scope and "-" in scope:
        rs = []                                  # a card's report is its proofs; rounds are per project
        lines[0] = f"vulnerability results for {scope} — {len(ps)} proof(s) kept"
    if rs:
        lines.append("\nRounds (newest last):")
        for r in rs[-last:]:
            repos = r.get("by_repo") or {}
            if scope and "-" not in scope:
                repos = {k: v for k, v in repos.items() if k == scope}
            pic = " · ".join(f"{k} {sum(v for s, v in c.items() if s not in ('KEV', 'dev'))}"
                             + (f" ({', '.join(f'{s} {c[s]}' for s in ('MALICIOUS', 'CRITICAL', 'HIGH', 'KEV') if s in c)})"
                                if any(s in c for s in ('CRITICAL', 'HIGH', 'KEV', 'MALICIOUS')) else "")
                             for k, c in sorted(repos.items()))
            cards = Counter(d.get("action") for d in r.get("cards") or [])
            lines.append(f"  {r['ts']}  {'BASELINE ' if r.get('baseline') else ''}{r.get('deps')} deps · asked "
                         f"{r.get('asked')} · new {len(r.get('new') or [])} · gone {len(r.get('gone') or [])}"
                         + (f" · cards {dict(cards)}" if cards else "") + (" · ERRORS" if not r.get("ok") else "")
                         + f"\n      {pic or '—'}")
    if ps:
        lines.append("\nRed-team proofs on QA:")
        for p in ps[-last:]:
            a = p.get("ares") or {}
            lines.append(f"  {p['ts']}  {p['issue_key']:<10} {p.get('package')}@{p.get('version')}  "
                         f"{p['outcome'].upper():<13} {', '.join(x['id'] for x in p.get('advisories') or [])[:80]}"
                         f"\n      Ares: {a.get('outcome') or '?'} · {a.get('probes') or 0} probes · {a.get('steps') or 0} steps"
                         + (f" · findings {', '.join(f['id'] for f in p['findings'])}" if p.get("findings") else "")
                         + f" · log {p.get('log')}")
            if p.get("conclusion"):
                lines.append("      " + " ".join(p["conclusion"].split())[:300])
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    from core.utils import force_utf8_output
    force_utf8_output()
    print(report(sys.argv[1] if len(sys.argv) > 1 else ""))
