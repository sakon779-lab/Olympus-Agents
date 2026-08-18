"""No-LLM checks for SCRUM-42: graph consult tools scope by epic_key.

The DecoLens graph shares Neo4j with PLRS — an unscoped search for a generic name drags code
from every project into the answer. Plants the same function name under two ZZEVAL epics and
verifies: scoped trace sees only its epic, unscoped trace sees both but labels every row,
and search_code_graph's epic filter holds (fake unit-vector embeddings, no Ollama needed).

    python evals/test_epic_scoping.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from neo4j import GraphDatabase  # noqa: E402

from core.config import settings  # noqa: E402
from core.tools.neo4j_ops import search_code_graph, trace_code_impact  # noqa: E402

FAILURES = []


def check(name, condition):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)


EPIC_A, EPIC_B = "ZZEVAL-1", "ZZEVAL-10"
NAME = "zz_shared_checkout"


def plant(session, dim):
    for epic, suffix in ((EPIC_A, "a"), (EPIC_B, "b")):
        node_id = f"/zzeval/{suffix}/mod.py::{NAME}"
        session.run("""
            MERGE (e:Ticket {id: $epic})
            MERGE (c:CodeNode {node_id: $node_id})
            SET c.name = $name, c.type = 'function', c.file_path = $fp,
                c.ai_summary = 'shared-name probe', c.code_snippet = 'def ...'
            MERGE (c)-[:BELONGS_TO]->(e)
            """, epic=epic, node_id=node_id, name=NAME, fp=f"/zzeval/{suffix}/mod.py")
        if dim:
            # unit vector คนละแกนต่อ epic — คล้ายกับ query vector แกน 0 เท่ากันทั้งคู่พอให้ติด index
            emb = [0.0] * dim
            emb[0] = 1.0
            session.run("""
                MATCH (c:CodeNode {node_id: $node_id})
                MERGE (ch:CodeChunk {chunk_id: $chunk_id})
                SET ch.text = 'probe chunk ' + $name, ch.embedding = $emb
                MERGE (c)-[:HAS_CHUNK]->(ch)
                """, node_id=node_id, chunk_id=f"{node_id}_chunk_0", name=NAME, emb=emb)


def cleanup(session):
    session.run("""
        MATCH (c:CodeNode) WHERE c.node_id STARTS WITH '/zzeval/'
        OPTIONAL MATCH (c)-[:HAS_CHUNK]->(ch) DETACH DELETE c, ch
        """)
    session.run("MATCH (t:Ticket) WHERE t.id STARTS WITH 'ZZEVAL-' DETACH DELETE t")


try:
    driver = GraphDatabase.driver(settings.NEO4J_URI,
                                  auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))
    with driver.session() as s:
        s.run("RETURN 1")
except Exception as e:
    print(f"❌ Neo4j unreachable ({e}) — this eval needs the local knowledge stack")
    sys.exit(1)

with driver.session() as s:
    row = s.run("MATCH (ch:CodeChunk) WHERE ch.embedding IS NOT NULL "
                "RETURN size(ch.embedding) AS d LIMIT 1").single()
    dim = row["d"] if row else 0
    cleanup(s)
    plant(s, dim)

print("== trace_code_impact ==")
scoped_a = trace_code_impact(NAME, epic_key=EPIC_A)
scoped_b = trace_code_impact(NAME, epic_key=EPIC_B)
unscoped = trace_code_impact(NAME)
check("scoped trace sees only its epic (A)",
      f"[Epic: {EPIC_A}]" in scoped_a and f"[Epic: {EPIC_B}]" not in scoped_a)
check("scoped trace sees only its epic (B)",
      f"[Epic: {EPIC_B}]" in scoped_b and f"[Epic: {EPIC_A}]" not in scoped_b)
check("unscoped trace sees both, each row labeled",
      f"[Epic: {EPIC_A}]" in unscoped and f"[Epic: {EPIC_B}]" in unscoped)
check("lowercase epic_key is normalized",
      f"[Epic: {EPIC_A}]" in trace_code_impact(NAME, epic_key=EPIC_A.lower()))
check("scoped miss says which scope was searched",
      EPIC_A in trace_code_impact("zz_name_that_never_exists", epic_key=EPIC_A))

print("== search_code_graph ==")
if dim:
    qvec = [0.0] * dim
    qvec[0] = 1.0
    hit_a = search_code_graph(qvec, question_text=NAME, epic_key=EPIC_A)
    hit_all = search_code_graph(qvec, question_text=NAME)
    check("epic filter keeps only that epic's file",
          "/zzeval/a/" in hit_a and "/zzeval/b/" not in hit_a)
    check("unscoped search still finds the probe (both epics eligible)",
          "/zzeval/a/" in hit_all or "/zzeval/b/" in hit_all)
else:
    print("  SKIP no existing chunk embeddings to size fake vectors against — search tier NOT run")

with driver.session() as s:
    cleanup(s)
driver.close()

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed: {FAILURES}")
    sys.exit(1)
print("✅ all checks passed")
