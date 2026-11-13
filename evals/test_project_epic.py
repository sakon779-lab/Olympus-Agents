# -*- coding: utf-8 -*-
"""A project's KB starts from its epic (user, 12 Nov 2026).

Found that day: ONODE had no epic, so its 782 CodeNodes BELONGED_TO the Story cards that merged
them (up to 21 each) — the exact-match pass, which reads an epic's CHILDREN, read Design subtasks
instead of cards, and the semantic mapper guessed for everything else, offered any card with the
right key prefix. OLY had its epic but 17 of its 46 cards hung outside it.

  1. core.project_epic.code_epic: declared → the single KB epic → None (with a reason), never a card
  2. the merge autosync and the registered-code sync bind to that epic, or bind nothing
  3. a card an agent creates (Aegis's fix card) goes under the epic of the card it is like
  4. validate_epic_key refuses a ticket that is not an Epic           (Neo4j)
  5. the semantic mapper is offered the epic's own cards only         (Neo4j, read-only, live data)
  6. the drift check names code bound to a non-epic and cards outside their epic

Run: python evals/test_project_epic.py
"""
import io
import os
import sys
from contextlib import redirect_stderr

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:400])


print("== 1. code_epic ==")
import core.project_epic as pe  # noqa: E402

KB = {}
orig_kb = pe._kb_epics
pe._kb_epics = lambda prefix: KB.get(prefix, [])
try:
    KB["ZZA"] = ["ZZA-1"]
    check("the project's single epic in the KB", pe.code_epic("ZZA") == "ZZA-1")
    check("…and no problem is reported", pe.epic_problem("ZZA") == "")
    KB["ZZB"] = ["ZZB-1", "ZZB-9"]
    check("several epics and no declaration → None", pe.code_epic("ZZB") is None)
    check("…the reason names the setting to declare", "CODESYNC_EPIC_ZZB" in pe.epic_problem("ZZB"),
          pe.epic_problem("ZZB"))
    os.environ["CODESYNC_EPIC_ZZB"] = "zzb-9"
    check("a declaration wins (upper-cased)", pe.code_epic("ZZB") == "ZZB-9")
    os.environ.pop("CODESYNC_EPIC_ZZB")
    check("no epic → None", pe.code_epic("ZZC") is None)
    check("…the reason says to create the epic, never to bind a card",
          "no Epic" in pe.epic_problem("ZZC") and "never bound to a card" in pe.epic_problem("ZZC"),
          pe.epic_problem("ZZC"))

    def boom(prefix):
        raise RuntimeError("neo4j down")
    pe._kb_epics = boom
    check("no graph → None, never a guess", pe.code_epic("ZZA") is None)
    pe._kb_epics = lambda prefix: KB.get(prefix, [])

    print("\n== 2. the syncs bind to the epic or to nothing ==")
    import a2a.choreography as ch  # noqa: E402
    os.environ["DEV_REPO_URL_ZZA"] = "https://github.com/example/zz-a.git"
    os.environ["DEV_REPO_URL_ZZC"] = "https://github.com/example/zz-c.git"
    try:
        t = ch._codesync_target("ZZA-17")
        check("a merged card's code goes to the project's epic, not to the card",
              t is not None and t[1] == "ZZA-1", t)
        t = ch._codesync_target("ZZC-4")
        check("a project with no epic → no epic (never ZZC-4)", t is not None and t[1] is None, t)
        started = []
        orig_thread = ch.threading.Thread
        ch.threading.Thread = lambda *a, **k: started.append(k) or type("T", (), {"start": lambda self: None})()
        err = io.StringIO()
        try:
            with redirect_stderr(err):
                out = ch.on_code_merged_autosync({"payload": {"issue_key": "ZZC-4"}})
        finally:
            ch.threading.Thread = orig_thread
        check("…and the autosync starts nothing", out == [] and not started, (out, started))
        check("…and says why", "no Epic" in err.getvalue(), err.getvalue())
    finally:
        os.environ.pop("DEV_REPO_URL_ZZA", None)
        os.environ.pop("DEV_REPO_URL_ZZC", None)
    src = open(os.path.join(ROOT, "tools", "sync_registered_code.py"), encoding="utf-8").read()
    check("the registered-code sync asks code_epic", "code_epic(prefix)" in src)
    check("…and no longer binds to the newest design", "ENDS WITH '-DESIGN'" not in src)
finally:
    pe._kb_epics = orig_kb

print("\n== 3. a created card goes under the epic of the card it is like ==")
import core.tools.jira_ops as jo  # noqa: E402

calls = []


def fake_api(method, url, payload=None):
    calls.append((method, url, payload))
    if method == "GET":
        return 200, {"fields": {"issuetype": {"id": "10181", "subtask": False},
                                "parent": {"key": "ZZA-1"}}}
    if url.endswith("/issue"):
        return 201, {"key": "ZZA-30"}
    return 201, {}


orig_api = jo._jira_api
jo._jira_api = fake_api
try:
    out = jo.create_issue_like("ZZA-12", "fix it", "body", ["security"])
    create = next(p for m, u, p in calls if m == "POST" and u.endswith("/issue"))
    check("the new card carries the like card's epic as parent",
          create["fields"].get("parent") == {"key": "ZZA-1"}, create["fields"])
    check("…and is still created and linked", out.get("key") == "ZZA-30" and any("issueLink" in u for _m, u, _p in calls))
    calls.clear()
    jo._jira_api = lambda m, u, p=None: (calls.append((m, u, p)) or
                                         ((200, {"fields": {"issuetype": {"id": "1", "subtask": False}}})
                                          if m == "GET" else (201, {"key": "ZZA-31"})))
    jo.create_issue_like("ZZA-12", "fix it", "body")
    create = next(p for m, u, p in calls if m == "POST" and u.endswith("/issue"))
    check("a like card with no parent → no parent invented", "parent" not in create["fields"])
finally:
    jo._jira_api = orig_api

print("\n== 3b. put_cards_under_epic: which cards move ==")
from tools.put_cards_under_epic import plan  # noqa: E402


def iss(key, name, subtask=False, parent=None, level=0):
    f = {"issuetype": {"name": name, "subtask": subtask, "hierarchyLevel": level}}
    if parent:
        f["parent"] = {"key": parent}
    return {"key": key, "fields": f}


got = plan([iss("ZZ-1", "Epic", level=1), iss("ZZ-2", "Story"), iss("ZZ-3", "Story", parent="ZZ-1"),
            iss("ZZ-4", "Subtask", subtask=True, parent="ZZ-2"), iss("ZZ-5", "Bug")])
check("an orphan is a card with no parent; epics and subtasks are never moved",
      got == {"epics": ["ZZ-1"], "orphans": ["ZZ-2", "ZZ-5"]}, got)

print("\n== 4-5. graph checks (Neo4j) ==")
try:
    from core.tools.neo4j_ops import get_neo4j_driver
    driver = get_neo4j_driver()
    with driver.session() as s:
        s.run("RETURN 1")
except Exception as e:  # noqa: BLE001
    print(f"  SKIP Neo4j unreachable ({e})")
    driver = None

if driver:
    from tools.sync_code_pipeline import find_candidate_tickets, validate_epic_key
    try:
        with driver.session() as s:
            s.run("MERGE (t:Ticket {id: 'ZZPE-1'}) SET t.type = 'Epic'")
            s.run("MERGE (t:Ticket {id: 'ZZPE-2'}) SET t.type = 'Story'")
        check("an Epic is accepted", validate_epic_key("ZZPE-1") == "ZZPE-1")
        from tools.put_cards_under_epic import rebind_code
        with driver.session() as s:
            s.run("MERGE (c:CodeNode {node_id: 'ZZPE::f'}) SET c.name = 'zz_f' "
                  "WITH c MATCH (t:Ticket {id: 'ZZPE-2'}) MERGE (c)-[:BELONGS_TO]->(t)")
            s.run("MERGE (t:Ticket {id: 'ZZPE-3'}) SET t.type = 'Story' WITH t "
                  "MATCH (c:CodeNode {node_id: 'ZZPE::f'}) MERGE (c)-[:BELONGS_TO]->(t)")
            n = rebind_code(s, "ZZPE", "ZZPE-1")
            got = sorted(r["t"] for r in s.run("MATCH (:CodeNode {node_id: 'ZZPE::f'})-[:BELONGS_TO]->(t) "
                                               "RETURN t.id AS t"))
            s.run("MATCH (c:CodeNode {node_id: 'ZZPE::f'}) DETACH DELETE c")
        check("code bound to cards is re-bound to the epic alone", n == 1 and got == ["ZZPE-1"], (n, got))
        try:
            validate_epic_key("ZZPE-2")
            check("a Story is refused as an epic", False)
        except ValueError as e:
            check("a Story is refused as an epic", "not an Epic" in str(e), e)
    finally:
        with driver.session() as s:
            s.run("MATCH (t:Ticket) WHERE t.id STARTS WITH 'ZZPE-' DETACH DELETE t")
        with driver.session() as s:
            rec = s.run("MATCH (c:CodeNode)-[:BELONGS_TO]->(:Ticket {id: 'OLY-1'}) "
                        "WHERE c.embedding IS NOT NULL RETURN c.embedding AS e LIMIT 1").single()
            if rec is None:
                print("  SKIP no OLY code with a vector")
            else:
                cands = find_candidate_tickets(s, rec["e"], top_k=4, epic_key="OLY-1")
                kids = {r["id"] for r in s.run("MATCH (t:Ticket)-[:HAS_PARENT*1..2]->(:Ticket {id: 'OLY-1'}) "
                                               "RETURN t.id AS id")}
                check("the mapper is offered the epic's own cards only",
                      cands and all(c["ticket_id"] in kids for c in cands), cands)
                check("…one row per card", len({c['ticket_id'] for c in cands}) == len(cands))
    driver.close()

print("\n== 5b. the AI mapper never links a generic name by meaning ==")
from core.tools.neo4j_ops import semantic_linkable  # noqa: E402

check("plain words are not linked by meaning (main/update/setup/read/page)",
      not any(semantic_linkable(n, "function") for n in ("main", "update", "setup", "read", "page", "Done")))
check("an imports block is not linked by meaning", not semantic_linkable("Foo.tsx imports", "imports"))
check("specific names still are",
      all(semantic_linkable(n, t) for n, t in (("tvstand_verdict", "function"), ("NO_PRICE_TH", "constant"),
                                               ("H2HPage", "function"), ("GET", "function"),
                                               ("Voting Window", "doc_section"))))
src = open(os.path.join(ROOT, "tools", "sync_code_pipeline.py"), encoding="utf-8").read()
check("the mapper filters its nodes with semantic_linkable", "semantic_linkable(r[\"name\"]" in src)

print("\n== 5c. a name's ambiguity is counted over the whole epic ==")
from core.tools.neo4j_ops import match_code_identifiers  # noqa: E402
one = [{"node_id": "f::main", "name": "main"}]
text = "run `main` once"
check("alone, a name written as code links", match_code_identifiers(text, one) == ["f::main"])
check("…but not when the epic defines it 35 times (the subset a sync holds is not the scope)",
      match_code_identifiers(text, one, ["main"] * 35) == [])
src = open(os.path.join(ROOT, "tools", "sync_code_pipeline.py"), encoding="utf-8").read()
check("the exact-match pass hands the matcher the epic's names",
      "match_code_identifiers(text, nodes, scope_names)" in src)

print("\n== 5d. a retired project stays out of the KB ==")
os.environ["KB_RETIRED_PROJECTS"] = "zzr, ZZS"
try:
    check("retired projects are read from the setting, upper-cased", pe.retired_projects() == {"ZZR", "ZZS"})
    check("…a card key of one is retired", pe.is_retired("ZZR-12") and not pe.is_retired("ZZA-1"))
    import a2a.choreography as ch2  # noqa: E402
    os.environ["DEV_REPO_URL_ZZR"] = "https://github.com/example/zz-r.git"
    check("a retired project's merges sync no code", ch2._codesync_target("ZZR-3") is None)
    os.environ.pop("DEV_REPO_URL_ZZR")
    import core.tools.jira_ops as jo2  # noqa: E402
    seen = {}

    class _R:
        status_code = 200
        text = ""

        def json(self):
            return {"issues": [], "isLast": True}
    orig_get = jo2.requests.get
    jo2.requests.get = lambda url, params=None, **k: seen.update(params or {}) or _R()
    try:
        jo2.get_recently_updated_issues(2)
    finally:
        jo2.requests.get = orig_get
    check("the Jira sweep leaves retired projects out", "project NOT IN (ZZR, ZZS)" in seen.get("jql", ""),
          seen.get("jql"))
finally:
    os.environ.pop("KB_RETIRED_PROJECTS")

print("\n== 6. the drift check ==")
src = open(os.path.join(ROOT, "tools", "check_kb_coverage.py"), encoding="utf-8").read()
check("code bound to a non-epic is a gap", '"code bound to a non-epic"' in src)
check("a card outside its epic is a gap", '"card outside its epic"' in src)
import tools.check_kb_coverage as kc  # noqa: E402
check("both gaps carry their own fix, not the embedding hint",
      all("put_cards_under_epic" in kc._FIX.get(w, "") for w in ("code bound to a non-epic", "card outside its epic")))
src = open(os.path.join(ROOT, "tools", "sync_code_pipeline.py"), encoding="utf-8").read()
check("every link records where it came from",
      "SET r.source = 'exact'" in src and "'semantic')" in src)

print()
if FAILURES:
    print(f"FAILED {len(FAILURES)}: {FAILURES}")
    sys.exit(1)
print("ALL PASS")
