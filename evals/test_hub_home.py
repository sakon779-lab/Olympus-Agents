"""No-LLM gate: the home page (OLY-66) — what waits for a person, what is in flight, the numbers.

**Why (31 Dec 2026).** The gateway's pages were laid out by data source (events, tokens, Grafana),
not by the question a person brings, and nothing anywhere listed what was waiting for a person —
though every piece of it was already recorded: PRs labelled needs-human-review / ai-merged /
review-problem, chains a spent quota paused, unacknowledged daemon incidents, findings held for a
person, cards gate 0 refused. This eval feeds each record in, on fixtures, and checks it comes out
as an item; that an item is never made up from a record that does not say so; that the in-flight
table reads its stage from the card's newest chain event and its blocker from a record; and that
the gateway answers /home/data with no store reachable.

    python evals/test_hub_home.py
"""
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from a2a import hub  # noqa: E402

FAILS = []


def check(name, ok, detail=""):
    print(("  ✅ " if ok else "  ❌ ") + name + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


def write(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


root = tempfile.mkdtemp()
os.environ.pop("CHAIN_STATE_DIR", None)

print("1. waiting for a person: one item per record that says a person is needed")
write(root, "logs/chain/paused.json", json.dumps({"ONODE-7": {"key": "ONODE-7", "agent": "Prometheus",
                                                             "paused_at": 1798700000.0}}))
write(root, "logs/daemon_incidents.jsonl", "\n".join(json.dumps(r) for r in [
    {"at": "2026-12-30T01:00:00", "daemon": "jenkins_controller", "what": "unreachable", "action": "started Docker"},
    {"at": "2026-12-20T01:00:00", "daemon": "kb_sync", "what": "down", "acked": "2026-12-21T00:00:00"}]))
write(root, "logs/security/findings.jsonl", "\n".join(json.dumps(r) for r in [
    {"id": "SEC-ONODE-5-1", "issue_key": "ONODE-5", "status": "refuted", "title": "header reflected"},
    {"id": "SEC-ONODE-5-2", "issue_key": "ONODE-5", "status": "open", "triage": {"verdict": "unclear"}, "title": "x"},
    {"id": "SEC-ONODE-5-3", "issue_key": "ONODE-5", "status": "open", "triage": {"verdict": "confirmed"}, "title": "y"},
    {"id": "SEC-ONODE-5-4", "issue_key": "ONODE-5", "status": "closed", "title": "z"},
    {"id": "SEC-SOB2-1-1", "issue_key": "SOB2-1", "status": "refuted", "title": "retired"}]))
write(root, "logs/gates/verdicts.jsonl", "\n".join(json.dumps(r) for r in [
    {"issue_key": "ONODE-8", "project": "ONODE", "gate": "gate0", "verdict": "REJECT", "blocking": True,
     "reasons": ["no Done-when"], "decided_at": 100.0},
    {"issue_key": "ONODE-9", "project": "ONODE", "gate": "gate0", "verdict": "REJECT", "blocking": True,
     "reasons": ["no Done-when"], "decided_at": 100.0},
    {"issue_key": "ONODE-9", "project": "ONODE", "gate": "gate1", "verdict": "APPROVE", "blocking": True, "decided_at": 200.0},
    {"issue_key": "ONODE-10", "project": "ONODE", "gate": "gate0", "verdict": "REJECT", "blocking": False,
     "reasons": ["advisory"], "decided_at": 100.0},
    {"issue_key": "ONODE-11", "project": "ONODE", "gate": "gate3", "engine": "llm", "check": "judge", "verdict": "REJECT",
     "blocking": True, "reasons": ["diff misses X"], "decided_at": 300.0}]))
items = hub.local_items(root, retired=["SOB2"])
kinds = sorted(i["kind"] for i in items)
check("a paused chain is an item, its agent named with its role", any(
    i["kind"] == "paused" and i["card"] == "ONODE-7" and "Prometheus (ออกแบบระบบ)" in i["detail"] for i in items), str(items))
check("an unacknowledged incident is an item; an acknowledged one is not",
      kinds.count("incident") == 1 and any("jenkins_controller" in i["title"] for i in items))
fids = sorted(i["title"].split("— ")[-1] for i in items if i["kind"] == "finding")
check("a refuted finding and an open one triaged unclear wait for a person; confirmed, closed and retired do not",
      fids == ["SEC-ONODE-5-1", "SEC-ONODE-5-2"], str(fids))
g0 = sorted(i["card"] for i in items if i["kind"] == "gate0")
check("gate 0's refusal waits only while it is the card's newest verdict and it blocked", g0 == ["ONODE-8"], str(g0))
check("each item names the command a person runs", all(i["cmd"] for i in items if i["kind"] != "pr-review"))
check("every item has somewhere to go: a button with a label (31 Dec: the queue item had none)",
      all(i["href"] and i["label"] for i in items), str([(i["kind"], i["href"]) for i in items if not i["href"]]))
os.environ["JIRA_URL"] = "https://example.atlassian.net/"
j = {i["kind"]: i for i in hub.local_items(root, retired=["SOB2"])}
check("a card's item links the card on the board; gate 0's button opens it there (the refusal is a comment)",
      j["gate0"]["jira"] == "https://example.atlassian.net/browse/ONODE-8" and j["gate0"]["href"] == j["gate0"]["jira"])
os.environ.pop("JIRA_URL")
check("no JIRA_URL = no Jira link, never a broken one", all(not i["jira"] for i in hub.local_items(root, retired=["SOB2"])))
check("nothing from an empty folder", hub.local_items(tempfile.mkdtemp()) == [])

print("2. PRs from the host's GitHub snapshot")
snap = {"at": "2026-12-31T10:00:00+07:00", "prs": [
    {"repo": "o/node", "number": 116, "state": "OPEN", "labels": ["needs-human-review"], "card": "ONODE-104",
     "title": "Feat(ONODE-104): registry", "url": "https://github.com/o/node/pull/116"},
    {"repo": "o/node", "number": 115, "state": "MERGED", "labels": ["needs-human-review"], "card": "ONODE-102", "title": "merged"},
    {"repo": "o/node", "number": 119, "state": "MERGED", "labels": ["ai-merged"], "card": "ONODE-107", "mergedAt": "2026-12-30T05:00:00Z"},
    {"repo": "o/qa", "number": 378, "state": "MERGED", "labels": ["ai-merged", "review-problem"], "card": "ONODE-106",
     "mergedAt": "2026-12-29T05:00:00Z"},
    {"repo": "o/sob", "number": 1, "state": "OPEN", "labels": ["needs-human-review"], "card": "SOB2-3", "title": "retired"}]}
gi = hub.github_items(snap, retired=["SOB2"])
check("an OPEN needs-human-review PR is an item with its link; a merged one is not",
      [i["card"] for i in gi if i["kind"] == "pr-review"] == ["ONODE-104"]
      and gi[0]["href"] == "https://github.com/o/node/pull/116")
q = [i for i in gi if i["kind"] == "pr-queue"]
check("ai-merged PRs are ONE queue item that counts them, across projects",
      len(q) == 1 and q[0]["count"] == 2 and "2 ใบ" in q[0]["title"] and q[0]["project"] == "")
check("the queue opens the review queue page and links every PR in it, newest first",
      q[0]["href"] == hub.review_queue_url() and q[0]["label"] == "เปิดคิวรีวิว"
      and [l["text"].split(" ")[0] for l in q[0]["links"]] == ["node#119", "qa#378"])
check("review-problem is its own item", [i["card"] for i in gi if i["kind"] == "pr-problem"] == ["ONODE-106"])
check("a retired project's PR is not shown", all(i["card"] != "SOB2-3" for i in gi))
check("no snapshot = no PR items, no error", hub.github_items(None) == [])

print("3. the host writes the snapshot with gh; a failing repo is named, never fatal")
calls = []


def fake_run(cmd, **kw):
    calls.append(cmd)
    repo, label = cmd[cmd.index("-R") + 1], cmd[cmd.index("--label") + 1]
    if repo.endswith("/broken"):
        return subprocess.CompletedProcess(cmd, 1, "", "HTTP 404")
    out = [] if label != "ai-merged" else [{"number": 5, "title": "Fix(ONODE-3): x", "url": "u", "state": "MERGED",
                                            "headRefName": "feature/ONODE-3-hephaestus", "labels": [{"name": "ai-merged"}]}]
    return subprocess.CompletedProcess(cmd, 0, json.dumps(out), "")


real_repos = hub._repos
hub._repos = lambda: ["o/node", "o/broken"]
try:
    s = hub.write_github_snapshot(root, run=fake_run)
finally:
    hub._repos = real_repos
check("every repo × label asked; open-only for needs-human-review",
      len(calls) == 6 and all(c[c.index("--state") + 1] == ("open" if c[c.index("--label") + 1] == "needs-human-review" else "all")
                              for c in calls))
check("the card key comes from the title, labels flattened", s["prs"][0]["card"] == "ONODE-3" and s["prs"][0]["labels"] == ["ai-merged"])
check("a failing repo is named in errors", len(s["errors"]) == 3 and all("o/broken" in e for e in s["errors"]), str(s["errors"]))
check("written where the gateway reads it", hub.github_snapshot(root)["prs"][0]["number"] == 5)

print("4. in flight: stage from the newest chain event, blocker from a record, Done cards out")
now = dt.datetime(2026, 12, 31, 12, 0, 0)
ev = lambda t, k, ts, st="handled": {"type": t, "payload": {"issue_key": k}, "ts": ts, "status": st}  # noqa: E731
events = [ev("design.requested", "ONODE-20", "2026-12-31 08:00:00"), ev("design.ready", "ONODE-20", "2026-12-31 11:30:00"),
          ev("code.merged", "ONODE-21", "2026-12-31 11:00:00"), ev("tests.failed", "ONODE-22", "2026-12-31 10:00:00"),
          ev("testcsv.approved", "ONODE-23", "2026-12-30 20:00:00"), ev("tests.passed", "ONODE-24", "2026-12-31 11:50:00"),
          ev("code.approved", "OLY-5", "2026-12-31 11:00:00"), ev("code.approved", "ONODE-25", "2026-12-31 11:00:00"),
          ev("design.requested", "ONODE-26", "2026-12-20 10:00:00"), ev("design.requested", "ONODE-27", "2026-12-31 11:59:00"),
          ev("memory.note", "ONODE-28", "2026-12-31 11:00:00")]
items = [{"card": "ONODE-27", "title": "Chain หยุดเพราะเงินหมด"}]
rows = {r["key"]: r for r in hub.in_flight(events, {"ONODE-24": "Done"}, items, now,
                                            gate3={"ONODE": "auto", "OLY": "advisory"})}
check("the newest event decides the stage", rows["ONODE-20"]["stage_name"] == "ตรวจ"
      and "Themis (ผู้ตรวจด่าน)" in rows["ONODE-20"]["doing"] and rows["ONODE-20"]["age_s"] == 1800)
check("code.merged = deploy", rows["ONODE-21"]["stage"] == 3)
check("a red QA run blocks", rows["ONODE-22"]["blocked"] == ["เทส QA แดง — รอแก้"])
check("silence past the threshold is stalled, never a made-up blocker",
      rows["ONODE-23"]["stalled"] and not rows["ONODE-23"]["blocked"])
check("a Done card is not in flight", "ONODE-24" not in rows)
check("approved but not merged blocks only where gate 3 does not merge by itself",
      rows["OLY-5"]["blocked"] == ["ผ่านด่าน 3 แล้ว — รอคน merge"] and rows["ONODE-25"]["blocked"] == [])
check("events older than the window and unknown event types are ignored", "ONODE-26" not in rows and "ONODE-28" not in rows)
check("a waiting item for the card is its blocker", rows["ONODE-27"]["blocked"] == ["Chain หยุดเพราะเงินหมด"])
q_rows = {r["key"]: r for r in hub.in_flight(events, {"ONODE-24": "Done"},
                                              [{"card": "ONODE-21", "kind": "pr-queue", "title": "PR ที่ AI merge แล้ว 5 ใบ"},
                                               {"card": "ONODE-21", "kind": "pr-problem", "title": "PR มีปัญหา"}], now)}
check("the ai-merged queue and a reviewed problem hold no card back (1 Jan: ONODE-110 read 'blocked' while deploying)",
      q_rows["ONODE-21"]["blocked"] == [], q_rows["ONODE-21"])
order = [r["key"] for r in hub.in_flight(events, {"ONODE-24": "Done"}, items, now, gate3={"ONODE": "auto", "OLY": "advisory"})]
check("blocked cards first, then stalled", order.index("ONODE-22") < order.index("ONODE-23") < order.index("ONODE-21"), str(order))

print("5. numbers")
cards = [{"key": "ONODE-1", "project": "ONODE", "status": "Done", "usd": 0.2, "cases": 3, "pass": 3, "fail": 0},
         {"key": "ONODE-2", "project": "ONODE", "status": "In Progress", "usd": 0.4, "cases": 2, "pass": 1, "fail": 1},
         {"key": "ONODE-3", "project": "ONODE", "status": "Done", "usd": None, "cases": 0},
         {"key": "OLY-1", "project": "OLY", "status": "Done", "usd": 9.0}]
h = hub.headline(cards, "ONODE")
check("delivered, cost per PRICED card, test totals — one project only", h["cards"] == 3 and h["done"] == 2
      and abs(h["per_card"] - 0.3) < 1e-9 and h["cases"] == 5 and h["fail"] == 1, str(h))
price = lambda m, i, c, o, r: None if m == "x" else 1.0  # noqa: E731
cb = hub.cost_by_agent([("Artemis", "m", 1, 0, 1, 10), ("Artemis", "x", 1, 0, 1, 5), ("Hermes", "m", 1, 0, 1, 1)], {}, price)
check("cost by agent: the role travels, an unpriced model is named", cb[0]["agent"] == "Artemis" and cb[0]["role"] == "รันเทส"
      and cb[0]["calls"] == 15 and cb[0]["unpriced"] == ["x"] and cb[0]["usd"] == 1.0)
rj = hub.recent_rejects(root, "ONODE")
check("the dev panel reads the newest blocking refusals", rj and rj[0]["card"] == "ONODE-11" and rj[0]["reasons"] == ["diff misses X"])
check("every agent the chain runs has a role in brackets", all(a in hub.ROLE_NAMES for a in
      ("Prometheus", "Themis", "Athena", "Hephaestus", "Hermes", "Artemis", "Ares", "Aegis", "Apollo", "Iris")))

print("6. the gateway answers /home/data with no store reachable, and the page reads it")
from fastapi.testclient import TestClient  # noqa: E402

import a2a.gateway as g  # noqa: E402

real = (g._state_roots, g._pg, g._load_cards, g._kb_projects)
g._state_roots = lambda: (root,)
g._pg = lambda: (_ for _ in ()).throw(RuntimeError("no postgres here"))
g._load_cards = lambda: ([{"key": "ONODE-1", "project": "ONODE", "status": "Done", "usd": 0.2, "summary": "buy", "last": "x"}], [])
g._kb_projects = lambda: ({"ONODE": 3, "MVPIT": 96}, None)
try:
    d = TestClient(g.app).get("/home/data?project=onode").json()
    mv = TestClient(g.app).get("/home/data?project=MVPIT").json()
finally:
    g._state_roots, g._pg, g._load_cards, g._kb_projects = real
check("the picker lists every project the KB holds, not only the chain's (MVPIT was missing)",
      d["projects"] == ["MVPIT", "ONODE"] and mv["kb_cards"] == 96 and mv["headline"]["cards"] == 0, (d["projects"], mv.get("kb_cards")))
check("main-now is per project: no run on record is empty, a row keeps its counts",
      hub.project_run(None) == {} and hub.project_run(("r1", 9, 8, 1, "2027-01-02 10:00:00+07"))
      == {"run_id": "r1", "total": 9, "passed": 8, "failed": 1, "started_at": "2027-01-02 10:00:00"})
from a2a import cards as _cards_mod  # noqa: E402
check("kb_projects counts Jira keys, leaves out retired projects and the KB's own rows",
      _cards_mod.kb_projects(["MVPIT-1", "MVPIT-2", "SOB2-4", "ONODE-7-DESIGN", "WM-3"], ["SOB2"]) == {"MVPIT": 2, "WM": 1})
check("answers, names what it could not read", d.get("project") == "ONODE" and any("postgres" in e for e in d.get("errors", [])), str(d)[:300])
check("waiting items include the files' records and the snapshot's PR", {"paused", "incident", "finding", "gate0", "pr-queue"}
      <= {i["kind"] for i in d.get("waiting", [])}, str([i["kind"] for i in d.get("waiting", [])]))
check("delivered cards and headline come through", d["delivered"][0]["key"] == "ONODE-1" and d["headline"]["done"] == 1)
html = open(os.path.join(os.path.dirname(g.__file__), "home.html"), encoding="utf-8").read()
check("the page fetches /home/data and writes text, never HTML from data", "/home/data" in html and "innerHTML" not in html)
check("every role has a view", all(f"['{r}'," in html for r in ("all", "exec", "po", "qa", "dev", "ops", "sec", "new")))

print()
if FAILS:
    print(f"❌ {len(FAILS)} failed: {FAILS}")
    sys.exit(1)
print("✅ all passed")
