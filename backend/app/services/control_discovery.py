import logging

from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate

from app.core.llm import get_llm, provider_gate
from app.core.model_limits import validate_model_input
from app.services.control_review import save_pending_controls
from app.services.model_output import grounded_controls, parse_json_array
from app.services.rag_answer import build_context_from_matches
from app.services.risk_analyzer import analyze_compliance_risk
from app.services.vector_store import search_similar_chunks

logger = logging.getLogger(__name__)


CONTROL_DISCOVERY_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            """
You are an enterprise compliance analyst.

Find additional compliance controls explicitly stated in the document context.

Rules:
- Use only the provided document context.
- Do not use outside knowledge.
- Do not repeat any control that is already listed as a known signal.
- Do not create a control if the evidence is not clearly present.
- Evidence must be an exact sentence from the context.
- Return only a valid JSON array. Do not use Markdown.

Each item must have this format:
{{
  "control_name": "short descriptive name",
  "evidence": "exact sentence from the context",
  "recommendation": "clear action for a compliance reviewer"
}}
""",
        ),
        (
            "human",
            """
Known signals already detected:
{known_signals}

Document context:
{context}
""",
        ),
    ]
)


def discover_additional_controls(
    context: str,
    known_signals: list[str],
    passages: list[str],
) -> list[dict]:
    if not context.strip():
        return []

    validate_model_input(context)
    chain = CONTROL_DISCOVERY_PROMPT | get_llm() | StrOutputParser()

    with provider_gate.admit():
        response = chain.invoke(
            {
                "context": context,
                "known_signals": ", ".join(known_signals) or "None",
            }
        )

    return grounded_controls(parse_json_array(response, "control discovery"), passages)


def run_control_discovery(query: str, retrieval_query: str, top_k: int) -> dict:
    matches = search_similar_chunks(query=retrieval_query, top_k=top_k)["matches"]
    signals = analyze_compliance_risk(matches=matches)["signals_found"]

    controls = []
    discovery_error = None
    if matches:
        try:
            controls = discover_additional_controls(
                context=build_context_from_matches(matches),
                known_signals=signals,
                passages=[match["text"] for match in matches],
            )
            for control in controls:
                match = next(match for match in matches if control["evidence"] in match["text"])
                metadata = match.get("metadata", {})
                control["source"] = {
                    "chunk_id": match.get("id"),
                    "source_path": metadata.get("source_path"),
                    "chunk_index": metadata.get("chunk_index"),
                }
        except Exception as error:
            logger.warning("Control discovery failed (%s)", type(error).__name__)
            discovery_error = "Could not generate additional controls."

    return {
        "retrieved_chunk_count": len(matches),
        "known_signals": signals,
        "additional_controls": controls,
        "saved_pending_controls": save_pending_controls(controls, query) if controls else [],
        "discovery_error": discovery_error,
    }
