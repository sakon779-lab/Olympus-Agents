# -*- coding: utf-8 -*-
"""A vector of the wrong size never reaches the graph, and one already there is a drift (10 Nov 2026).

Jenkins' Olympus-QA-Sync job set EMBEDDING_MODEL='nomic-embed-text' in its own environment and
re-synced every CSV/robot file nightly: 832 TestCases and 500 TestScripts held 768-dim vectors in
a 1024-dim graph — invisible to every semantic search, while every sync reported success. Found
only because nomic sat on the GPU. Now get_text_embedding refuses a vector whose size is not
settings.EMBEDDING_DIMS on the default path, and check_kb_coverage counts stored ones. No network.
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import llm_client as lc  # noqa: E402
from core.config import settings  # noqa: E402

FAILURES = []


def check(name, condition, detail=""):
    print(("  PASS " if condition else "  FAIL ") + name)
    if not condition:
        FAILURES.append(name)
        if detail:
            print(f"        {str(detail)[:300]}")


class _Resp:
    def __init__(self, n):
        self.status_code, self._n, self.text = 200, n, ""

    def json(self):
        return {"embeddings": [[0.1] * self._n]}


sent = []


class _Session:
    def __init__(self, n):
        self.n = n

    def post(self, url, json=None, **kw):
        sent.append(json.get("model"))
        return _Resp(self.n)


_orig_session, _orig_model = lc._SESSION, settings.EMBEDDING_MODEL
print("== the default path refuses a vector the graph cannot hold ==")
try:
    settings.EMBEDDING_MODEL = "nomic-embed-text"          # what the Jenkins job's environment said
    lc._SESSION = _Session(768)
    check("768 dims on the default path → [] (every writer already refuses an empty vector)",
          lc.get_text_embedding("TC-001 login") == [])
    check("…the request did go out with the configured model", sent[-1] == "nomic-embed-text", sent)
    settings.EMBEDDING_MODEL = "bge-m3"
    lc._SESSION = _Session(settings.EMBEDDING_DIMS)
    check("the graph's own size passes", len(lc.get_text_embedding("TC-001 login")) == settings.EMBEDDING_DIMS)
    lc._SESSION = _Session(768)
    check("an explicit model= (an A/B, a migration) is the caller's business — returned as is",
          len(lc.get_text_embedding("x", model="nomic-embed-text")) == 768)
finally:
    lc._SESSION, settings.EMBEDDING_MODEL = _orig_session, _orig_model

print("\n== vectors already stored at another size make the KB coverage check unclean ==")
from core.tools import neo4j_ops  # noqa: E402
from tools import check_kb_coverage as cov  # noqa: E402


class _R(list):
    def single(self):
        return self[0] if self else None


class _S:
    def __init__(self, rows, missing):
        self.rows, self.missing = rows, missing

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def run(self, q, **kw):
        if "size(n.embedding)" in q:
            return _R(self.rows)
        if "embedding IS NULL" in q:
            label = q.split("(n:", 1)[1].split(")", 1)[0]
            return _R([{"n": self.missing.get(label, 0)}])
        return _R()


class _D:
    def __init__(self, rows, missing=None):
        self.rows, self.missing = rows, missing or {}

    def session(self):
        return _S(self.rows, self.missing)

    def close(self):
        pass


_drv, _suites, _targets = neo4j_ops.get_neo4j_driver, cov.delivered_suites, cov.code_targets
cov.delivered_suites = lambda repo: {}
cov.code_targets = lambda: {}
try:
    neo4j_ops.get_neo4j_driver = lambda: _D([{"label": "TestCase", "dims": 768, "n": 832}])
    res = cov.scan("unused")
    check("832 TestCases at 768 dims is a gap", any("TestCase vectors at 768" in g[1] for g in res["gaps"]), res)
    check("…and the report is not the clean phrase", cov.CLEAN_PHRASE not in cov.report(res), cov.report(res))
    neo4j_ops.get_neo4j_driver = lambda: _D([])
    check("no wrong-sized vector = no gap", cov.scan("unused")["gaps"] == [])
    neo4j_ops.get_neo4j_driver = lambda: _D([], {"RobotKeyword": 516})
    res = cov.scan("unused")
    check("516 RobotKeywords with no vector at all is a gap too (10 Nov 2026: Artemis's keyword "
          "search had answered nothing)", any(g[1] == "RobotKeyword without a vector" for g in res["gaps"]), res)
    check("…and its hint names the ingester, not a model mismatch",
          "robot_ingestor" in cov.report(res), cov.report(res))
finally:
    neo4j_ops.get_neo4j_driver, cov.delivered_suites, cov.code_targets = _drv, _suites, _targets

print()
if FAILURES:
    print(f"❌ {len(FAILURES)} check(s) failed")
    sys.exit(1)
print("✅ all checks passed")
