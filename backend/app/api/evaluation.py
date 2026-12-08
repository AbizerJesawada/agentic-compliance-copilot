import json
from pathlib import Path
from time import perf_counter

from fastapi import APIRouter, Depends, HTTPException

from app.api.access import current_user, limit_workflow
from app.services.rag_evaluator import evaluate_rag_answer, list_evaluation_reports, save_evaluation_report
from app.services.rag_graph import run_rag_graph


router = APIRouter(prefix="/documents", tags=["Evaluation"], dependencies=[Depends(current_user)])
EVALUATION_CASES_PATH = Path(__file__).resolve().parents[3] / "sample-data" / "rag_evaluation_cases.json"


@router.post("/evaluate-rag", dependencies=[Depends(limit_workflow("evaluation", 5))])
def evaluate_rag_system():
    if not EVALUATION_CASES_PATH.exists():
        raise HTTPException(
            status_code=404,
            detail="RAG evaluation cases file was not found.",
        )

    try:
        evaluation_cases = json.loads(
            EVALUATION_CASES_PATH.read_text(encoding="utf-8")
        )
    except json.JSONDecodeError as error:
        raise HTTPException(
            status_code=400,
            detail=f"Evaluation cases file has invalid JSON: {str(error)}",
        )

    results = []

    for case in evaluation_cases:
        start_time = perf_counter()

        rag_result = run_rag_graph(
            question=case["question"],
            top_k=3,
        )

        response_time_ms = round(
            (perf_counter() - start_time) * 1000,
            2,
        )

        evaluation = evaluate_rag_answer(
            question=case["question"],
            answer=rag_result["answer"],
            expected_keywords=case["expected_keywords"],
            confidence=rag_result["confidence"],
            retrieved_chunk_count=rag_result["retrieved_chunk_count"],
        )

        results.append(
            {
                "case_id": case["id"],
                "response_time_ms": response_time_ms,
                "answer_type": rag_result["answer_type"],
                "token_usage": rag_result["token_usage"],
                "llm_failed": rag_result["llm_error"] is not None,
                **evaluation,
            }
        )

    passed_count = sum(
        1 for result in results if result["passed"]
    )

    total_cases = len(results)
    pass_rate = (
        round(passed_count / total_cases, 2)
        if total_cases
        else 0.0
    )

    report = {
        "total_cases": total_cases,
        "passed_cases": passed_count,
        "failed_cases": total_cases - passed_count,
        "pass_rate": pass_rate,
        "results": results,
    }

    report_path = save_evaluation_report(report)

    return {**report, "report_path": report_path}

@router.get("/evaluation-reports")
def get_evaluation_reports(limit: int = 10):
    if limit < 1:
        raise HTTPException(
            status_code=400,
            detail="Limit must be at least 1.",
        )

    return {
        "reports": list_evaluation_reports(limit=limit),
    }
