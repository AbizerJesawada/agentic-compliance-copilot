"""Obligation graph orchestration."""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
from time import monotonic

from app.obligations.conflicts import detect_conflicts
from app.obligations.evidence_tests import compile_evidence_tests
from app.obligations.extract import extract_obligations
from app.obligations.graph import build_edges
from app.obligations.models import ObligationReport


def build_obligation_graph(documents: list[dict], *, use_nli: bool = False) -> dict:
    started = monotonic()
    obligations = []
    for document in documents:
        obligations.extend(extract_obligations(document))
    conflicts = detect_conflicts(obligations, use_nli=use_nli)
    evidence_tests = compile_evidence_tests(obligations)
    edges = build_edges(obligations, documents)

    by_modality = Counter(obligation.modality for obligation in obligations)
    by_action = Counter(obligation.action for obligation in obligations)
    by_document = Counter(obligation.document_name for obligation in obligations)
    by_kind = Counter(conflict.kind for conflict in conflicts)
    by_severity = Counter(conflict.severity for conflict in conflicts)
    edges_by_kind = Counter(edge["kind"] for edge in edges)
    high_priority = sum(1 for test in evidence_tests if test["priority"] == "high")
    needs_review = sum(1 for obligation in obligations if obligation.needs_review)

    report = ObligationReport(
        documents=[
            {
                "id": document["id"],
                "name": document.get("name") or document.get("original_filename") or document["id"],
                "sha256": sha256(document.get("text", "").encode("utf-8")).hexdigest(),
                "characters": len(document.get("text", "")),
            }
            for document in documents
        ],
        obligations=obligations,
        conflicts=conflicts,
        evidence_tests=evidence_tests,
        edges=edges,
        summary={
            "document_count": len(documents),
            "obligation_count": len(obligations),
            "needs_review_count": needs_review,
            "conflict_count": len(conflicts),
            "high_severity_conflict_count": by_severity.get("high", 0),
            "edge_count": len(edges),
            "high_priority_test_count": high_priority,
            "obligations_with_evidence_test": len(evidence_tests),
            "by_modality": dict(by_modality),
            "by_action": dict(by_action.most_common(15)),
            "by_document": dict(by_document),
            "conflicts_by_kind": dict(by_kind),
            "conflicts_by_severity": dict(by_severity),
            "edges_by_kind": dict(edges_by_kind),
            "coverage": {
                "obligations_with_owner": sum(1 for item in obligations if item.actor),
                "obligations_with_deadline": sum(1 for item in obligations if item.deadline),
                "obligations_with_exception": sum(1 for item in obligations if item.exception),
                "obligations_with_scope": sum(1 for item in obligations if item.scope),
            },
        },
        trace={
            "elapsed_ms": round((monotonic() - started) * 1000, 2),
            "nli_requested": use_nli,
            "method": "deterministic_extraction+nli_optional",
        },
    )
    return report.model_dump()
