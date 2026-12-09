"""Operational benchmark: latency, concurrency, and recovery.

This measures the deterministic parts of the request path that do not need a
generative model:

* lexical retrieval (BM25 plus IDF-weighted lexical) over a 500-document corpus;
* fusion of a dense candidate set through the production ``fuse_matches`` path;
* obligation analysis of a long, clause-dense document;
* concurrent SQLite writes through the shared transaction helper;
* a backup and restore cycle with an integrity check.

Results are written as JSON so they can be compared between runs. The corpus is
synthetic, so the numbers describe cost, not retrieval quality.
"""

from __future__ import annotations

import atexit
import json
import os
import random
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

# The application creates its data directory on import, so point it at a
# throwaway location before any app module is loaded. The directory is removed
# on exit, which keeps the benchmark from leaving artifacts in the tree.
DATA_DIR = Path(tempfile.mkdtemp(prefix="compliance-bench-"))
atexit.register(shutil.rmtree, DATA_DIR, True)
os.environ["COMPLIANCE_DATA_DIR"] = str(DATA_DIR)
os.environ.setdefault("TOKEN_SECRET", "benchmark-secret-not-for-production")
os.environ.setdefault("COMPLIANCE_ENV", "test")

from app.core import workspace_store  # noqa: E402
from app.obligations.service import build_obligation_graph  # noqa: E402
from app.retrieval.service import (  # noqa: E402
    bm25_scores,
    fuse_matches,
    inverse_document_frequency,
    weighted_lexical_score,
)
from app.services.audit_trail import log_action  # noqa: E402

ACTORS = [
    "The Security Team", "The Data Protection Officer", "The Records Manager",
    "The Procurement Team", "The Cloud Platform Owner", "The Incident Commander",
    "The Model Risk Committee", "The Clinical Data Manager",
]
ACTIONS = [
    "review", "retain", "delete", "notify", "approve", "encrypt", "revoke",
    "document", "report", "restrict", "monitor", "archive",
]
OBJECTS = [
    "access logs", "personal data", "supplier records", "audit trails",
    "incident reports", "model evaluations", "consent records", "backup copies",
    "privileged accounts", "retention schedules", "training records",
    "cardholder data", "telematics data", "claim files",
]
QUALIFIERS = [
    "within 30 days", "every quarter", "annually", "within 24 hours",
    "for at least 7 years", "after closure", "before deployment",
    "every month", "within 72 hours", "for 3 years",
]


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(fraction * (len(ordered) - 1)))
    return round(ordered[index], 3)


def make_corpus(documents: int = 500, clauses: int = 60, seed: int = 7) -> list[str]:
    rng = random.Random(seed)
    corpus = []
    for index in range(documents):
        lines = [f"Policy {index}"]
        for _ in range(clauses):
            lines.append(
                f"{rng.choice(ACTORS)} must {rng.choice(ACTIONS)} "
                f"{rng.choice(OBJECTS)} {rng.choice(QUALIFIERS)}."
            )
        corpus.append("\n".join(lines))
    return corpus


def make_queries(corpus: list[str], count: int = 20, seed: int = 11) -> list[str]:
    rng = random.Random(seed)
    queries = []
    for _ in range(count):
        clause = rng.choice(rng.choice(corpus).splitlines()[1:])
        words = [word.strip(".,") for word in clause.split() if len(word) > 4]
        queries.append(" ".join(rng.sample(words, min(5, len(words)))))
    return queries


def retrieval_benchmark(corpus: list[str], queries: list[str]) -> dict:
    started = time.perf_counter()
    idf = inverse_document_frequency(corpus)
    index_seconds = time.perf_counter() - started

    latencies = []
    for query in queries:
        begin = time.perf_counter()
        weighted = [weighted_lexical_score(query, text, idf) for text in corpus]
        bm25 = bm25_scores(query, corpus)
        top = sorted(range(len(corpus)), key=lambda i: -(weighted[i] + bm25[i]))[:4]
        latencies.append((time.perf_counter() - begin) * 1000)
        assert len(top) == 4
    return {
        "documents": len(corpus),
        "queries": len(queries),
        "index_build_ms": round(index_seconds * 1000, 1),
        "query_ms_p50": percentile(latencies, 0.50),
        "query_ms_p95": percentile(latencies, 0.95),
        "query_ms_mean": round(statistics.mean(latencies), 3),
        "documents_per_second": round(len(corpus) * len(queries) / (sum(latencies) / 1000), 1),
    }


def fusion_benchmark(corpus: list[str], queries: list[str], candidates: int = 40) -> dict:
    latencies = []
    for query in queries:
        matches = [
            {"text": corpus[(hash(query) + offset) % len(corpus)], "distance": 0.1 + offset / 100}
            for offset in range(candidates)
        ]
        begin = time.perf_counter()
        fused = fuse_matches(query, matches, top_k=5, use_rerank=False)
        latencies.append((time.perf_counter() - begin) * 1000)
        assert len(fused) == 5
    return {
        "candidates": candidates,
        "queries": len(queries),
        "fusion_ms_p50": percentile(latencies, 0.50),
        "fusion_ms_p95": percentile(latencies, 0.95),
        "fusion_ms_mean": round(statistics.mean(latencies), 3),
    }


def memory_benchmark(corpus: list[str], queries: list[str], candidates: int = 40) -> dict:
    idf = inverse_document_frequency(corpus)
    query = queries[0]
    tracemalloc.start()
    weighted_lexical_score(query, corpus[0], idf)
    bm25_scores(query, corpus)
    _, exact_peak = tracemalloc.get_traced_memory()
    tracemalloc.reset_peak()
    matches = [
        {"text": corpus[(hash(query) + offset) % len(corpus)], "distance": 0.1 + offset / 100}
        for offset in range(candidates)
    ]
    fuse_matches(query, matches, top_k=5, use_rerank=False)
    _, fusion_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {
        "corpus_documents": len(corpus),
        "exact_lexical_peak_mb": round(exact_peak / (1024 * 1024), 2),
        "fusion_peak_mb": round(fusion_peak / (1024 * 1024), 2),
    }


def obligation_benchmark(clauses: int = 200, seed: int = 5) -> dict:
    rng = random.Random(seed)
    lines = ["Long Policy"]
    for _ in range(clauses):
        lines.append(
            f"{rng.choice(ACTORS)} must {rng.choice(ACTIONS)} "
            f"{rng.choice(OBJECTS)} {rng.choice(QUALIFIERS)}."
        )
    document = {"id": "long", "name": "long-policy.txt", "text": "\n".join(lines)}

    started = time.perf_counter()
    report = build_obligation_graph([document])
    elapsed = (time.perf_counter() - started) * 1000
    return {
        "clauses": clauses,
        "obligations": len(report.get("obligations", [])),
        "edges": len(report.get("edges", [])),
        "conflicts": len(report.get("conflicts", [])),
        "analysis_ms": round(elapsed, 1),
        "analysis_ms_per_clause": round(elapsed / clauses, 3),
    }


def concurrency_benchmark(workers: int = 8, per_worker: int = 25) -> dict:
    def write(index: int) -> bool:
        try:
            log_action("bench", "write", {"index": index})
            return True
        except sqlite3.Error:
            return False

    total = workers * per_worker
    rates: list[float] = []
    walls: list[float] = []
    errors = 0
    for _ in range(3):
        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(write, range(total)))
        elapsed = time.perf_counter() - started
        walls.append(elapsed * 1000)
        rates.append(total / max(elapsed, 1e-9))
        errors += results.count(False)
    rates.sort()
    return {
        "workers": workers,
        "writes": total,
        "repetitions": len(rates),
        "wall_ms_median": round(statistics.median(walls), 1),
        "writes_per_second_median": round(statistics.median(rates), 1),
        "writes_per_second_min": round(rates[0], 1),
        "writes_per_second_max": round(rates[-1], 1),
        "errors": errors,
    }


def recovery_benchmark() -> dict:
    source = Path(workspace_store.DATABASE_PATH)
    destination = source.with_name("restored.sqlite3")
    started = time.perf_counter()
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(destination)) as dst:
        src.backup(dst)
    backup_ms = (time.perf_counter() - started) * 1000

    started = time.perf_counter()
    with closing(sqlite3.connect(destination)) as db:
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        restored_rows = db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
    with closing(sqlite3.connect(source)) as db:
        source_rows = db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]
    verify_ms = (time.perf_counter() - started) * 1000
    return {
        "backup_ms": round(backup_ms, 1),
        "verify_ms": round(verify_ms, 1),
        "integrity_check": integrity,
        "rows_source": source_rows,
        "rows_restored": restored_rows,
        "lossless": source_rows == restored_rows and integrity == "ok",
    }


def main() -> None:
    corpus = make_corpus()
    queries = make_queries(corpus)
    with TemporaryDirectory() as directory:
        database = Path(directory) / "state.sqlite3"
        workspace_store.DATABASE_PATH = database

        report = {
            "benchmark": "System performance and recovery",
            "python": sys.version.split()[0],
            "retrieval": retrieval_benchmark(corpus, queries),
            "memory": memory_benchmark(corpus, queries),
            "fusion": fusion_benchmark(corpus, queries),
            "obligations": obligation_benchmark(),
            "concurrency": concurrency_benchmark(),
            "recovery": recovery_benchmark(),
        }
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
