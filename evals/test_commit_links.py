# -*- coding: utf-8 -*-
"""Code → card links from git history (core/commit_links.py, 12 Nov 2026).

The user remembered commit messages telling which card a change belonged to; the KB had never read
them (the merge autosync bound code to the merged card as BELONGS_TO, every file of the window,
never removed — up to 21 cards per node). Now `git blame` on the code as it stands credits each
line to the card its commit's subject declares. Real git, a temp repo, no Neo4j.

Run: python evals/test_commit_links.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

import core.commit_links as cl  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print("        " + str(detail)[:400])


print("== 1. which keys a subject declares ==")
for subject, want in [
    ("Design(ONODE-53): UI mockup", ["ONODE-53"]),
    ("ONODE-53: fix /web/buy success card", ["ONODE-53"]),
    ("Fix(kb): exact-match links identifiers (SCRUM-45)", ["SCRUM-45"]),
    ("Feat(hephaestus): break the loop that killed two SCRUM-37 rounds (SCRUM-64)", ["SCRUM-64"]),
    ("Fix: two cards at once (OLY-3, OLY-4)", ["OLY-3", "OLY-4"]),
    ("- update artemis for work SCRUM-30", ["SCRUM-30"]),
    ("Merge pull request #74 from x/feature/ONODE-53-hephaestus", []),
    ("Docs: nothing to see", []),
]:
    check(f"{subject[:60]!r} → {want}", cl.subject_keys(subject) == want, cl.subject_keys(subject))

print("\n== 2. blame credits the card that wrote the lines ==")
tmp = tempfile.mkdtemp(prefix="olympus_commit_links_")


def git(*args):
    return subprocess.run(["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, check=True).stdout


def write(rel, text):
    p = os.path.join(tmp, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return p


def commit(msg):
    git("add", "-A")
    git("commit", "-q", "-m", msg)


try:
    git("init", "-q")
    body = "".join(f"    x{i} = {i}\n" for i in range(9))
    a = write("a.py", "def f():\n" + body)                                      # f = lines 1..10
    commit("Feat(ZZK-2): add f")
    write("a.py", "def f():\n" + body.replace("x0 = 0", "x0 = 0  # typo"))
    commit("Fix: a typo")                                                       # no key: nobody
    write("a.py", "def f():\n" + body.replace("x0 = 0", "x0 = 0  # typo").replace("x4 = 4", "x4 = 44")
          .replace("x5 = 5", "x5 = 55"))
    commit("ZZK-3: touch two lines")                                            # 2 of 10: too little
    write("a.py", open(a, encoding="utf-8").read() + "def h():\n    return 1\n")
    commit("Fix(core): work for a card that moved (OLD-9)")                     # OLD-9 → ZZK-6
    b = write("b.py", "def f():\n" + body)
    commit("ZZK-5: copy f into b")                                              # a copy is ZZK-5's
    for i in range(4):
        write(f"bulk/m{i}.py", f"def g{i}():\n    return {i}\n    # x\n")
    commit("Chore(ZZK-4): bulk reformat")                                       # 4 files > cap 3
    git("checkout", "-q", "-b", "side")
    write("c.py", "def k():\n    return 'k'\n    # side\n")
    commit("ZZK-2: k on a branch")
    git("checkout", "-q", "-")
    git("merge", "-q", "--no-ff", "side", "-m", "Merge branch side (ZZK-4)")    # merge credits nobody

    nodes = [
        {"node_id": "a::f", "file_path": a, "lineno": 1, "end_lineno": 10, "type": "function"},
        {"node_id": "a::h", "file_path": a, "lineno": 11, "end_lineno": 12, "type": "function"},
        {"node_id": "a::mod", "file_path": a, "lineno": 1, "end_lineno": 12, "type": "module"},
        {"node_id": "b::f", "file_path": b, "lineno": 1, "end_lineno": 10, "type": "function"},
        {"node_id": "m0::g0", "file_path": os.path.join(tmp, "bulk", "m0.py"), "lineno": 1, "end_lineno": 3,
         "type": "function"},
        {"node_id": "c::k", "file_path": os.path.join(tmp, "c.py"), "lineno": 1, "end_lineno": 3, "type": "function"},
    ]
    asked = []

    def jira(key):
        asked.append(key)
        return {"OLD-9": "ZZK-6"}.get(key)

    cache = os.path.join(tmp, "moves.json")
    resolve = cl.KeyResolver({"ZZK-2", "ZZK-3", "ZZK-4", "ZZK-5", "ZZK-6"}, jira_lookup=jira, cache_path=cache)
    orig_cap = cl.MAX_COMMIT_FILES
    cl.MAX_COMMIT_FILES = 3
    try:
        got = cl.cards_for_nodes(nodes, resolve)
    finally:
        cl.MAX_COMMIT_FILES = orig_cap
    resolve.save()
    stats = got.pop(None)
    check("the card that wrote f is credited", got.get("a::f", {}).get("ZZK-2") == 7, got.get("a::f"))  # 10 lines − 1 typo − 2 ZZK-3
    check("…a 2-of-10-line touch-up is not implementing it", "ZZK-3" not in got.get("a::f", {}), got.get("a::f"))
    check("…a commit with no key credits nobody", set(got.get("a::f", {})) == {"ZZK-2"}, got.get("a::f"))
    check("a moved card's old key resolves through Jira to its new key", got.get("a::h") == {"ZZK-6": 2},
          got.get("a::h"))
    check("…asked once, then remembered", asked.count("OLD-9") == 1 and os.path.exists(cache))
    check("a module node is nobody's", "a::mod" not in got)
    check("a copy into another file is the copying card's work (no -C)", got.get("b::f") == {"ZZK-5": 10},
          got.get("b::f"))
    check("a bulk commit (more files than the cap) credits nobody",
          "m0::g0" not in got and stats["skipped_bulk"] >= 1, (got.get("m0::g0"), stats))
    check("a branch's lines keep their own commit, never the merge's subject", got.get("c::k") == {"ZZK-2": 3},
          got.get("c::k"))
    again = cl.KeyResolver(set(), jira_lookup=lambda k: asked.append(k) or None, cache_path=cache)
    check("…the cache survives a new run", again.cache.get("OLD-9") == "ZZK-6")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\n== 3. wiring ==")
src = open(os.path.join(ROOT, "tools", "sync_code_pipeline.py"), encoding="utf-8").read()
mapper = src[src.index("def run_auto_mapper"):src.index("unmapped_nodes = get_unmapped_code_nodes")]
check("the pipeline runs the commit pass after exact and before the AI", "run_commit_pass(" in mapper)
undis = src[src.index("def drop_undiscriminating_links"):src.index("# ========================= MAIN PIPELINE")]
check("the 'same answer for every copy' prune touches AI links only",
      undis.count("coalesce(r.source, 'semantic') = 'semantic'") == 2, undis[-600:])
csrc = open(os.path.join(ROOT, "core", "commit_links.py"), encoding="utf-8").read()
check("an exact edge stays exact when history agrees",
      "CASE WHEN e.source = 'exact' THEN 'exact' ELSE 'commit' END" in csrc)
check("an AI guess on a node that now has evidence is dropped",
      "x.source IN ['exact', 'commit']" in csrc)

print("\n== 4. an agent's commit names its card ==")
from core.tools.git_ops import with_card_key  # noqa: E402
check("a keyless subject gets the round's key", with_card_key("fix the buy page", "ONODE-53") == "ONODE-53: fix the buy page")
check("…the body is left alone", with_card_key("fix\n\nwhy", "ONODE-53") == "ONODE-53: fix\n\nwhy")
check("a subject that already names it is unchanged",
      with_card_key("Fix(ONODE-53): render the alert", "ONODE-53") == "Fix(ONODE-53): render the alert")
check("a subject naming ANOTHER card still gets the round's (the round's card did the work)",
      cl.subject_keys(with_card_key("ONODE-12: amend TC-018", "ONODE-29")) == ["ONODE-29"])
check("no key known → unchanged", with_card_key("tidy", "") == "tidy")

print("\n== 5. an answer says where each link came from, evidence first ==")
from core.tools.neo4j_ops import format_links  # noqa: E402
got = format_links([{"id": "OLY-25", "src": "semantic"}, {"id": "OLY-30", "src": "commit"},
                    {"id": "OLY-30", "src": "semantic"}, {"id": "OLY-28", "src": "exact"}, {"id": None}])
check("exact, then commit, then the AI's guess - each labelled, a card listed once at its best",
      got == "OLY-28 (the card names it), OLY-30 (its commits wrote it), OLY-25 (AI guess, unverified)", got)
nsrc = open(os.path.join(ROOT, "core", "tools", "neo4j_ops.py"), encoding="utf-8").read()
check("search and trace both read the source off the edge",
      nsrc.count("collect(DISTINCT {id: t.id, src: coalesce(ri.source, 'semantic')})") == 2)

asrc = open(os.path.join(ROOT, "tools", "audit_implements.py"), encoding="utf-8").read()
check("the link audit never re-judges a commit edge as an AI guess (label / prune)",
      "coalesce(r.source, '') <> 'commit'" in asrc)

print()
if FAILURES:
    print(f"FAILED {len(FAILURES)}: {FAILURES}")
    sys.exit(1)
print("ALL PASS")
