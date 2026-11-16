# -*- coding: utf-8 -*-
"""A code sync asks each question ONCE (16 Nov 2026).

The daemon syncs every file touched inside its lookback on every round. A file sync summarised
EVERY node of the file with an LLM call whatever had changed, and the card matcher asked again
about every unlinked node whose path merely ended with the file's basename — a "none of these"
answer left no trace. A day of commits to Olympus's largest files put the code step over the
round's 1800 s limit: six rounds failed in a row and nothing else in the round ran.

What must hold, with the LLM and the embedder counted (no network; the local Neo4j is needed and
its absence is reported as a SKIP, never as a pass):

  1. carry_unchanged: same source → the stored summary, vector and chunks stand; changed source,
     a failed summary, or no stored node → summarised as before.
  2. ingest of a carried node embeds nothing and keeps its chunks; its line numbers follow.
  3. the matcher reads THIS file (not every file with its basename), remembers a "no", asks again
     when the summary or the cards offered change, and does not remember a failed call.

    python evals/test_code_sync_asks_once.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.utils import force_utf8_output  # noqa: E402

force_utf8_output()

from neo4j import GraphDatabase  # noqa: E402

from core.config import settings  # noqa: E402
import tools.sync_code_pipeline as scp  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name + (f"  — {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


# ── pure: the fingerprint and the path spellings ─────────────────────────────
print("== the question's fingerprint ==")
C1 = [{"ticket_id": "ZZEVAL-2", "summary": "a"}, {"ticket_id": "ZZEVAL-3", "summary": "b"}]
check("same summary + same cards (any order) = the same question",
      scp.question_print("does x", C1) == scp.question_print("does x ", list(reversed(C1))))
check("a changed summary is a new question",
      scp.question_print("does x", C1) != scp.question_print("does y", C1))
check("a card never offered before is a new question",
      scp.question_print("does x", C1) != scp.question_print("does x", C1 + [{"ticket_id": "ZZEVAL-4"}]))
sp = scp._file_spellings("D:\\ws\\repo\\agents/athena/agent.py")
check("a file's path is matched whole, in the spelling the ingester stores",
      "D:\\ws\\repo\\agents\\athena\\agent.py" in sp and all("athena" in x for x in sp), sp)

print("== the matcher tells 'no' from 'no answer' ==")
_orig_llm = scp.query_qwen_with_retry
scp.query_qwen_with_retry = lambda *a, **k: '{"matched_tickets": [], "reason": "generic plumbing"}'
check("an answered 'none of these' is an empty list", scp.ask_llm_to_match("f", "s", C1) == [])
scp.query_qwen_with_retry = lambda *a, **k: "Error: 429 quota"
check("the LLM's failure string is no verdict (None), not a 'no'", scp.ask_llm_to_match("f", "s", C1) is None)
scp.query_qwen_with_retry = lambda *a, **k: "I think it could be either"
check("a reply with no JSON is no verdict", scp.ask_llm_to_match("f", "s", C1) is None)
scp.query_qwen_with_retry = _orig_llm

# ── graph tier ───────────────────────────────────────────────────────────────
print("== graph tier (Neo4j) ==")
try:
    driver = GraphDatabase.driver(settings.NEO4J_URI, auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))
    with driver.session() as s:
        s.run("RETURN 1")
except Exception as e:  # noqa: BLE001
    print(f"  SKIP Neo4j unreachable ({e}) — graph-tier checks NOT run")
    driver = None

EPIC = "ZZEVAL-71"
FILE_A = "\\zzeval_once\\athena\\agent.py"
FILE_B = "\\zzeval_once\\themis\\agent.py"      # the same basename, another file


def node(name, code, file_path=FILE_A, summary="", lineno=1, **extra):
    d = {"type": "function", "name": name, "file_path": file_path, "epic_key": EPIC,
         "parent_class": "", "docstring": "", "code_snippet": code, "ai_summary": summary,
         "calls": [], "lineno": lineno, "end_lineno": lineno + 2}
    d.update(extra)
    return d


def cleanup(s):
    s.run("MATCH (c:CodeNode) WHERE c.node_id STARTS WITH '\\\\zzeval_once\\\\' "
          "OPTIONAL MATCH (c)-[:HAS_CHUNK]->(ch) DETACH DELETE ch, c")
    s.run("MATCH (t:Ticket) WHERE t.id STARTS WITH 'ZZEVAL-7' DETACH DELETE t")


if driver:
    EMBEDS, SUMMARIES, ASKS = [], [], []
    _orig_embed, _orig_sum = scp.get_text_embedding, scp.summarize_code_node

    def fake_embed(text):
        EMBEDS.append(text)
        return [0.001] * 1024

    def fake_summary(n):
        SUMMARIES.append(n["name"])
        return f"summary of {n['name']} v{len(SUMMARIES)}"

    scp.get_text_embedding = fake_embed
    scp.summarize_code_node = fake_summary
    try:
        with driver.session() as s:
            cleanup(s)

        print("== 1. first sync: every node is summarised (nothing stored yet) ==")
        first = [node("keep_me", "def keep_me():\n    return 1\n"),
                 node("edit_me", "def edit_me():\n    return 2\n", lineno=5),
                 node("broken_fn", "def broken_fn():\n    return 3\n", lineno=9)]
        check("nothing to carry on a first sync", scp.carry_unchanged(first) == 0)
        done = scp.process_extracted_nodes(first)
        check("…so all three are summarised", SUMMARIES == ["keep_me", "edit_me", "broken_fn"], SUMMARIES)
        scp.ingest_code_to_graph(done)
        with driver.session() as s:
            # the summariser's failure text, as it is stored when the LLM call fails
            s.run("MATCH (c:CodeNode {node_id: $id}) SET c.ai_summary = 'Failed to generate summary.'",
                  id=FILE_A + "::broken_fn")
        embeds_first = len(EMBEDS)
        check("…and embedded (summary + chunks)", embeds_first >= 6, embeds_first)

        print("== 2. the file is synced again with ONE function edited ==")
        SUMMARIES.clear()
        EMBEDS.clear()
        again = [node("keep_me", "def keep_me():\r\n    return 1\r\n", lineno=4),   # moved down, CRLF checkout
                 node("edit_me", "def edit_me():\n    return 22\n", lineno=8),
                 node("broken_fn", "def broken_fn():\n    return 3\n", lineno=12),
                 node("brand_new", "def brand_new():\n    return 4\n", lineno=16)]
        carried = scp.carry_unchanged(again)
        check("only the untouched node is carried", carried == 1 and again[0].get("_embedding")
              and again[0]["ai_summary"].startswith("summary of keep_me"), carried)
        check("…the edited one is not", not again[1].get("ai_summary"))
        check("…a stored summary that is the summariser's failure is not carried", not again[2].get("ai_summary"))
        check("…a node the graph has never seen is not", not again[3].get("ai_summary"))
        done = scp.process_extracted_nodes(again)
        check("the LLM summarises the three that need it and not the unchanged one",
              sorted(SUMMARIES) == ["brand_new", "broken_fn", "edit_me"], SUMMARIES)
        scp.ingest_code_to_graph(done)
        check("the unchanged node is not embedded again (summary nor chunks)",
              not any("keep_me" in t for t in EMBEDS), [t[:40] for t in EMBEDS])
        with driver.session() as s:
            row = s.run("MATCH (c:CodeNode {node_id: $id}) RETURN c.lineno AS l, c.ai_summary AS su, "
                        "COUNT { (c)-[:HAS_CHUNK]->(:CodeChunk) } AS ch", id=FILE_A + "::keep_me").single()
        check("…its line numbers follow the file", row["l"] == 4, row["l"])
        check("…its summary and its chunks stand", row["su"].startswith("summary of keep_me") and row["ch"] >= 1,
              dict(row))

        print("== 3. the matcher: this file only, a 'no' is remembered ==")
        scp.ingest_code_to_graph([node("other_agent_fn", "def other_agent_fn():\n    return 9\n",
                                       file_path=FILE_B, summary="summary of the other agent's function")])
        CANDS = {"now": [{"ticket_id": "ZZEVAL-72", "summary": "a card"}, {"ticket_id": "ZZEVAL-73", "summary": "b"}]}
        _orig_find, _orig_ask = scp.find_candidate_tickets, scp.ask_llm_to_match
        ANSWER = {"now": []}

        def fake_ask(name, summary, candidates, file_path=""):
            ASKS.append(name)
            return ANSWER["now"]

        scp.find_candidate_tickets = lambda session, emb, top_k=5, epic_key="": CANDS["now"]
        scp.ask_llm_to_match = fake_ask
        import core.commit_links as _cl
        _orig_commit = _cl.run_commit_pass
        _cl.run_commit_pass = lambda *a, **k: 0          # no git history for a made-up file
        try:
            scp.run_auto_mapper(EPIC, FILE_A)
            check("the matcher is asked about THIS file's nodes — not the other agent.py's",
                  sorted(ASKS) == ["brand_new", "broken_fn", "edit_me", "keep_me"], ASKS)
            ASKS.clear()
            scp.run_auto_mapper(EPIC, FILE_A)
            check("a second sync asks nothing: every 'no' was remembered", ASKS == [], ASKS)

            CANDS["now"] = CANDS["now"] + [{"ticket_id": "ZZEVAL-74", "summary": "a NEW card"}]
            scp.run_auto_mapper(EPIC, FILE_A)
            check("a card never offered before re-opens the question for every node", len(ASKS) == 4, ASKS)
            ASKS.clear()

            with driver.session() as s:
                s.run("MATCH (c:CodeNode {node_id: $id}) SET c.ai_summary = 'it now does something else'",
                      id=FILE_A + "::edit_me")
            scp.run_auto_mapper(EPIC, FILE_A)
            check("a changed summary re-opens the question for that node alone", ASKS == ["edit_me"], ASKS)
            ASKS.clear()

            # a failed call is not a verdict: asked again next time
            with driver.session() as s:
                s.run("MATCH (c:CodeNode {node_id: $id}) SET c.ai_summary = 'changed once more'",
                      id=FILE_A + "::edit_me")
            ANSWER["now"] = None
            scp.run_auto_mapper(EPIC, FILE_A)
            scp.run_auto_mapper(EPIC, FILE_A)
            check("a call that failed is not remembered — the node is asked again", ASKS == ["edit_me", "edit_me"], ASKS)
            ASKS.clear()

            # the whole-epic mapper (no file) still reaches the other file
            ANSWER["now"] = []
            scp.run_auto_mapper(EPIC)
            check("without a file the mapper reads the whole epic (the other agent.py too)",
                  "other_agent_fn" in ASKS, ASKS)
        finally:
            scp.find_candidate_tickets, scp.ask_llm_to_match = _orig_find, _orig_ask
            _cl.run_commit_pass = _orig_commit
    finally:
        scp.get_text_embedding, scp.summarize_code_node = _orig_embed, _orig_sum
        with driver.session() as s:
            cleanup(s)
        driver.close()

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
