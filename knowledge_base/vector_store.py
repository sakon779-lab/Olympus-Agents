"""Robot Framework keyword vector store — Artemis's semantic memory of RF syntax.

Keywords are stored as :RobotKeyword nodes in Neo4j with a nomic-embed-text embedding
and searched with vector.similarity.cosine — the same no-index pattern Apollo uses in
search_test_cases_by_vector. This replaced ChromaDB (2026-07-22): the whole system now
has a single vector store (Neo4j), so there's no second embedding path to keep in sync.

Public surface is unchanged — add_robot_keyword_to_vector() / search_robot_keywords() —
so callers (tools/robot_ingestor.py, agents/artemis/agent.py) don't change.
"""
import logging

from core.tools.neo4j_ops import get_neo4j_driver
from core.llm_client import get_text_embedding

logger = logging.getLogger("VectorStore")


def add_robot_keyword_to_vector(library_name: str, keyword_name: str, arguments: str, doc_string: str):
    """Ingest one Robot Framework keyword into Neo4j (idempotent by doc_id)."""
    doc_id = f"{library_name}.{keyword_name}".replace(" ", "_")
    full_text = (f"Library: {library_name}\n"
                 f"Keyword: {keyword_name}\n"
                 f"Arguments: [ {arguments} ]\n"
                 f"Documentation: {doc_string}")

    embedding = get_text_embedding(full_text)
    if not embedding:
        logger.error(f"❌ VECTOR: empty embedding for '{keyword_name}' "
                     f"(embedding service down?) — skipped")
        return

    query = """
    MERGE (kw:RobotKeyword {doc_id: $doc_id})
    SET kw.library = $library,
        kw.keyword = $keyword,
        kw.arguments = $arguments,
        kw.documentation = $documentation,
        kw.text = $text,
        kw.embedding = $embedding,
        kw.source = 'robot_libdoc'
    """
    driver = get_neo4j_driver()
    try:
        with driver.session() as session:
            session.run(query, doc_id=doc_id, library=library_name, keyword=keyword_name,
                        arguments=arguments, documentation=doc_string, text=full_text,
                        embedding=embedding)
    finally:
        driver.close()
    logger.info(f"✅ VECTOR: Ingested Keyword '{keyword_name}' from {library_name}")


def search_robot_keywords(query: str, k: int = 5):
    """Artemis uses this to find Robot Framework keywords/syntax when writing tests."""
    query_embedding = get_text_embedding(query)
    if not query_embedding:
        return "❌ Keyword search unavailable: embedding service returned nothing (is local Ollama up?)."

    # scan :RobotKeyword and rank by cosine — same guarded pattern as search_test_cases_by_vector
    # (size() guard skips any embedding whose dimension doesn't match, rather than crashing)
    search_query = """
    MATCH (kw:RobotKeyword)
    WHERE kw.embedding IS NOT NULL AND size(kw.embedding) = size($query_embedding)
    WITH kw, vector.similarity.cosine(kw.embedding, $query_embedding) AS score
    ORDER BY score DESC
    LIMIT $top_k
    RETURN kw.text AS text, score
    """
    try:
        driver = get_neo4j_driver()
        rows = []
        try:
            with driver.session() as session:
                for rec in session.run(search_query, query_embedding=query_embedding, top_k=k):
                    rows.append(f"--- MATCH (Score: {rec['score']:.2f}) ---\n"
                                f"{(rec['text'] or '').strip()}\n")
        finally:
            driver.close()
    except Exception as e:
        logger.error(f"❌ Keyword search error: {e}")
        return f"❌ Keyword search error: {e}"

    if not rows:
        return "❌ No matching keywords found. Use standard Python/Robot syntax."
    return "\n".join(rows)
