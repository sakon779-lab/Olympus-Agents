"""One card, end to end, on one page: Jira → design contract → test design → test script → result (OLY-64).

    python -m tools.trace_card <KEY> [--out PATH] [--open] [--evidence]
    python -m tools.trace_card --refresh [--max N]     # the KB sync round: rewrite stale pages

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


def _token_rows(key: str) -> List[Dict]:
    """What the card's rounds spent, per agent and model (agent_token_usage, the one ledger)."""
    try:
        from core.token_usage import _connect
        conn = _connect()
        try:
            with conn, conn.cursor() as cur:
                cur.execute("SELECT agent, model, count(*), COALESCE(sum(input_tokens),0), "
                            "COALESCE(sum(cached_input_tokens),0), COALESCE(sum(output_tokens),0), min(ts), max(ts) "
                            "FROM agent_token_usage WHERE issue_key = %s GROUP BY 1, 2 ORDER BY min(ts)", (key,))
                return [{"agent": a, "model": m, "calls": int(c), "input": int(i), "cached": int(ci),
                         "output": int(o), "first": f.isoformat() if f else "", "last": l.isoformat() if l else ""}
                        for a, m, c, i, ci, o, f, l in cur.fetchall()]
        finally:
            conn.close()
    except Exception:                                   # noqa: BLE001
        return []


def _rates() -> Dict[str, Dict]:
    """$ per 1M tokens per model, as the machine is configured (MODEL_RATES_JSON — the gateway's
    /token/breakdown uses the same). A model without a rate is shown in tokens only, never guessed."""
    try:
        from core.config import env_value
        return json.loads(env_value("MODEL_RATES_JSON") or "{}") or {}
    except Exception:                                   # noqa: BLE001
        return {}


_SHOT = re.compile(r"/([A-Z][A-Z0-9]*-\d+)-(TC-\d+)\.png$")


def _shots(key: str) -> Dict[str, str]:
    """CaseID → the approved screenshot (QA origin/main `baselines/<service>/<KEY>-<CaseID>.png`, the
    visual-regression baseline a person approved), as a data: URI so the page stays one file."""
    import base64
    ws = _qa_clone()
    if not os.path.isdir(os.path.join(ws, ".git")):
        return {}
    try:
        names = subprocess.run(["git", "-C", ws, "ls-tree", "-r", "--name-only", "origin/main", "baselines/"],
                               capture_output=True, timeout=60).stdout.decode("utf-8").splitlines()
        out = {}
        for n in names:
            m = _SHOT.search("/" + n)
            if not m or m.group(1) != key or len(out) >= 40:
                continue
            png = subprocess.run(["git", "-C", ws, "show", f"origin/main:{n}"], capture_output=True, timeout=60)
            if png.returncode == 0 and png.stdout[:4] == b"\x89PNG":
                out[m.group(2)] = "data:image/png;base64," + base64.b64encode(_trim(png.stdout)).decode("ascii")
        return out
    except Exception:                                   # noqa: BLE001
        return {}


def _trim(png: bytes, pad: int = 16) -> bytes:
    """Cut the empty page around what the screen shows (a 1280-wide page shot whose content sits in
    its top-left corner is unreadable as a thumbnail). The background is the corner pixel's colour;
    anything that fails returns the picture as it was."""
    try:
        import io as _io
        from PIL import Image, ImageChops
        im = Image.open(_io.BytesIO(png)).convert("RGB")
        bg = Image.new("RGB", im.size, im.getpixel((im.width - 1, im.height - 1)))
        box = ImageChops.difference(im, bg).convert("L").point(lambda v: 255 if v > 12 else 0).getbbox()
        if not box:
            return png
        box = (max(box[0] - pad, 0), max(box[1] - pad, 0), min(box[2] + pad, im.width), min(box[3] + pad, im.height))
        if (box[2] - box[0]) * (box[3] - box[1]) > 0.9 * im.width * im.height:
            return png
        buf = _io.BytesIO()
        im.crop(box).save(buf, "PNG", optimize=True)
        return buf.getvalue()
    except Exception:                                   # noqa: BLE001
        return png


_CASE = re.compile(r"\bTC-\d+\b")


def _body(raw: bytes, cap: int = 1500) -> str:
    text = raw.decode("utf-8", errors="replace")
    try:
        text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except ValueError:
        pass
    return text if len(text) <= cap else text[:cap] + "\n…"


def trace_calls(zip_path: str) -> List[Dict]:
    """The HTTP calls a Playwright trace recorded: method, path, status, request and response bodies.
    The MockServer's own control calls (/mockserver/…) are the test arming a stub, not the app."""
    import zipfile
    from urllib.parse import urlsplit
    calls = []
    with zipfile.ZipFile(zip_path) as z:
        names = set(z.namelist())

        def res(ref):
            ref = ref if (ref or "").startswith("resources/") else f"resources/{ref}"
            return z.read(ref) if ref in names else b""
        for n in sorted(x for x in names if x.endswith(".network")):
            for line in z.read(n).decode("utf-8", errors="replace").splitlines():
                try:
                    snap = json.loads(line).get("snapshot") or {}
                except ValueError:
                    continue
                rq, rs = snap.get("request") or {}, snap.get("response") or {}
                u = urlsplit(rq.get("url") or "")
                if not u.path or u.path.startswith("/mockserver"):
                    continue
                pd = rq.get("postData") or {}
                req = pd.get("text") or (res(pd["_file"]) if pd.get("_file") else b"")
                content = rs.get("content") or {}
                ref = content.get("_file") or content.get("_sha1")      # Playwright 1.64 writes _file
                resp = content.get("text") or (res(ref) if ref else b"")
                calls.append({"method": rq.get("method"), "path": u.path + (f"?{u.query}" if u.query else ""),
                              "status": rs.get("status"),
                              "req": _body(req.encode() if isinstance(req, str) else req) if req else "",
                              "resp": _body(resp.encode() if isinstance(resp, str) else resp) if resp else ""})
    return calls


def _report_tests(report: Dict) -> List[Dict]:
    out = []

    def walk(suite):
        for sp in suite.get("specs") or []:
            for t in sp.get("tests") or []:
                rs = (t.get("results") or [{}])[-1]
                trace = next((a.get("path") for a in rs.get("attachments") or [] if a.get("name") == "trace"), None)
                out.append({"title": sp.get("title") or "", "status": rs.get("status"),
                            "duration_ms": rs.get("duration"), "trace": trace})
        for s in suite.get("suites") or []:
            walk(s)
    for s in report.get("suites") or []:
        walk(s)
    return out


def _evidence(key: str, rows: List[Dict]) -> Dict:
    """Run the card's Playwright specs NOW against the deployed QA stack, with traces, in Olympus's
    own regression clone at origin/main, and keep what each test sent and got back. Nothing is
    written to the KB or to results/ (the json reporter goes to a temp folder)."""
    import shutil
    import tempfile
    specs = sorted({(r.get("_kb") or {}).get("script") for r in rows} - {None, ""})
    specs = [s for s in specs if re.search(r"\.(spec|test)\.[cm]?[jt]sx?$", s)]
    if not specs:
        return {"note": "ไม่มีสคริปต์ Playwright ของการ์ดนี้ให้รัน"}
    ws = _qa_clone()
    from core.tools.git_ops import fetch_origin
    if not fetch_origin(ws, "main"):
        return {"note": "git fetch ไม่สำเร็จ — ไม่ได้รัน"}
    dirty = subprocess.run(["git", "-C", ws, "status", "--porcelain", "--untracked-files=no"],
                           capture_output=True, timeout=60).stdout.strip()
    if dirty:
        return {"note": f"clone {ws} มีไฟล์ที่แก้ค้างอยู่ — ไม่แตะ ไม่ได้รัน"}
    subprocess.run(["git", "-C", ws, "checkout", "--quiet", "-B", "main", "origin/main"], capture_output=True, timeout=120)
    if not os.path.isdir(os.path.join(ws, "node_modules")):
        subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=ws, capture_output=True, timeout=900,
                       shell=os.name == "nt")
    sha = subprocess.run(["git", "-C", ws, "rev-parse", "--short", "HEAD"], capture_output=True).stdout.decode().strip()
    cases: Dict[str, Dict] = {}
    tmp = tempfile.mkdtemp(prefix="trace-evidence-")
    try:
        from core.environments import machine_use
        for spec in specs:
            d = os.path.dirname(os.path.join(ws, spec))
            while d.startswith(ws) and not any(os.path.isfile(os.path.join(d, f"playwright.config.{x}"))
                                               for x in ("ts", "js", "mjs")):
                d = os.path.dirname(d)
            if not d.startswith(ws):
                continue
            out = os.path.join(tmp, re.sub(r"\W", "_", spec))
            env = {**os.environ, "PLAYWRIGHT_JSON_OUTPUT_NAME": out + ".json"}
            with machine_use("trace-evidence"):
                subprocess.run(["npx", "playwright", "test", os.path.relpath(os.path.join(ws, spec), d), "--trace", "on",
                                "--reporter=json", "--output", out], cwd=d, env=env, capture_output=True, timeout=900,
                               shell=os.name == "nt")
            try:
                with open(out + ".json", encoding="utf-8") as f:
                    report = json.load(f)
            except (OSError, ValueError):
                continue
            for t in _report_tests(report):
                m = _CASE.search(t["title"])
                if not m:
                    continue
                calls = []
                if t["trace"] and os.path.isfile(t["trace"]):
                    try:
                        calls = trace_calls(t["trace"])[:8]
                    except Exception:                   # noqa: BLE001
                        calls = []
                cases[m.group(0)] = {"status": "PASS" if t["status"] in ("passed", "flaky") else "FAIL",
                                     "duration_ms": t["duration_ms"], "calls": calls}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"ran_at": _dt.datetime.now().astimezone().isoformat(timespec="minutes"), "commit": sha,
            "specs": specs, "cases": cases,
            "note": "" if cases else "รันแล้วแต่อ่านผลไม่ได้"}


SOURCES: Dict[str, Callable] = {"jira": _jira, "kb_ticket": _kb_ticket, "contract": _contract, "csv": _csv_rows,
                                "cases": _kb_cases, "prs": _prs, "security": _security, "links": _links,
                                "tokens": _token_rows, "rates": _rates, "shots": _shots, "evidence": _evidence}


def price(t: Dict, rates: Dict) -> Optional[float]:
    """USD for one ledger row at the configured rate; None = no rate (a2a.cards.price, the one formula)."""
    from a2a.cards import price as _price
    return _price(t.get("model"), t.get("input"), t.get("cached"), t.get("output"), rates)


# ── the model ──────────────────────────────────────────────────────────────────────────────────

def collect(key: str, sources: Optional[Dict[str, Callable]] = None, evidence: bool = False) -> Dict:
    """`evidence=True` also runs the card's specs now (see `_evidence`) — the page then shows what each
    test sent the deployed app and what came back."""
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
            "security": src["security"](key) or {"findings": [], "rounds": []}, "links": src["links"]() or {},
            "cost": cost(src["tokens"](key) or [], src["rates"]() or {}),
            "shots": src["shots"](key) or {},
            "evidence": (src["evidence"](key, rows) or {}) if evidence else {}}


_ROLE = {"Prometheus": "ออกแบบ design contract", "Themis": "ตรวจด่าน 1–3", "Athena": "ออกแบบ test case",
         "Hephaestus": "เขียนโค้ด + unit test", "Hermes": "deploy + smoke", "Artemis": "เขียน + รันเทส QA",
         "Ares": "red team โจมตี", "Aegis": "blue team", "Apollo": "ตอบคำถามจาก KB", "Iris": "ออกแบบหน้าจอ"}


def cost(tokens: List[Dict], rates: Dict) -> Dict:
    """Per agent: calls, tokens, the time its calls span, and USD where the model has a rate."""
    rows = []
    for t in tokens:
        rows.append({**t, "role": _ROLE.get(t["agent"], ""), "usd": price(t, rates)})
    priced = [r["usd"] for r in rows if r["usd"] is not None]
    first = min((r["first"] for r in rows if r.get("first")), default="")
    last = max((r["last"] for r in rows if r.get("last")), default="")
    span = None
    if first and last:
        try:
            span = (_dt.datetime.fromisoformat(last) - _dt.datetime.fromisoformat(first)).total_seconds()
        except ValueError:
            span = None
    return {"rows": rows, "usd": sum(priced) if priced else None,
            "unpriced": sorted({r["model"] for r in rows if r["usd"] is None}),
            "calls": sum(r["calls"] for r in rows), "tokens": sum(r["input"] + r["output"] for r in rows),
            "cached": sum(r["cached"] for r in rows), "first": first, "last": last, "span_s": span,
            "rates": {m: rates[m] for m in {r["model"] for r in rows} if m in rates}}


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
.shots{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:20px}
.shots figure{margin:0;display:grid;gap:6px} .shots figcaption{font-size:13px;color:var(--muted)}
.shot{max-width:100%;border:1px solid var(--rule);border-radius:8px;background:#fff}
.case-body .shot{max-width:420px}
.calls{display:grid;gap:10px}
.call{border:1px solid var(--rule);border-radius:8px;overflow:hidden}
.call>.line{display:flex;gap:10px;align-items:center;padding:6px 10px;background:var(--ground);font-family:var(--mono);font-size:13px}
.call pre{margin:0;padding:8px 10px;font:12.5px/1.45 var(--mono);white-space:pre-wrap;overflow-wrap:anywhere;
max-height:260px;overflow:auto;border-top:1px solid var(--rule)}
.call pre::before{display:block;color:var(--muted);font-family:var(--sans);font-size:11px;letter-spacing:.05em;
text-transform:uppercase;margin-bottom:2px}
.call pre.req::before{content:"request body"} .call pre.resp::before{content:"response"}
td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
tfoot td{font-weight:650;border-top:1px solid var(--rule)}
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


def _usd(x) -> str:
    return "—" if x is None else (f"${x:.2f}" if x >= 0.995 else f"${x:.3f}" if x >= 0.01 else f"${x:.4f}")


def _dur(sec) -> str:
    if sec is None:
        return "—"
    m = int(round(sec / 60))
    return f"{m // 60} ชม. {m % 60} นาที" if m >= 60 else f"{m} นาที"


def _tok(n) -> str:
    n = int(n or 0)
    return f"{n / 1e6:.2f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1e3 else str(n)


def _cost_html(co: Dict) -> str:
    if not co.get("rows"):
        return '<p class="note">ไม่มีบันทึก token ของการ์ดนี้</p>'
    body = "".join(
        f'<tr><td><b>{_e(r["agent"])}</b><br><span class="note">{_e(r["role"])}</span></td>'
        f'<td class="mono">{_e(r["model"])}</td><td class="num">{r["calls"]}</td>'
        f'<td class="num">{_tok(r["input"])}<br><span class="note">cache {_tok(r["cached"])}</span></td>'
        f'<td class="num">{_tok(r["output"])}</td><td class="num">{_e(_local(r["first"])[11:])}–{_e(_local(r["last"])[11:])}</td>'
        f'<td class="num">{_usd(r["usd"]) if r["usd"] is not None else "ไม่มีอัตรา"}</td></tr>' for r in co["rows"])
    rates = " · ".join(f'{_e(m)}: in ${v.get("in")} / cache ${v.get("cached_in", v.get("in"))} / out ${v.get("out")}'
                       for m, v in sorted(co["rates"].items()))
    return ('<div class="scroll"><table><thead><tr><th>Agent</th><th>Model</th><th>Calls</th><th>Input tokens</th>'
            '<th>Output</th><th>เวลา</th><th>USD</th></tr></thead><tbody>' + body + '</tbody>'
            f'<tfoot><tr><td>รวม</td><td></td><td class="num">{co["calls"]}</td><td class="num">{_tok(co["tokens"])}</td>'
            f'<td></td><td class="num">{_dur(co["span_s"])}</td><td class="num">{_usd(co["usd"])}</td></tr></tfoot></table></div>'
            f'<p class="note">คิดจากอัตราที่ตั้งไว้ในเครื่อง (MODEL_RATES_JSON, $ ต่อ 1M token){": " + rates if rates else ""}'
            + (f' · ไม่มีอัตราของ {_e(", ".join(co["unpriced"]))} จึงไม่รวมในยอด USD' if co["unpriced"] else "")
            + ' · cache = input ที่ provider เก็บไว้แล้ว คิดราคาถูกกว่ามาก</p>')


def _status_chip(st: Optional[str]) -> str:
    st = (st or "NOT RUN").upper()
    cls = {"PASS": "c-pass", "FAIL": "c-fail"}.get(st, "c-neutral")
    return f'<span class="chip {cls}">{_e(st)}</span>'


def _shots_html(d: Dict) -> str:
    shots = d.get("shots") or {}
    if not shots:
        return ""
    desc = {r.get("CaseID"): r.get("Description") for r in d["rows"]}
    figs = "".join(f'<figure><a href="#{_e(c)}"><img class="shot" alt="{_e(c)}" src="{u}"></a>'
                   f'<figcaption><span class="mono">{_e(c)}</span> {_e(desc.get(c, ""))}</figcaption></figure>'
                   for c, u in sorted(shots.items()))
    return (f'<section><h2>หน้าจอที่ส่งมอบ · screenshots ({len(shots)})</h2>'
            '<p class="note">ภาพจากเทสจริงที่คนอนุมัติเป็น baseline ของ visual regression — '
            'ทุกรอบเทสถ่ายใหม่แล้วเทียบกับภาพนี้</p>' + f'<div class="shots">{figs}</div></section>')


def _evidence_head(evd: Dict) -> str:
    if not evd:
        return ""
    if not evd.get("cases"):
        return f'<p class="note">รันสด: {_e(evd.get("note") or "ไม่มีผล")}</p>'
    st = [v["status"] for v in evd["cases"].values()]
    return (f'<p class="note">รันสดกับระบบ QA ที่ deploy อยู่ เมื่อ {_e(_local(evd.get("ran_at")))} '
            f'(QA repo <span class="mono">{_e(evd.get("commit"))}</span>): '
            f'<span class="chip {"c-pass" if "FAIL" not in st else "c-fail"}">ผ่าน {st.count("PASS")}/{len(st)}</span>'
            ' — เปิด test case เพื่อดู request ที่ยิงและ response ที่ได้กลับมา</p>')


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
    co = d.get("cost") or {}
    if co.get("rows"):
        stages.append(("info", "ค่าใช้จ่าย LLM", _usd(co["usd"]) if co["usd"] is not None else f'{co["tokens"] / 1e6:.1f}M',
                       f'{co["calls"]} calls · agent ทำงาน {_dur(co["span_s"])}'
                       + (" · บางโมเดลไม่มีอัตรา" if co["unpriced"] else "")))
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

    shots = d.get("shots") or {}
    evd = d.get("evidence") or {}
    ev_cases = evd.get("cases") or {}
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
        shot = shots.get(r.get("CaseID"))
        if shot:
            body += f'<dt>หน้าจอ · screenshot</dt><dd><img class="shot" alt="{_e(r.get("CaseID"))}" src="{shot}"></dd>'
        ev = ev_cases.get(r.get("CaseID"))
        if ev:
            calls = "".join(
                f'<div class="call"><div class="line"><span>{_e(x["method"])} {_e(x["path"])}</span>'
                f'<span class="chip {"c-pass" if (x["status"] or 0) < 400 else "c-gap"}">{_e(x["status"])}</span></div>'
                + (f'<pre class="req">{_e(x["req"])}</pre>' if x["req"] else "")
                + (f'<pre class="resp">{_e(x["resp"])}</pre>' if x["resp"] else "") + "</div>"
                for x in ev["calls"]) or '<span class="note">เทสนี้ไม่ได้ยิง HTTP (ตรวจที่ฐานข้อมูล)</span>'
            body += (f'<dt>ยิงจริง · live run</dt><dd>{_status_chip(ev["status"])} '
                     f'<span class="note">{_e(ev.get("duration_ms"))} ms · {_e(_local(evd.get("ran_at")))}</span>'
                     f'<div class="calls" style="margin-top:8px">{calls}</div></dd>')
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
<header><span class="eyebrow"><a href="/cards">← การ์ดทั้งหมด</a> · Requirement traceability · Jira → contract → test design → script → result</span>
<h1><span class="key">{_e(key)}</span>{_e(card["summary"])}</h1>
<div class="meta"><span class="chip c-accent">{_e(card["status"])}</span><span>{_e(card["type"])}</span>
{('<span>· ' + a(jira_url, "เปิดใน Jira") + '</span>') if jira_url else ''}
{('<span class="chip c-gap">ยังไม่มีเทส: ' + _e(", ".join(s["gaps"])) + '</span>') if s["gaps"] else ''}</div>
</header>
<div class="chain" role="list">{chain}</div>
<section><h2>Traceability matrix · ข้อกำหนดที่ QA ต้องพิสูจน์ ({len(qa_rows) if d["matrix"] else 0})</h2>{rtm}
<p class="note">QA = พิสูจน์บนระบบที่ deploy จริง (test case ด้านล่าง) · unit = นักพัฒนาพิสูจน์ใน PR ของแอป ·
inherited = การ์ดเดิมที่ ship แล้วพิสูจน์ไว้</p></section>
{_shots_html(d)}
<section><h2>Test cases ({s["rows"]}) · คลิกเพื่อดูขั้นตอน สคริปต์ และผลรัน</h2>{_evidence_head(evd)}
{''.join(cases_html) or '<p class="note">ยังไม่มี test design บน QA main</p>'}</section>
<section><h2>Card · ข้อความบน Jira</h2><details><summary>แสดงรายละเอียดการ์ด</summary>
<div class="cardtext">{_e(card["text"]) or "—"}</div></details></section>
<section><h2>Pull requests</h2><div class="prs">{prs or '<p class="note">ไม่พบ PR</p>'}</div>
{('<h2 style="margin-top:18px">Security findings</h2><div class="prs">' + finds + '</div>') if finds else ''}</section>
<section><h2>ค่าใช้จ่ายของการ์ดนี้ · ต่อ agent</h2>{_cost_html(co)}</section>
<footer>สร้างจากข้อมูลจริงของ Olympus เมื่อ {_e(d["generated"])} · card from {_e(card["from"])} ·
<span class="mono">python -m tools.trace_card {_e(key)}</span></footer>
</main></body></html>"""


def _page_path(key: str) -> str:
    return os.path.join(ROOT, "logs", "trace", f"{key}.html")


def _when(ts) -> Optional[_dt.datetime]:
    """An ISO time from Postgres (aware) or Neo4j (often naive, stored as UTC) → aware."""
    if not ts:
        return None
    try:
        t = _dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00")[:32])
    except ValueError:
        try:
            t = _dt.datetime.fromisoformat(str(ts)[:19])
        except ValueError:
            return None
    return t if t.tzinfo else t.replace(tzinfo=_dt.timezone.utc)


def stale(cards: List[Dict], mtime_of: Callable[[str], Optional[float]]) -> List[str]:
    """Cards whose page is missing, or older than the card's newest activity (a test run, an LLM
    call). Newest activity first — the order the list already has."""
    out = []
    for c in cards:
        m = mtime_of(c["key"])
        last = _when(c.get("last"))
        if m is None or (last and last > _dt.datetime.fromtimestamp(m, _dt.timezone.utc)):
            out.append(c["key"])
    return out


def refresh(limit: int) -> int:
    """Rewrite the trace pages that are stale (`stale`), at most `limit` per call — the KB sync round
    calls this every round, so a backlog drains over a few rounds. Never runs tests (--evidence is a
    person's command: it drives the QA stack)."""
    from a2a import cards as C
    from core.config import env_value
    from core.token_usage import _connect
    from core.tools.neo4j_ops import get_neo4j_driver
    retired = [p for p in (env_value("KB_RETIRED_PROJECTS") or "").split(",") if p.strip()]
    pg = _connect()
    try:
        with get_neo4j_driver().session() as session:
            cards = C.load(pg, session, _rates(), retired)
    finally:
        pg.close()
    todo = stale(cards, lambda k: os.path.getmtime(_page_path(k)) if os.path.isfile(_page_path(k)) else None)
    done, failed = [], []
    for key in todo[:limit]:
        try:
            d = collect(key)
            os.makedirs(os.path.dirname(_page_path(key)), exist_ok=True)
            with open(_page_path(key), "w", encoding="utf-8") as f:
                f.write(render(d))
            done.append(key)
        except Exception as e:                          # noqa: BLE001
            failed.append(f"{key}: {str(e)[:80]}")
    print(f"trace pages: {len(cards)} cards · {len(todo)} stale · rewrote {len(done)}"
          + (f" ({', '.join(done)})" if done else "") + (f" · {len(todo) - len(done) - len(failed)} left for the next round"
                                                          if len(todo) > limit else "")
          + (f" · FAILED {failed}" if failed else ""))
    return 1 if failed and not done else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("key", nargs="?")
    ap.add_argument("--refresh", action="store_true",
                    help="rewrite every stale page (missing, or older than the card's newest activity)")
    ap.add_argument("--max", type=int, default=int(os.getenv("TRACE_REFRESH_MAX", "15")),
                    help="pages per --refresh (default 15)")
    ap.add_argument("--out", help="where to write the page (default logs/trace/<KEY>.html)")
    ap.add_argument("--open", action="store_true", help="open it in the default browser")
    ap.add_argument("--evidence", action="store_true",
                    help="run the card's Playwright specs now against QA and show each request/response")
    a = ap.parse_args(argv)
    if a.refresh:
        return refresh(a.max)
    if not a.key:
        ap.error("a card key, or --refresh")
    d = collect(a.key, evidence=a.evidence)
    out = a.out or _page_path(d["key"])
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
