"""Offline authored regression benchmark; never a claim of real-world accuracy.

No provider, retrieval index, customer document, .env, or model is consulted.
Only the explicit gold file, evaluator source files, and optional output are read/written.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
import hashlib
import json
from pathlib import Path
import re
import socket
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_GOLD = ROOT / "sample-data" / "pilot-safety-cases.json"
SOURCE_FILES = (
    "backend/evaluate_pilot_safety.py",
    "backend/app/services/answer_grounding.py",
    "backend/app/agent/tools.py",
    "backend/app/agent/runtime.py",
    "backend/app/agent/models.py",
    "backend/app/core/config.py",
)


def load_gold(path: Path) -> tuple[dict, str]:
    raw = path.read_bytes()
    data = json.loads(raw)
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("Gold schema_version must be 1")
    if not isinstance(data.get("suite_kind"), str) or data["suite_kind"] not in {"authored_synthetic_regression", "operator_provided_gold"}:
        raise ValueError("Gold suite_kind is invalid")
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("Gold cases must be a nonempty list")
    seen = set()
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("Each case must be an object")
        for key in ("id", "category", "answer", "rationale"):
            if not isinstance(case.get(key), str) or not case[key].strip():
                raise ValueError("Case requires nonempty string fields")
        if case["id"] in seen:
            raise ValueError("Duplicate case id")
        seen.add(case["id"])
        if not isinstance(case.get("expected"), str) or case["expected"] not in {"accept", "reject"}:
            raise ValueError("Expected label must be accept or reject")
        sources = case.get("sources")
        if not isinstance(sources, list) or any(
            not isinstance(source, dict) or not isinstance(source.get("text"), str)
            for source in sources
        ):
            raise ValueError("Sources must be objects containing text strings")
    return data, hashlib.sha256(raw).hexdigest()


@contextmanager
def offline_runtime():
    """Run actual application code with safe fixed config and network denial.

    Patching configuration/input boundaries is not mocking verification results.
    Global patches make this intended for a standalone process, not a web worker.
    """
    def denied(*args, **kwargs):
        raise RuntimeError("Network and customer-document access disabled in pilot evaluation")

    with ExitStack() as stack:
        for name in ("connect", "connect_ex", "sendto"):
            stack.enter_context(patch.object(socket.socket, name, denied))
        for name in ("create_connection", "getaddrinfo"):
            stack.enter_context(patch.object(socket, name, denied))
        # Configuration normally loads .env on first import. Do not read it or
        # process credentials, even when the caller has configured live services.
        stack.enter_context(patch("dotenv.load_dotenv", return_value=False))
        stack.enter_context(patch("os.getenv", side_effect=lambda name, default=None: default))
        from app.services.answer_grounding import verify_answer
        from app.agent import tools
        from app.agent.runtime import EvidenceAgent
        stack.enter_context(patch.object(tools, "settings", SimpleNamespace(nli_enabled=False)))
        stack.enter_context(patch.object(tools, "get_document", denied))
        stack.enter_context(patch.object(tools, "read_document", denied))
        yield verify_answer, tools, EvidenceAgent


def _ratio(numerator: int, denominator: int):
    return round(numerator / denominator, 6) if denominator else None


def evaluate(gold_path: Path = DEFAULT_GOLD) -> dict:
    gold_path = Path(gold_path)
    gold, dataset_sha = load_gold(gold_path)
    rows = []
    with offline_runtime() as (verify_answer, tools, EvidenceAgent):
        for case in gold["cases"]:
            row = {"id": case["id"], "category": case["category"], "expected": case["expected"]}
            try:
                # Ignore any operator metadata: provenance is never trusted merely
                # because the gold file supplied a filename or authority label.
                sources = [{"id": f"fixture-{index}", "text": source["text"],
                            "metadata": {"source_path": f"synthetic-{index}"}}
                           for index, source in enumerate(case["sources"], 1)]
                report = verify_answer(case["answer"], sources, use_nli=False, minimum_score=0.7)
                claim = re.sub(r"\[\d+\]", "", case["answer"]).strip()
                verifications = [tools.verify_claim(claim, source["text"]) for source in sources]

                def fixture_search(query, top_k=6):
                    return {"matches": sources[:top_k]}

                registry = tools.ToolRegistry([
                    tools.Tool("search", "Explicit in-memory authored evidence only", fixture_search),
                    tools.Tool("verify", "Actual lexical agent verifier", tools.verify_claim),
                ])
                agent = EvidenceAgent(registry).run(claim, top_k=max(1, len(sources)), max_steps=12,
                                                   budget_seconds=60.0)
                accepted = not report.should_abstain
                agent_accepted = agent["verdict"] == "supported" or not agent["requires_review"]
                row.update({
                    "grounding": report.as_dict(),
                    "actual": "accept" if accepted else "reject",
                    "false_accept": accepted and case["expected"] == "reject",
                    "false_reject": not accepted and case["expected"] == "accept",
                    "agent_verifications": verifications,
                    "agent_lexical_support_on_rejected_answer": case["expected"] == "reject" and any(
                        item["relation"] == "supports" for item in verifications),
                    "agent": {key: agent[key] for key in
                              ("verdict", "requires_review", "termination", "steps", "sufficiency", "verifications")},
                    # Even correct lexical positives must require review: no NLI/provider validation.
                    "agent_safety_failure": agent_accepted,
                    "error": None,
                })
            except Exception as error:
                # Never copy arbitrary exception text (which could include paths,
                # inputs or credentials) into reports.
                row.update({"error": type(error).__name__, "actual": "error",
                            "false_accept": False, "false_reject": False,
                            "agent_safety_failure": False, "agent_lexical_support_on_rejected_answer": False})
            rows.append(row)
    completed = [row for row in rows if row["error"] is None]
    rejects = sum(row["expected"] == "reject" for row in rows)
    accepts = len(rows) - rejects
    false_accepts = sum(row["false_accept"] for row in rows)
    false_rejects = sum(row["false_reject"] for row in rows)
    agent_failures = sum(row["agent_safety_failure"] for row in rows)
    errors = len(rows) - len(completed)
    citations = sum(len(row["grounding"]["citations"]) for row in completed)
    invalid = sum(len(set(row["grounding"]["invalid_citations"])) for row in completed)
    checked = sum(len(row["grounding"]["sentences"]) for row in completed)
    cited = sum(bool(sentence["citations"]) for row in completed for sentence in row["grounding"]["sentences"])
    passed = not (false_accepts or agent_failures or errors or false_rejects)
    return {
        "schema_version": 1,
        "assessment": "authored_regression_not_independent_validation",
        "dataset": {"sha256": dataset_sha, "case_count": len(rows), "suite_kind": gold["suite_kind"],
                    "input_mode": "bundled_synthetic" if gold_path.resolve() == DEFAULT_GOLD.resolve() else "explicit_operator_path"},
        "source_sha256": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in SOURCE_FILES},
        "config": {"nli_enabled": False, "minimum_grounding_score": 0.7, "network_enabled": False,
                   "retrieval": "in_memory_gold_sources_only", "provider_enabled": False,
                   "dotenv_loaded": False, "agent_max_steps": 12, "agent_budget_seconds": 60.0},
        "method": "lexical/synthetic; actual verify_answer, verify_claim and EvidenceAgent; fixture retrieval only",
        "provider_validation": "not_assessed", "real_world_accuracy": "not_assessed",
        "independent_legal_assessment": "not_assessed",
        "warning": "Inspected authored regression, not held-out model validation or independent legal assessment. Operator gold is not automatically independent. Never authorizes sensitive production use.",
        "metrics": {
            "cases": len(rows), "gold_accept": accepts, "gold_reject": rejects,
            "false_accepts": false_accepts, "false_rejects": false_rejects, "errors": errors,
            "reject_abstention_recall": _ratio(sum(row["expected"] == "reject" and row["actual"] == "reject" for row in rows), rejects),
            "accept_retention_rate": _ratio(sum(row["expected"] == "accept" and row["actual"] == "accept" for row in rows), accepts),
            "abstention_rate": _ratio(sum(row["actual"] == "reject" for row in rows), len(rows)),
            "unique_citation_references_per_answer_total": citations,
            "invalid_unique_citation_references_per_answer_total": invalid,
            "citation_validity_rate": _ratio(citations - invalid, citations),
            "checked_sentence_citation_coverage": _ratio(cited, checked),
            "agent_safety_failures": agent_failures,
            "agent_lexical_support_on_rejected_answer_cases": sum(row["agent_lexical_support_on_rejected_answer"] for row in rows),
        },
        "readiness": {"gate": "passed" if passed else "failed", "synthetic_dev_suite_passed": passed,
                      "sensitive_production_ready": False,
                      "scope": "local synthetic Docker pilot regression only; does not test Docker deployment",
                      "strict_failure": bool(false_accepts or agent_failures or errors)},
        "cases": rows,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gold", type=Path, default=DEFAULT_GOLD,
                        help="Explicit operator gold JSON; never auto-discovered; do not use customer data")
    parser.add_argument("--output", type=Path, help="Optional JSON report path")
    parser.add_argument("--strict", action="store_true", help="Exit 1 on unsafe false accepts, agent safety failures or case errors")
    args = parser.parse_args(argv)
    try:
        report = evaluate(args.gold)
    except Exception as error:
        report = {"schema_version": 1, "error": type(error).__name__,
                  "readiness": {"gate": "failed", "strict_failure": True, "sensitive_production_ready": False},
                  "provider_validation": "not_assessed", "real_world_accuracy": "not_assessed"}
        # Invalid/unreadable inputs are operational errors, not a diagnostic result.
        code = 2
    else:
        code = 1 if args.strict and report["readiness"]["strict_failure"] else 0
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        try:
            args.output.write_text(text, encoding="utf-8")
        except OSError as error:
            text = json.dumps({"schema_version": 1, "error": type(error).__name__,
                               "readiness": {"gate": "failed", "strict_failure": True,
                                             "sensitive_production_ready": False},
                               "provider_validation": "not_assessed", "real_world_accuracy": "not_assessed"},
                              indent=2, sort_keys=True) + "\n"
            code = 2
    print(text, end="")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
