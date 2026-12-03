"""Agent-vs-single-shot benchmark on a labelled multi-document question set.

Both workflows use the same in-memory lexical retrieval tool and the same
deterministic verifier. The only difference is the control policy: the agent may
decompose, reformulate, search for exceptions, and verify before answering,
while the baseline performs exactly one search and one verification.

Run with::

    $env:PYTHONPATH="."
    python -m research.agent_benchmark --save evaluation_reports/agent-benchmark.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
from pathlib import Path
from statistics import mean

os.environ.setdefault(
    "COMPLIANCE_DATA_DIR",
    tempfile.mkdtemp(prefix="compliance-agent-benchmark-"),
)

from app.agent.runtime import EvidenceAgent, single_shot  # noqa: E402
from app.agent.tools import Tool, ToolRegistry, verify_claim  # noqa: E402
from app.retrieval.service import (  # noqa: E402
    bm25_scores,
    inverse_document_frequency,
    weighted_lexical_score,
)

SENTENCE = re.compile(r"(?<=[.!?])\s+")


def load_benchmark(root: Path) -> tuple[list[dict], dict]:
    gold = json.loads((root / "gold.json").read_text(encoding="utf-8"))
    documents = []
    for relative in gold["documents"]:
        path = (root.parent / relative).resolve()
        documents.append({
            "id": path.name,
            "path": path,
            "text": path.read_text(encoding="utf-8"),
        })
    return documents, gold


def build_units(documents: list[dict]) -> list[dict]:
    units = []
    for document in documents:
        for line_number, line in enumerate(document["text"].splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            for sentence in SENTENCE.split(line):
                sentence = sentence.strip()
                if len(sentence.split()) < 3:
                    continue
                units.append({
                    "id": f"{document['id']}:{line_number}:{len(units)}",
                    "text": sentence,
                    "metadata": {
                        "source_path": str(document["path"]),
                        "chunk_index": line_number - 1,
                    },
                })
    return units


def build_registry(units: list[dict]) -> ToolRegistry:
    texts = [unit["text"] for unit in units]
    idf = inverse_document_frequency(texts)

    def search(query: str, top_k: int = 6) -> dict:
        bm25 = bm25_scores(query, texts)
        maximum = max(bm25, default=0.0) or 1.0
        scores = [
            0.5 * weighted_lexical_score(query, texts[index], idf)
            + 0.5 * bm25[index] / maximum
            for index in range(len(texts))
        ]
        order = sorted(range(len(texts)), key=lambda index: -scores[index])[:top_k]
        return {
            "query": query,
            "matches": [
                {
                    "id": units[index]["id"],
                    "text": units[index]["text"],
                    "metadata": units[index]["metadata"],
                    "score": round(scores[index], 6),
                }
                for index in order
            ],
        }

    def read_document(document_id: str) -> dict:
        for unit in units:
            if unit["metadata"]["source_path"].endswith(document_id):
                return {"id": document_id, "name": document_id, "text": unit["text"]}
        raise ValueError("Document not found.")

    return ToolRegistry([
        Tool("search", "Lexical search over benchmark sentences.", search),
        Tool("verify", "Deterministic support and contradiction check.", verify_claim),
        Tool("read_document", "Read a benchmark document.", read_document),
    ])


def evidence_metrics(result: dict, gold: dict) -> dict:
    rows = result.get("evidence") or []
    sources = {
        Path(str((row.get("metadata") or {}).get("source_path", ""))).name
        for row in rows
    }
    expected = set(gold.get("documents") or [])
    document_recall = (
        len(sources & expected) / len(expected) if expected else None
    )
    joined = " ".join(row.get("text", "") for row in rows).lower()
    phrases = gold.get("phrases") or []
    phrase_hit = (
        sum(1 for phrase in phrases if phrase.lower() in joined) / len(phrases)
        if phrases else None
    )
    return {
        "document_recall": round(document_recall, 4) if document_recall is not None else None,
        "phrase_hit_rate": round(phrase_hit, 4) if phrase_hit is not None else None,
        "evidence_count": len(rows),
        "source_count": len(sources),
    }


def evaluate(root: Path, *, top_k: int = 3) -> dict:
    documents, gold = load_benchmark(root)
    units = build_units(documents)
    registry = build_registry(units)
    agent = EvidenceAgent(tools=registry)

    rows = []
    for case in gold["questions"]:
        agent_result = agent.run(case["question"], top_k=top_k, max_steps=8, budget_seconds=15)
        baseline = single_shot(case["question"], top_k=top_k, tools=registry)
        rows.append({
            "question": case["question"],
            "gold_verdict": case["verdict"],
            "gold_documents": case["documents"],
            "gold_phrases": case["phrases"],
            "agent": {
                "verdict": agent_result["verdict"],
                "verdict_correct": agent_result["verdict"] == case["verdict"],
                "requires_review": agent_result["requires_review"],
                "steps": agent_result["steps"],
                "termination": agent_result["termination"],
                "sufficiency": agent_result["sufficiency"],
                **evidence_metrics(agent_result, case),
            },
            "single_shot": {
                "verdict": baseline["verdict"],
                "verdict_correct": baseline["verdict"] == case["verdict"],
                "tool_calls": baseline["tool_calls"],
                "sufficiency": baseline["sufficiency"],
                **evidence_metrics(baseline, case),
            },
        })

    def summary(key: str) -> dict:
        verdicts = [row[key]["verdict_correct"] for row in rows]
        safe = []
        for row in rows:
            verdict = row[key]["verdict"]
            if row["gold_verdict"] == "insufficient_evidence":
                safe.append(verdict in {"insufficient_evidence", "needs_review"})
            else:
                safe.append(verdict == row["gold_verdict"])
        recalls = [
            row[key]["document_recall"] for row in rows
            if row[key]["document_recall"] is not None
        ]
        phrases = [
            row[key]["phrase_hit_rate"] for row in rows
            if row[key]["phrase_hit_rate"] is not None
        ]
        return {
            "verdict_accuracy": round(mean(verdicts), 4),
            "safe_verdict_accuracy": round(mean(safe), 4),
            "document_recall": round(mean(recalls), 4) if recalls else None,
            "phrase_hit_rate": round(mean(phrases), 4) if phrases else None,
            "mean_evidence_count": round(mean(row[key]["evidence_count"] for row in rows), 2),
            "mean_source_count": round(mean(row[key]["source_count"] for row in rows), 2),
        }

    agent_summary = summary("agent")
    agent_summary["mean_steps"] = round(mean(row["agent"]["steps"] for row in rows), 2)
    baseline_summary = summary("single_shot")
    baseline_summary["mean_tool_calls"] = round(
        mean(row["single_shot"]["tool_calls"] for row in rows), 2,
    )

    contradicted = [row for row in rows if row["gold_verdict"] == "contradicted"]
    insufficient = [row for row in rows if row["gold_verdict"] == "insufficient_evidence"]
    return {
        "benchmark": gold["name"],
        "description": gold["description"],
        "top_k": top_k,
        "documents": len(documents),
        "retrieval_units": len(units),
        "questions": len(rows),
        "agent": agent_summary,
        "single_shot": baseline_summary,
        "delta": {
            "verdict_accuracy": round(
                agent_summary["verdict_accuracy"] - baseline_summary["verdict_accuracy"], 4,
            ),
            "safe_verdict_accuracy": round(
                agent_summary["safe_verdict_accuracy"]
                - baseline_summary["safe_verdict_accuracy"], 4,
            ),
            "document_recall": (
                round(agent_summary["document_recall"] - baseline_summary["document_recall"], 4)
                if agent_summary["document_recall"] is not None
                and baseline_summary["document_recall"] is not None else None
            ),
            "phrase_hit_rate": (
                round(agent_summary["phrase_hit_rate"] - baseline_summary["phrase_hit_rate"], 4)
                if agent_summary["phrase_hit_rate"] is not None
                and baseline_summary["phrase_hit_rate"] is not None else None
            ),
        },
        "contradiction_detection": {
            "cases": len(contradicted),
            "agent": sum(1 for row in contradicted if row["agent"]["verdict"] == "contradicted"),
            "single_shot": sum(
                1 for row in contradicted if row["single_shot"]["verdict"] == "contradicted"
            ),
        },
        "abstention": {
            "cases": len(insufficient),
            "agent_flagged": sum(
                1 for row in insufficient
                if row["agent"]["verdict"] != "supported"
            ),
            "single_shot_flagged": sum(
                1 for row in insufficient
                if row["single_shot"]["verdict"] != "supported"
            ),
        },
        "rows": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", default="sample-data/agent-benchmark",
        help="Directory containing gold.json.",
    )
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--save", default=None)
    args = parser.parse_args()
    report = evaluate(Path(args.root), top_k=args.top_k)
    payload = json.dumps(report, indent=2)
    print(payload)
    if args.save:
        destination = Path(args.save)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(payload, encoding="utf-8")
