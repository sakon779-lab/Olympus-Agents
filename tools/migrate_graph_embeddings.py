"""SCRUM-44 — the graph migration ritual: identity + edge scoping + bge-m3, one night.

Three debts paid in one pass, because each forces the same expensive step (re-embed):
  1. CodeNode identity gains the class segment (method X no longer overwrites function X)
  2. Edges re-derived with scoped resolution (same file → same epic, never cross-epic)
  3. Every embedding moves nomic-embed-text (768) → bge-m3 (1024) — the A/B on the real
     SCRUM-46 questions scored nomic 1/5, bge-m3 4/5 top-1, both Thai and English improving.

Design decisions:
  - Ticket Chunks and TestCases re-embed IN PLACE from their stored text (text is unchanged —
    re-extraction would pay DeepSeek again for identical words).
  - DECO-1 and PLRS-1 code is wiped and re-synced from disk (identity change means new node_ids
    anyway). Existing ai_summary is harvested first and re-attached by (file_path, class, name),
    so the LLM only summarizes nodes that never had a summary (new module/constant/md nodes).
  - Wipe is by epic AND by source-path prefix: PLRS test files that historically synced under
    the default epic SCRUM-32 (the _seed_lot mess), and stale PLRS-scaffold nodes, die here.
  - SCRUM-32 (legacy catch-all) is NOT re-synced from disk — its true Olympus-code remainder is
    re-embedded in place. Its node_ids keep the old scheme; the phantom cross-epic edges it
    attracted are gone because the callers were re-created with scoped resolution.
  - Every phase is re-runnable: embeds are skipped when the vector already has the new
    dimension, wipes are idempotent, MERGE everywhere else.

Run phases separately or all:
    python -m tools.migrate_graph_embeddings snapshot
    python -m tools.migrate_graph_embeddings indexes
    python -m tools.migrate_graph_embeddings reembed      (tickets + testcases)
    python -m tools.migrate_graph_embeddings code         (wipe + resync DECO-1, PLRS-1)
    python -m tools.migrate_graph_embeddings sweep        (leftover CodeNode/CodeChunk)
    python -m tools.migrate_graph_embeddings verify
    python -m tools.migrate_graph_embeddings all
"""
import json
import logging
import os
import sys
import time

from neo4j import GraphDatabase

from core.config import settings

# ตั้งก่อน import ตัวช่วยอื่น — ทุก get_text_embedding ในกระบวนการนี้ต้องเป็นโมเดลใหม่
NEW_MODEL = "bge-m3"
settings.EMBEDDING_MODEL = NEW_MODEL

from core.llm_client import get_text_embedding  # noqa: E402
from tools.sync_code_pipeline import (  # noqa: E402
    ingest_code_to_graph,
    process_extracted_nodes,
    run_auto_mapper,
    run_exact_match_pass,
    scan_codebase,
)

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s: %(message)s')
logger = logging.getLogger("Migration")

SNAPSHOT_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "logs", "migration_snapshot.json")

# epic → (source dirs to re-sync, extra stray path prefixes to wipe without re-sync)
# บทเรียนสดจากคืนพิธี: ชี้ root ของ repo แล้ว rglob กวาด .claude/skills, build/, gen3d/ ฯลฯ
# เข้ามา 4,991 nodes (ของจริง ~850) แล้วเริ่มจ่าย DeepSeek สรุปโค้ด vendor — ต้องชี้เฉพาะ
# โฟลเดอร์ที่เป็นโค้ดของโปรเจกต์จริงเท่านั้น (รายชื่อนี้ derive จากกราฟเดิมก่อน wipe)
_ROOMATCH = r"D:\Project\Claude_Project\Roomatch"
_PLRS_APP = r"D:\WorkSpace\Parking-Lot-Reservation-System_Hephaestus"
CODE_SOURCES = {
    "DECO-1": {
        "dirs": [rf"{_ROOMATCH}\catalog", rf"{_ROOMATCH}\tests", rf"{_ROOMATCH}\webapp",
                 rf"{_ROOMATCH}\serverless", rf"{_ROOMATCH}\README.md"],
        "wipe_prefixes": [_ROOMATCH],
    },
    "PLRS-1": {
        "dirs": [rf"{_PLRS_APP}\src", rf"{_PLRS_APP}\tests"],
        "wipe_prefixes": [_PLRS_APP, r"D:\WorkSpace\PLRS-scaffold"],
    },
}

VECTOR_INDEXES = [
    ("chunk_embedding", "Chunk", "embedding"),
    ("code_chunk_embeddings", "CodeChunk", "embedding"),
    ("code_embeddings", "CodeNode", "embedding"),
]


def driver():
    return GraphDatabase.driver(settings.NEO4J_URI,
                                auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD))


def new_dim() -> int:
    probe = get_text_embedding("dimension probe")
    if not probe:
        raise RuntimeError(f"embedding service cannot serve {NEW_MODEL} — abort before touching anything")
    return len(probe)


# ── phase: snapshot ─────────────────────────────────────────────────────────
def snapshot():
    counts = {}
    with driver() as d, d.session() as s:
        for row in s.run("""
            MATCH (c:CodeNode)-[:BELONGS_TO]->(e:Ticket)
            RETURN e.id AS epic, coalesce(c.type,'function') AS t, count(*) AS n"""):
            counts.setdefault(row["epic"], {})[row["t"]] = row["n"]
        for rel in ("CALLS", "VALIDATES", "REFERENCES", "IMPLEMENTS"):
            counts.setdefault("_edges", {})[rel] = s.run(
                f"MATCH ()-[r:{rel}]->() RETURN count(r) AS n").single()["n"]
        counts["_chunks"] = s.run("MATCH (ch:Chunk) RETURN count(ch) AS n").single()["n"]
        counts["_code_chunks"] = s.run("MATCH (ch:CodeChunk) RETURN count(ch) AS n").single()["n"]
        counts["_test_cases"] = s.run("MATCH (tc:TestCase) RETURN count(tc) AS n").single()["n"]
        counts["_cross_epic_calls"] = s.run("""
            MATCH (a:CodeNode)-[:CALLS]->(b:CodeNode)
            MATCH (a)-[:BELONGS_TO]->(ea:Ticket), (b)-[:BELONGS_TO]->(eb:Ticket)
            WHERE ea.id <> eb.id RETURN count(*) AS n""").single()["n"]
    os.makedirs(os.path.dirname(SNAPSHOT_FILE), exist_ok=True)
    with open(SNAPSHOT_FILE, "w", encoding="utf-8") as f:
        json.dump(counts, f, ensure_ascii=False, indent=1)
    logger.info(f"📸 snapshot → {SNAPSHOT_FILE}")
    for k, v in counts.items():
        logger.info(f"  {k}: {v}")


# ── phase: indexes ──────────────────────────────────────────────────────────
def rebuild_indexes():
    dim = new_dim()
    logger.info(f"🎯 {NEW_MODEL} dimension = {dim}")
    with driver() as d, d.session() as s:
        for name, label, prop in VECTOR_INDEXES:
            s.run(f"DROP INDEX {name} IF EXISTS")
            s.run(f"""
                CREATE VECTOR INDEX {name} IF NOT EXISTS
                FOR (n:{label}) ON (n.{prop})
                OPTIONS {{indexConfig: {{`vector.dimensions`: {dim},
                                        `vector.similarity_function`: 'cosine'}}}}
                """)
            logger.info(f"🔁 index {name} → {dim} dims")


# ── phase: reembed (in place, skip already-migrated) ────────────────────────
def _reembed(session, match_clause: str, id_key: str, text_key: str, set_clause: str, dim: int):
    rows = session.run(
        f"{match_clause} AND (n.embedding IS NULL OR size(n.embedding) <> $dim) "
        f"RETURN {id_key} AS id, {text_key} AS text", dim=dim).data()
    done = fails = 0
    for i, row in enumerate(rows):
        vec = get_text_embedding(str(row["text"])[:8192])
        if vec and len(vec) == dim:
            session.run(f"{match_clause.split(' WHERE')[0]} WHERE {id_key} = $id "
                        f"SET {set_clause}", id=row["id"], emb=vec, dim=dim)
            done += 1
        else:
            fails += 1
        if (i + 1) % 100 == 0:
            logger.info(f"  ...{i + 1}/{len(rows)}")
    return done, fails, len(rows)


def reembed_tickets_and_tests():
    dim = new_dim()
    with driver() as d, d.session() as s:
        logger.info("🧾 Ticket chunks...")
        done, fails, total = _reembed(
            s, "MATCH (n:Chunk) WHERE n.text IS NOT NULL",
            "n.chunk_id", "n.text", "n.embedding = $emb", dim)
        logger.info(f"  Chunk: {done}/{total} re-embedded, {fails} failed")
        logger.info("🧪 TestCases...")
        done, fails, total = _reembed(
            s, "MATCH (n:TestCase) WHERE n.raw_text IS NOT NULL",
            "n.tc_uid", "n.raw_text", "n.embedding = $emb", dim)
        logger.info(f"  TestCase: {done}/{total} re-embedded, {fails} failed")
        # TestScripts too (10 Nov 2026: Jenkins' QA-Sync had written 500 of them with nomic)
        logger.info("🤖 TestScripts...")
        done, fails, total = _reembed(
            s, "MATCH (n:TestScript) WHERE n.raw_text IS NOT NULL",
            "elementId(n)", "n.raw_text", "n.embedding = $emb", dim)
        logger.info(f"  TestScript: {done}/{total} re-embedded, {fails} failed")


def sweep_leftover_code():
    """CodeNode/CodeChunk ที่ไม่ได้ผ่าน resync (SCRUM-32 และ epic อื่นที่ไม่อยู่ใน CODE_SOURCES)"""
    dim = new_dim()
    with driver() as d, d.session() as s:
        logger.info("🧹 leftover CodeNode...")
        done, fails, total = _reembed(
            s, "MATCH (n:CodeNode) WHERE n.ai_summary IS NOT NULL AND n.ai_summary <> ''",
            "n.node_id", "n.ai_summary", "n.embedding = $emb", dim)
        logger.info(f"  CodeNode: {done}/{total} re-embedded, {fails} failed")
        logger.info("🧹 leftover CodeChunk...")
        done, fails, total = _reembed(
            s, "MATCH (n:CodeChunk) WHERE n.text IS NOT NULL",
            "n.chunk_id", "n.text", "n.embedding = $emb", dim)
        logger.info(f"  CodeChunk: {done}/{total} re-embedded, {fails} failed")


# ── phase: code (wipe + resync per epic) ────────────────────────────────────
def harvest_summaries(session, epic: str) -> dict:
    rows = session.run("""
        MATCH (c:CodeNode)-[:BELONGS_TO]->(:Ticket {id: $e})
        WHERE c.ai_summary IS NOT NULL AND c.ai_summary <> ''
          AND c.ai_summary <> 'Failed to generate summary.'
        RETURN c.file_path AS fp, coalesce(c.parent_class, '') AS pc,
               c.name AS name, c.ai_summary AS s""", e=epic).data()
    out = {}
    for r in rows:
        out[(r["fp"], r["pc"], r["name"])] = r["s"]
        out.setdefault((r["fp"], r["name"]), r["s"])  # fallback ไม่รู้ class (node เก่าก่อน 43a)
    return out


def wipe_epic_code(session, epic: str, prefixes: list):
    n = session.run("""
        MATCH (c:CodeNode)
        WHERE (c)-[:BELONGS_TO]->(:Ticket {id: $e})
           OR any(p IN $prefixes WHERE c.file_path STARTS WITH p)
        OPTIONAL MATCH (c)-[:HAS_CHUNK]->(ch:CodeChunk)
        DETACH DELETE c, ch
        RETURN count(*) AS n""", e=epic, prefixes=prefixes).single()["n"]
    logger.info(f"🗑️ wiped code of {epic} (+strays): {n} rows")


def resync_epic(epic: str, cfg: dict):
    # กันเหตุ process ตายกลางพิธี: summary ที่ harvest ได้เขียนลงไฟล์ก่อน wipe เสมอ —
    # รันซ้ำหลัง wipe ไปแล้ว (กราฟว่าง) ยังโหลดของเดิมจากไฟล์ได้ ไม่ต้องจ่าย DeepSeek ใหม่
    cache_path = os.path.join(os.path.dirname(SNAPSHOT_FILE), f"migration_summaries_{epic}.json")
    with driver() as d, d.session() as s:
        summaries = harvest_summaries(s, epic)
        if summaries:
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump({"|".join(k): v for k, v in summaries.items()}, f, ensure_ascii=False)
            logger.info(f"♻️ {epic}: harvested {len(summaries)} summaries → {cache_path}")
        elif os.path.exists(cache_path):
            with open(cache_path, encoding="utf-8") as f:
                summaries = {tuple(k.split("|")): v for k, v in json.load(f).items()}
            logger.info(f"♻️ {epic}: graph empty (rerun after wipe) — loaded "
                        f"{len(summaries)} summaries from cache")
        wipe_epic_code(s, epic, cfg["wipe_prefixes"])

    all_nodes = []
    for src in cfg["dirs"]:
        all_nodes.extend(scan_codebase(src, epic))
    reused = 0
    for node in all_nodes:
        key3 = (node["file_path"], node.get("parent_class") or "", node["name"])
        key2 = (node["file_path"], node["name"])
        prev = summaries.get(key3) or summaries.get(key2)
        if prev and node.get("type") != "constant":  # constant สรุป deterministic เองอยู่แล้ว
            node["ai_summary"] = prev
            reused += 1
    logger.info(f"♻️ {epic}: {len(all_nodes)} nodes parsed, reusing {reused} summaries "
                f"(LLM only for the rest)")
    processed = process_extracted_nodes(all_nodes)
    ingest_code_to_graph(processed)

    with driver() as d, d.session() as s:
        linked = run_exact_match_pass(s, epic)
        logger.info(f"🎯 {epic}: exact-match linked {linked}")
    run_auto_mapper(epic)


def resync_all_code():
    for epic, cfg in CODE_SOURCES.items():
        t0 = time.time()
        resync_epic(epic, cfg)
        logger.info(f"⏱️ {epic} done in {time.time() - t0:.0f}s")
    logger.info("CODE_PHASE_DONE")  # marker บรรทัดนี้คือสัญญาณจบ phase สำหรับตัวเฝ้า log


# ── phase: verify ───────────────────────────────────────────────────────────
def verify():
    dim = new_dim()
    failures = []
    with driver() as d, d.session() as s:
        for label, textcond in (("Chunk", "n.text IS NOT NULL"),
                                ("TestCase", "n.raw_text IS NOT NULL"),
                                ("CodeChunk", "n.text IS NOT NULL")):
            bad = s.run(f"MATCH (n:{label}) WHERE {textcond} AND "
                        f"(n.embedding IS NULL OR size(n.embedding) <> $dim) "
                        f"RETURN count(n) AS n", dim=dim).single()["n"]
            status = "✅" if bad == 0 else "❌"
            logger.info(f"{status} {label}: wrong-dim/missing = {bad}")
            if bad:
                failures.append(f"{label}: {bad} wrong-dim")
        bad_cn = s.run("""
            MATCH (n:CodeNode) WHERE n.ai_summary IS NOT NULL AND n.ai_summary <> ''
              AND (n.embedding IS NULL OR size(n.embedding) <> $dim)
            RETURN count(n) AS n""", dim=dim).single()["n"]
        logger.info(f"{'✅' if bad_cn == 0 else '❌'} CodeNode: wrong-dim = {bad_cn}")
        if bad_cn:
            failures.append(f"CodeNode: {bad_cn} wrong-dim")

        for rel in ("CALLS", "VALIDATES", "REFERENCES"):
            cross = s.run(f"""
                MATCH (a:CodeNode)-[:{rel}]->(b:CodeNode)
                MATCH (a)-[:BELONGS_TO]->(ea:Ticket), (b)-[:BELONGS_TO]->(eb:Ticket)
                WHERE ea.id <> eb.id RETURN count(*) AS n""").single()["n"]
            logger.info(f"{'✅' if cross == 0 else '❌'} cross-epic {rel} = {cross}")
            if cross:
                failures.append(f"cross-epic {rel}: {cross}")

        logger.info("— counts vs snapshot —")
        try:
            with open(SNAPSHOT_FILE, encoding="utf-8") as f:
                snap = json.load(f)
        except FileNotFoundError:
            snap = {}
        for row in s.run("""
            MATCH (c:CodeNode)-[:BELONGS_TO]->(e:Ticket)
            RETURN e.id AS epic, count(*) AS n ORDER BY n DESC LIMIT 8"""):
            before = sum((snap.get(row["epic"]) or {}).values()) if snap else "?"
            logger.info(f"  {row['epic']}: {before} → {row['n']}")

    if failures:
        logger.error(f"❌ VERIFY FAILED: {failures}")
        return 1
    logger.info("✅ VERIFY PASSED")
    return 0


PHASES = {
    "snapshot": snapshot,
    "indexes": rebuild_indexes,
    "reembed": reembed_tickets_and_tests,
    "code": resync_all_code,
    "sweep": sweep_leftover_code,
    "verify": verify,
}

if __name__ == "__main__":
    if settings.CURRENT_AGENT_NAME in (None, "", "Common"):
        settings.CURRENT_AGENT_NAME = "Apollo"
    phase = sys.argv[1] if len(sys.argv) > 1 else "all"
    if phase == "all":
        snapshot()
        rebuild_indexes()
        reembed_tickets_and_tests()
        resync_all_code()
        sweep_leftover_code()
        sys.exit(verify() or 0)
    elif phase in PHASES:
        rc = PHASES[phase]()
        sys.exit(rc or 0)
    else:
        print(f"unknown phase '{phase}' — one of: {', '.join(PHASES)} | all")
        sys.exit(2)
