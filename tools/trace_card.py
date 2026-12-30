"""One card, end to end, on one page: Jira → design contract → test design → test script → result (OLY-64).

    python -m tools.trace_card <KEY> [--out PATH] [--open]

A requirement traceability matrix built from what Olympus already keeps, no LLM: the card (Jira, else
the KB), its design contract (git, `contract_store.contract_from_git`) and the obligation ids it
assigns, the card's test design on QA origin/main (`test_designs/<KEY>.csv`, the `Covers` column),
the KB's TestCase → TestScript → TestRun (EXECUTED) for every row, the PRs that carry the card's key,
and the red team's rounds and findings. The answer to "show me that requirement X was tested, and
how, and did it pass" — without opening five tools.

The page is ONE self-contained HTML file (no script, no font or CSS fetched) so it opens offline and
can be sent as it is. Everything people outside the run wrote — the card, the rows, the test names —
is escaped: a card is outsider-written text, never markup.

Sources are injectable (`collect(key, sources={...})`) so the eval runs with no network or store.
`evals/test_trace_card.py`.
"""
from __future__ import annotations

import argparse
import csv
import datetime as _dt
import html
import io
import json
import os
import re
import subprocess
import sys
from typing import Callable, Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_ID = re.compile(r"\b[WEXB]\d+\b", re.IGNORECASE)


# ── sources (each one fails soft: a page with a hole says so, it never invents) ──────────────────

def _jira(key: str) -> Dict:
    try:
        import core.network_fix  # noqa: F401
        from core.tools.jira_ops import get_jira_issue
        r = get_jira_issue(key)
        return r if r.get("success") else {}
    except Exception:                                   # noqa: BLE001
        return {}


def _kb_ticket(key: str) -> Dict:
    try:
        from core.tools.neo4j_ops import get_neo4j_driver
        with get_neo4j_driver().session() as s:
            r = s.run("MATCH (t:Ticket {id: $k}) OPTIONAL MATCH (t)-[:HAS_CHUNK]->(c:Chunk) "
                      "RETURN t.summary AS summary, t.status AS status, t.type AS type, "
                      "collect(c.text)[0] AS text", k=key).single()
            return dict(r) if r else {}
    except Exception:                                   # noqa: BLE001
        return {}


def _contract(key: str) -> Optional[Dict]:
    try:
        from core.contract_store import contract_from_git
        return contract_from_git(key)
    except Exception:                                   # noqa: BLE001
        return None


def _qa_clone() -> str:
    from core.config import settings
    return os.path.join(settings.BASE_WORKSPACE_DIR, f"{settings._repo_name(settings.QA_REPO_URL)}_Regression")


def _csv_rows(key: str) -> List[Dict]:
    """The card's test design as QA origin/main has it (Olympus's own regression clone)."""
    ws = _qa_clone()
    if not os.path.isdir(os.path.join(ws, ".git")):
        return []
    try:
        from core.tools.git_ops import fetch_origin
        fetch_origin(ws, "main")
        out = subprocess.run(["git", "-C", ws, "show", f"origin/main:test_designs/{key}.csv"],
                             capture_output=True, timeout=60)
        if out.returncode != 0:
            return []
        return list(csv.DictReader(io.StringIO(out.stdout.decode("utf-8-sig"))))
    except Exception:                                   # noqa: BLE001
        return []


def _kb_cases(key: str) -> Dict[str, Dict]:
    """CaseID → {status, last_run_at, script, line, runs: {PASS: n, FAIL: n}, run_id, source}."""
    try:
        from core.tools.neo4j_ops import get_neo4j_driver
        q = """MATCH (tc:TestCase)-[:VALIDATES]->(:Ticket {id: $k})
               OPTIONAL MATCH (tc)-[:IMPLEMENTS]-(sc:TestScript)
               OPTIONAL MATCH (tc)-[e:EXECUTED]-(run:TestRun)
               WITH tc, sc, e, run ORDER BY run.started_at DESC
               WITH tc, sc, collect({status: e.status, run_id: run.run_id, source: run.source,
                                     at: run.started_at})[..400] AS runs
               RETURN tc.tc_id AS id, tc.last_status AS status, tc.last_run_at AS at,
                      sc.file_path AS script, sc.name AS test, tc.robot_lineno AS line, runs"""
        out: Dict[str, Dict] = {}
        with get_neo4j_driver().session() as s:
            for r in s.run(q, k=key):
                runs = [x for x in r["runs"] if x.get("status")]
                tally: Dict[str, int] = {}
                for x in runs:
                    tally[x["status"]] = tally.get(x["status"], 0) + 1
                last = runs[0] if runs else {}
                out[r["id"]] = {"status": r["status"], "at": r["at"], "script": r["script"], "test": r["test"],
                                "line": r["line"], "runs": tally, "run_id": last.get("run_id"),
                                "source": last.get("source")}
        return out
    except Exception:                                   # noqa: BLE001
        return {}


def _slug(url: str) -> str:
    return re.sub(r"^https?://github\.com/", "", (url or "").rstrip("/")).removesuffix(".git")


def _prs(key: str) -> List[Dict]:
    from core.config import settings
    repos = [("app", _slug(settings.repo_url_for(key, agent_name="Hephaestus"))), ("qa", _slug(settings.QA_REPO_URL))]
    word = re.compile(rf"\b{re.escape(key)}\b")
    out = []
    for side, slug in repos:
        try:
            r = subprocess.run(["gh", "pr", "list", "--repo", slug, "--state", "all", "--limit", "30",
                                "--search", f"{key} in:title", "--json", "number,title,state,mergedAt,url,labels"],
                               capture_output=True, timeout=60)
            for p in json.loads(r.stdout.decode("utf-8") or "[]"):
                if word.search(p.get("title") or ""):
                    out.append({"side": side, "repo": slug, "number": p["number"], "title": p["title"],
                                "state": p["state"], "merged": (p.get("mergedAt") or "")[:10], "url": p["url"],
                                "labels": [x["name"] for x in p.get("labels") or []]})
        except Exception:                               # noqa: BLE001
            continue
    return sorted(out, key=lambda p: (p["merged"] or "9999", p["number"]))


def _security(key: str) -> Dict:
    from core import security_probe as sp
    try:
        findings = [f for f in sp.load_findings() if f.get("issue_key") == key]
    except Exception:                                   # noqa: BLE001
        findings = []
    rounds = []
    p = os.path.join(os.path.dirname(sp.findings_path()), "rounds.jsonl")
    try:
        with open(p, encoding="utf-8") as fh:
            rounds = [r for r in (json.loads(x) for x in fh if x.strip()) if r.get("issue_key") == key]
    except OSError:
        pass
    return {"findings": [{k: f.get(k) for k in ("id", "title", "severity", "status")} for f in findings],
            "rounds": [{k: r.get(k) for k in ("ts", "kind", "outcome", "probes")} for r in rounds]}


def _links() -> Dict[str, str]:
    from core.config import settings
    return {"jira": (settings.JIRA_URL or "").rstrip("/"), "qa": _slug(settings.QA_REPO_URL)}


SOURCES: Dict[str, Callable] = {"jira": _jira, "kb_ticket": _kb_ticket, "contract": _contract, "csv": _csv_rows,
                                "cases": _kb_cases, "prs": _prs, "security": _security, "links": _links}


# ── the model ──────────────────────────────────────────────────────────────────────────────────

def collect(key: str, sources: Optional[Dict[str, Callable]] = None) -> Dict:
    key = key.strip().upper()
    src = {**SOURCES, **(sources or {})}
    jira, kb = src["jira"](key) or {}, src["kb_ticket"](key) or {}
    contract = src["contract"](key)
    from core import test_obligations as to
    obs = to.obligations(contract) if contract else []
    rows = src["csv"](key) or []
    cases = src["cases"](key) or {}
    for r in rows:
        r["_covers"] = to.covers_ids(r.get("Covers"))
        r["_kb"] = cases.get(r.get("CaseID")) or {}
    return {"key": key, "generated": _dt.datetime.now().astimezone().isoformat(timespec="minutes"),
            "card": {"summary": jira.get("summary") or kb.get("summary") or "",
                     "status": jira.get("status") or kb.get("status") or "?",
                     "type": jira.get("issue_type") or kb.get("type") or "",
                     "text": jira.get("description") or kb.get("text") or "",
                     "from": "jira" if jira else ("kb" if kb else "none")},
            "contract": contract, "obligations": obs, "rows": rows,
            "matrix": matrix(obs, rows), "prs": src["prs"](key) or [],
            "security": src["security"](key) or {"findings": [], "rounds": []}, "links": src["links"]() or {}}


def matrix(obs, rows) -> List[Dict]:
    """One line per obligation: the rows that cite it and what that means.
    verdict = covered | failing | gap (an acceptance obligation no row proves) | unit | inherited."""
    out = []
    for ob in obs:
        hits = [r for r in rows if ob.id in r.get("_covers", [])]
        if ob.layer == "inherited":
            verdict = "inherited"
        elif hits:
            verdict = "failing" if any((r.get("_kb") or {}).get("status") == "FAIL" for r in hits) else "covered"
        elif ob.acceptance:
            verdict = "gap"
        else:
            verdict = "unit"
        out.append({"id": ob.id, "kind": ob.kind, "layer": ob.layer, "text": ob.text,
                    "cases": [r.get("CaseID") for r in hits], "verdict": verdict})
    return out


def summary(d: Dict) -> Dict:
    acc = [m for m in d["matrix"] if m["layer"] in ("acceptance", "both")]
    st = [((r.get("_kb") or {}).get("status") or "NOT RUN") for r in d["rows"]]
    return {"obligations": len(d["matrix"]), "acceptance": len(acc),
            "acceptance_covered": sum(1 for m in acc if m["cases"]),
            "unit": sum(1 for m in d["matrix"] if m["layer"] in ("unit", "both")),
            "rows": len(d["rows"]), "scripted": sum(1 for r in d["rows"] if (r.get("_kb") or {}).get("script")),
            "pass": st.count("PASS"), "fail": st.count("FAIL"), "not_run": st.count("NOT RUN"),
            "gaps": [m["id"] for m in d["matrix"] if m["verdict"] == "gap"],
            "last_run": max((r["_kb"].get("at") or "" for r in d["rows"] if r.get("_kb")), default="")}


# ── the page ───────────────────────────────────────────────────────────────────────────────────

_CSS = """
:root{--ground:#f4f6f5;--surface:#fff;--ink:#1b2320;--muted:#5b6862;--rule:#d8dfdb;--accent:#0e6b61;
--accent-soft:#e3f1ee;--pass:#1d7a3b;--pass-bg:#e6f4ea;--fail:#b42318;--fail-bg:#fdecea;--gap:#9a4a05;
--gap-bg:#fdf1e3;--neutral:#4a5760;--neutral-bg:#eef1f3;
--sans:"Segoe UI Variable Text","Segoe UI","Leelawadee UI","Noto Sans Thai",system-ui,sans-serif;
--mono:"Cascadia Mono","Cascadia Code",Consolas,"SFMono-Regular",monospace}
@media (prefers-color-scheme:dark){:root{--ground:#111614;--surface:#18201d;--ink:#e5ebe8;--muted:#9aa8a1;
--rule:#2c3632;--accent:#58c3b2;--accent-soft:#183531;--pass:#6fd08c;--pass-bg:#173323;--fail:#ff8a7a;
--fail-bg:#3a1c19;--gap:#f2b061;--gap-bg:#3a2a14;--neutral:#b4c0c7;--neutral-bg:#222b2f}}
*{box-sizing:border-box}
body{margin:0;background:var(--ground);color:var(--ink);font:15px/1.55 var(--sans)}
main{max-width:1180px;margin:0 auto;padding:32px 24px 64px;display:grid;gap:28px}
a{color:var(--accent)} a:focus-visible,summary:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.mono{font-family:var(--mono);font-size:.92em}
header{display:grid;gap:10px}
.eyebrow{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}
h1{margin:0;font-size:26px;line-height:1.25;text-wrap:balance}
h1 .key{font-family:var(--mono);color:var(--accent);margin-right:10px}
h2{margin:0 0 12px;font-size:17px}
.meta{display:flex;flex-wrap:wrap;gap:8px;align-items:center;color:var(--muted);font-size:13px}
.chip{display:inline-flex;align-items:center;gap:4px;padding:1px 9px;border-radius:999px;font-size:12px;
font-weight:600;white-space:nowrap;border:1px solid transparent}
.c-pass{color:var(--pass);background:var(--pass-bg)} .c-fail{color:var(--fail);background:var(--fail-bg)}
.c-gap{color:var(--gap);background:var(--gap-bg)} .c-neutral{color:var(--neutral);background:var(--neutral-bg)}
.c-accent{color:var(--accent);background:var(--accent-soft)}
.chain{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:0;background:var(--surface);
border:1px solid var(--rule);border-radius:10px;overflow:hidden}
.stage{padding:16px 18px;border-right:1px solid var(--rule);display:grid;gap:4px;align-content:start;position:relative}
.stage:last-child{border-right:0}
.stage .n{font-size:28px;font-weight:650;font-variant-numeric:tabular-nums;line-height:1.1}
.stage .lbl{font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
.stage .sub{font-size:13px;color:var(--muted)}
.stage.ok{box-shadow:inset 0 3px 0 var(--pass)} .stage.bad{box-shadow:inset 0 3px 0 var(--fail)}
.stage.warn{box-shadow:inset 0 3px 0 var(--gap)} .stage.info{box-shadow:inset 0 3px 0 var(--neutral)}
section{background:var(--surface);border:1px solid var(--rule);border-radius:10px;padding:20px}
.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:14px}
th{text-align:left;font-size:12px;letter-spacing:.05em;text-transform:uppercase;color:var(--muted);font-weight:600;
padding:8px 10px;border-bottom:1px solid var(--rule);white-space:nowrap}
td{padding:9px 10px;border-bottom:1px solid var(--rule);vertical-align:top}
tr:last-child td{border-bottom:0}
td.id{font-family:var(--mono);white-space:nowrap;font-weight:600}
.cases{display:flex;flex-wrap:wrap;gap:4px}
details.more{margin-top:14px} details.more>summary{cursor:pointer;color:var(--accent);font-weight:600;padding:6px 0}
details.case{border-bottom:1px solid var(--rule)} details.case:last-child{border-bottom:0}
details.case>summary{list-style:none;cursor:pointer;display:grid;grid-template-columns:72px 92px 1fr auto;gap:12px;
align-items:baseline;padding:10px 4px}
details.case>summary::-webkit-details-marker{display:none}
details.case[open]>summary{background:var(--accent-soft)}
.case-body{display:grid;grid-template-columns:150px 1fr;gap:6px 16px;padding:10px 4px 16px;font-size:14px}
.case-body dt{color:var(--muted);font-size:12px;letter-spacing:.04em;text-transform:uppercase;padding-top:2px}
.case-body dd{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}
.cardtext{white-space:pre-wrap;font-size:14px;max-height:360px;overflow:auto;margin:10px 0 0;padding:12px;
background:var(--ground);border-radius:8px}
.prs{display:grid;gap:6px;font-size:14px}
.note{color:var(--muted);font-size:13px}
footer{color:var(--muted);font-size:12px}
@media print{body{background:#fff}section,.chain{break-inside:avoid}details.case{break-inside:avoid}}
"""

_VERDICT = {"covered": ("c-pass", "ทดสอบแล้ว · covered"), "failing": ("c-fail", "เทสแดง · failing"),
            "gap": ("c-gap", "ยังไม่มีเทส · gap"), "unit": ("c-neutral", "unit test ใน PR แอป"),
            "inherited": ("c-neutral", "การ์ดเดิมพิสูจน์แล้ว · inherited")}
_LAYER = {"acceptance": "QA", "both": "QA + unit", "unit": "unit", "inherited": "inherited"}


def _e(x) -> str:
    return html.escape(str(x if x is not None else ""), quote=True)


def _local(ts) -> str:
    """'YYYY-MM-DD HH:MM' in this machine's time zone (the KB stores UTC: 05:11 read as the morning)."""
    if not ts:
        return ""
    try:
        t = _dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return (t.astimezone() if t.tzinfo else t).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(ts)[:16].replace("T", " ")


def _status_chip(st: Optional[str]) -> str:
    st = (st or "NOT RUN").upper()
    cls = {"PASS": "c-pass", "FAIL": "c-fail"}.get(st, "c-neutral")
    return f'<span class="chip {cls}">{_e(st)}</span>'


def render(d: Dict) -> str:
    s, key, card, links = summary(d), d["key"], d["card"], d.get("links") or {}
    jira_url = f"{links['jira']}/browse/{key}" if links.get("jira") else ""
    qa = links.get("qa")
    app = next((p["repo"] for p in d["prs"] if p["side"] == "app"), "")
    contract_url = f"https://github.com/{app}/blob/main/.olympus/contracts/{key}.md" if app else ""
    csv_url = f"https://github.com/{qa}/blob/main/test_designs/{key}.csv" if qa else ""

    def a(url, text):
        return f'<a href="{_e(url)}">{_e(text)}</a>' if url else _e(text)

    sec = d["security"]
    probes = sum(int(r.get("probes") or 0) for r in sec["rounds"])
    open_f = [f for f in sec["findings"] if f.get("status") not in ("closed", "false_positive")]
    res_cls = "bad" if s["fail"] else ("ok" if s["rows"] and s["pass"] == s["rows"] else "warn")
    stages = [
        ("info", "Jira card", _e(card["status"]), f'{a(jira_url, key)} · {_e(card["type"])}'),
        ("info" if d["contract"] else "warn", "Design contract", str(s["obligations"]),
         f'ข้อกำหนด (QA {s["acceptance"]} · unit {s["unit"]}) · {a(contract_url, "contract")}'),
        ("warn" if s["gaps"] else "ok", "Test design", str(s["rows"]),
         f'test cases · ครอบ QA {s["acceptance_covered"]}/{s["acceptance"]} · {a(csv_url, "CSV")}'),
        ("ok" if s["rows"] and s["scripted"] == s["rows"] else "warn", "Test scripts", str(s["scripted"]),
         "เขียนเป็นสคริปต์อัตโนมัติแล้ว"),
        (res_cls, "Latest result", f'{s["pass"]}/{s["rows"]}',
         f'ผ่าน · แดง {s["fail"]} · ยังไม่รัน {s["not_run"]}<br>{_e(_local(s["last_run"]))}'),
        ("bad" if open_f else ("ok" if sec["rounds"] else "info"), "Red team", str(len(sec["rounds"])),
         f'รอบโจมตี · {probes} probes · finding เปิดอยู่ {len(open_f)}'),
    ]
    chain = "".join(f'<div class="stage {c}"><span class="lbl">{l}</span><span class="n">{n}</span>'
                    f'<span class="sub">{sub}</span></div>' for c, l, n, sub in stages)

    def mrow(m):
        cls, label = _VERDICT[m["verdict"]]
        status = {r.get("CaseID"): (r.get("_kb") or {}).get("status") for r in d["rows"]}
        cases = "".join(
            f'<a class="chip {"c-fail" if status.get(c) == "FAIL" else "c-pass" if status.get(c) == "PASS" else "c-neutral"}"'
            f' href="#{_e(c)}">{_e(c)}</a>' for c in m["cases"])
        text = m["text"] if len(m["text"]) <= 260 else m["text"][:257] + "…"
        return (f'<tr><td class="id">{_e(m["id"])}</td><td title="{_e(m["text"])}">{_e(text)}</td>'
                f'<td><span class="chip c-accent">{_e(_LAYER.get(m["layer"], m["layer"]))}</span></td>'
                f'<td><div class="cases">{cases or "—"}</div></td><td><span class="chip {cls}">{label}</span></td></tr>')

    head = ('<div class="scroll"><table><thead><tr><th>ID</th><th>ข้อกำหนด · obligation</th><th>ชั้นที่พิสูจน์</th>'
            '<th>Test cases</th><th>สถานะ</th></tr></thead><tbody>')
    order = {"B": 0, "E": 1, "X": 2, "W": 3}
    qa_rows = sorted((m for m in d["matrix"] if m["layer"] in ("acceptance", "both")), key=lambda m: order.get(m["kind"], 9))
    other = [m for m in d["matrix"] if m["layer"] not in ("acceptance", "both")]
    if not d["matrix"]:
        rtm = "<p class='note'>ไม่มี design contract ให้ไล่ — ดูได้แค่ test case ด้านล่าง</p>"
    else:
        rtm = (head + "".join(mrow(m) for m in qa_rows) + "</tbody></table></div>"
               + (f'<details class="more"><summary>ข้อกำหนดที่พิสูจน์ด้วย unit test หรือการ์ดเดิม ({len(other)})</summary>'
                  + head + "".join(mrow(m) for m in other) + "</tbody></table></div></details>" if other else ""))

    cases_html = []
    for r in d["rows"]:
        kb = r.get("_kb") or {}
        script = kb.get("script")
        surl = (f"https://github.com/{qa}/blob/main/{script}" + (f"#L{kb['line']}" if kb.get("line") else "")) if qa and script else ""
        runs = kb.get("runs") or {}
        hist = " · ".join(f"{k} {v}" for k, v in sorted(runs.items())) or "—"
        fields = [("Covers", " ".join(r.get("_covers") or []) or "—"), ("Pre-requisites", r.get("PreRequisites")),
                  ("Steps", r.get("Steps")), ("Expected", r.get("ExpectedResult")),
                  ("Post-assertions", r.get("Post-Assertions")), ("Teardown", r.get("Teardown"))]
        body = "".join(f"<dt>{_e(k)}</dt><dd>{_e(v)}</dd>" for k, v in fields if v)
        body += (f'<dt>Test script</dt><dd>{a(surl, (script or "") + (":" + str(kb["line"]) if kb.get("line") else ""))}'
                 f'<br><span class="mono">{_e(kb.get("test"))}</span></dd>' if script else "<dt>Test script</dt><dd>—</dd>")
        body += (f'<dt>ผลรัน · runs</dt><dd>ล่าสุด {_e(_local(kb.get("at")))} '
                 f'<span class="mono">{_e(kb.get("run_id"))}</span> ({_e(kb.get("source"))}) · ทั้งหมด {_e(hist)}</dd>')
        cases_html.append(
            f'<details class="case" id="{_e(r.get("CaseID"))}"><summary><span class="mono">{_e(r.get("CaseID"))}</span>'
            f'<span class="chip c-neutral">{_e(r.get("TestType"))}</span><span>{_e(r.get("Description"))}</span>'
            f'{_status_chip(kb.get("status"))}</summary><dl class="case-body">{body}</dl></details>')

    prs = "".join(f'<div>{"🟣" if p["state"] == "MERGED" else "🟢" if p["state"] == "OPEN" else "⚪"} '
                  f'{a(p["url"], p["repo"].split("/")[-1] + " #" + str(p["number"]))} — {_e(p["title"])} '
                  f'<span class="note">{_e(p["merged"] or p["state"].lower())}'
                  f'{" · " + _e(", ".join(p["labels"])) if p["labels"] else ""}</span></div>' for p in d["prs"])
    finds = "".join(f'<div><span class="mono">{_e(f["id"])}</span> [{_e(f["severity"])}] {_e(f["title"])} — '
                    f'{_e(f["status"])}</div>' for f in sec["findings"])

    return f"""<!doctype html><html lang="th"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{_e(key)} — traceability</title>
<style>{_CSS}</style></head><body><main>
<header><span class="eyebrow">Requirement traceability · Jira → contract → test design → script → result</span>
<h1><span class="key">{_e(key)}</span>{_e(card["summary"])}</h1>
<div class="meta"><span class="chip c-accent">{_e(card["status"])}</span><span>{_e(card["type"])}</span>
{('<span>· ' + a(jira_url, "เปิดใน Jira") + '</span>') if jira_url else ''}
{('<span class="chip c-gap">ยังไม่มีเทส: ' + _e(", ".join(s["gaps"])) + '</span>') if s["gaps"] else ''}</div>
</header>
<div class="chain" role="list">{chain}</div>
<section><h2>Traceability matrix · ข้อกำหนดที่ QA ต้องพิสูจน์ ({len(qa_rows) if d["matrix"] else 0})</h2>{rtm}
<p class="note">QA = พิสูจน์บนระบบที่ deploy จริง (test case ด้านล่าง) · unit = นักพัฒนาพิสูจน์ใน PR ของแอป ·
inherited = การ์ดเดิมที่ ship แล้วพิสูจน์ไว้</p></section>
<section><h2>Test cases ({s["rows"]}) · คลิกเพื่อดูขั้นตอน สคริปต์ และผลรัน</h2>
{''.join(cases_html) or '<p class="note">ยังไม่มี test design บน QA main</p>'}</section>
<section><h2>Card · ข้อความบน Jira</h2><details><summary>แสดงรายละเอียดการ์ด</summary>
<div class="cardtext">{_e(card["text"]) or "—"}</div></details></section>
<section><h2>Pull requests</h2><div class="prs">{prs or '<p class="note">ไม่พบ PR</p>'}</div>
{('<h2 style="margin-top:18px">Security findings</h2><div class="prs">' + finds + '</div>') if finds else ''}</section>
<footer>สร้างจากข้อมูลจริงของ Olympus เมื่อ {_e(d["generated"])} · card from {_e(card["from"])} ·
<span class="mono">python -m tools.trace_card {_e(key)}</span></footer>
</main></body></html>"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("key")
    ap.add_argument("--out", help="where to write the page (default logs/trace/<KEY>.html)")
    ap.add_argument("--open", action="store_true", help="open it in the default browser")
    a = ap.parse_args(argv)
    d = collect(a.key)
    out = a.out or os.path.join(ROOT, "logs", "trace", f"{d['key']}.html")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(render(d))
    s = summary(d)
    print(f"{d['key']}: {s['obligations']} obligations (QA {s['acceptance_covered']}/{s['acceptance']} covered) · "
          f"{s['rows']} test cases · {s['pass']} pass / {s['fail']} fail / {s['not_run']} not run"
          + (f" · GAPS {', '.join(s['gaps'])}" if s["gaps"] else "") + f"\n→ {out}")
    if a.open:
        os.startfile(out) if hasattr(os, "startfile") else None
    return 0


if __name__ == "__main__":
    sys.exit(main())
