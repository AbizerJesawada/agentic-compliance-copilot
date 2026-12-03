import logging
from time import perf_counter
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from app.core.model_limits import UnsafeModelInput

from app.services.answer_grounding import ABSTENTION, verify_answer
from app.services.langchain_rag import generate_langchain_answer
from app.services.rag_answer import generate_grounded_answer
from app.services.hybrid_retriever import hybrid_search


logger = logging.getLogger(__name__)


class RAGGraphState(TypedDict):
    question: str
    top_k: int
    matches: list[dict]
    answer: str
    extractive_answer: str
    answer_type: str
    confidence: str
    retrieved_chunk_count: int
    sources: list[dict]
    context_used: str
    llm_error: str | None
    token_usage: dict[str, int] | None
    grounding: dict | None


def retrieve_context_node(state: RAGGraphState) -> RAGGraphState:
    search_result = hybrid_search(
        query=state["question"],
        top_k=state["top_k"],
    )

    return {
        **state,
        "matches": search_result["matches"],
    }


def prepare_answer_node(state: RAGGraphState) -> RAGGraphState:
    answer_result = generate_grounded_answer(
        question=state["question"],
        matches=state["matches"],
    )

    return {
        **state,
        "answer": answer_result["answer"],
        "extractive_answer": answer_result["answer"],
        "answer_type": "extractive",
        "confidence": answer_result["confidence"],
        "retrieved_chunk_count": len(answer_result["sources"]),
        "sources": answer_result["sources"],
        "context_used": answer_result["context_used"],
        "llm_error": None,
        "grounding": None,
    }


def route_by_confidence(state: RAGGraphState) -> str:
    if state["confidence"] == "low":
        return "safe_refusal"

    return "generate_answer"


def safe_refusal_node(state: RAGGraphState) -> RAGGraphState:
    return {
        **state,
        "answer": ABSTENTION,
        "answer_type": "extractive",
        "retrieved_chunk_count": 0,
        "sources": [],
        "context_used": "",
        "llm_error": None,
        "grounding": None,
    }


def generate_answer_node(state: RAGGraphState) -> RAGGraphState:
    llm_answer = None
    llm_error = None
    token_usage = None

    try:
        llm_answer, token_usage = generate_langchain_answer(
            question=state["question"],
            context=state["context_used"],
        )
    except UnsafeModelInput:
        return {
            **state,
            "answer": "I could not safely use the retrieved evidence for this question.",
            "answer_type": "abstained",
            "llm_error": "The input did not pass the model safety checks.",
            "token_usage": None,
        }
    except Exception as error:
        logger.warning("Grounded answer generation failed (%s)", type(error).__name__)
        llm_error = "Grounded answer generation failed."

    return {
        **state,
        "answer": llm_answer if llm_answer else state["answer"],
        "answer_type": "generative" if llm_answer else "extractive",
        "llm_error": llm_error,
        "token_usage": token_usage,
    }


def verify_grounding_node(state: RAGGraphState) -> RAGGraphState:
    """Enforce citations and downgrade or replace ungrounded answers."""
    report = verify_answer(state["answer"], state["sources"])

    # A safety refusal is already an abstention; keep its explanation instead of
    # replacing it with the generic message.
    if state["answer_type"] == "abstained":
        return {
            **state,
            "confidence": "low",
            "retrieved_chunk_count": 0,
            "sources": [],
            "grounding": report.as_dict(),
        }

    if not report.should_abstain:
        confidence = state["confidence"]
        if report.score < 0.7 and confidence == "high":
            confidence = "medium"
        return {**state, "confidence": confidence, "grounding": report.as_dict()}

    if state["answer_type"] == "generative" and state.get("extractive_answer"):
        fallback = verify_answer(state["extractive_answer"], state["sources"])
        if not fallback.should_abstain:
            return {
                **state,
                "answer": state["extractive_answer"],
                "answer_type": "extractive_fallback",
                "confidence": "medium",
                "llm_error": state["llm_error"] or "Generated answer failed citation grounding.",
                "grounding": fallback.as_dict(),
            }

    return {
        **state,
        "answer": ABSTENTION,
        "answer_type": "abstained",
        "confidence": "low",
        "retrieved_chunk_count": 0,
        "sources": [],
        "grounding": report.as_dict(),
    }


def build_rag_graph():
    graph = StateGraph(RAGGraphState)

    graph.add_node("retrieve_context", retrieve_context_node)
    graph.add_node("prepare_answer", prepare_answer_node)
    graph.add_node("safe_refusal", safe_refusal_node)
    graph.add_node("generate_answer", generate_answer_node)
    graph.add_node("verify_grounding", verify_grounding_node)

    graph.add_edge(START, "retrieve_context")
    graph.add_edge("retrieve_context", "prepare_answer")

    graph.add_conditional_edges(
        "prepare_answer",
        route_by_confidence,
        {
            "safe_refusal": "safe_refusal",
            "generate_answer": "generate_answer",
        },
    )

    graph.add_edge("safe_refusal", END)
    graph.add_edge("generate_answer", "verify_grounding")
    graph.add_edge("verify_grounding", END)

    return graph.compile()


rag_graph = build_rag_graph()


def run_rag_graph(question: str, top_k: int = 5) -> dict:
    start = perf_counter()
    initial_state = {
        "question": question,
        "top_k": top_k,
        "matches": [],
        "answer": "",
        "extractive_answer": "",
        "answer_type": "",
        "confidence": "",
        "retrieved_chunk_count": 0,
        "sources": [],
        "context_used": "",
        "llm_error": None,
        "token_usage": None,
        "grounding": None,
    }

    final_state = rag_graph.invoke(initial_state)

    return {
        "question": final_state["question"],
        "answer": final_state["answer"],
        "answer_type": final_state["answer_type"],
        "confidence": final_state["confidence"],
        "retrieved_chunk_count": final_state["retrieved_chunk_count"],
        "sources": final_state["sources"],
        "context_used": final_state["context_used"],
        "llm_error": final_state["llm_error"],
        "token_usage": final_state["token_usage"],
        "grounding": final_state.get("grounding"),
        "execution": {
            "retrieved_passages": len(final_state["matches"]),
            "outcome": final_state["answer_type"],
            "generation_attempted": (
                final_state["answer_type"] not in {"abstained"}
                and final_state["confidence"] != "low"
            ),
            "duration_ms": round((perf_counter() - start) * 1000, 2),
        },
    }
