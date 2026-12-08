"""Tool registry for the evidence agent.

Tools are plain callables with a typed contract. The registry records failures
instead of raising so the agent can observe a failed step and adapt, which is
the behaviour we want from an autonomous loop.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from threading import BoundedSemaphore
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Callable

from app.core.config import settings
from app.services.answer_grounding import lexical_contradiction, lexical_support
from app.services.document_registry import get_document

MAX_DOCUMENT_BYTES = 120_000
# A timed-out read-only tool may finish in the background; never create an
# unbounded queue of those calls. Python threads cannot be forcibly cancelled.
_TOOL_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="evidence-tool")
_TOOL_SLOTS = BoundedSemaphore(4)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    run: Callable[..., dict]


def search_documents(query: str, top_k: int = 6) -> dict:
    from app.services.hybrid_retriever import hybrid_search

    result = hybrid_search(query=query, top_k=top_k)
    return {
        "query": query,
        "matches": [
            {
                "id": match.get("id"),
                "text": match.get("text", ""),
                "metadata": match.get("metadata") or {},
                "distance": match.get("distance"),
                "score": match.get("rrf_score"),
            }
            for match in result.get("matches", [])
        ],
    }


def read_document(document_id: str) -> dict:
    record = get_document(document_id)
    if record is None:
        raise ValueError("Document not found.")
    path = Path(record.get("extracted_text_path") or "")
    if not path.is_file():
        raise ValueError("Document text is unavailable.")
    with path.open("rb") as source:
        data = source.read(MAX_DOCUMENT_BYTES + 1)
    if len(data) > MAX_DOCUMENT_BYTES:
        raise ValueError("Document exceeds the analysis limit.")
    return {
        "id": document_id,
        "name": record.get("original_filename"),
        "text": data.decode("utf-8"),
    }


def verify_claim(claim: str, passage: str) -> dict:
    """Verify a claim against one passage.

    Uses the cross-encoder when NLI is enabled and the model is available;
    otherwise falls back to transparent lexical support so the step never fails
    silently.
    """
    if settings.nli_enabled:
        try:
            from app.nli.model import classify_pair
            prediction = classify_pair(passage, claim)
            return {
                "method": "nli",
                "relation": prediction.label,
                "support": prediction.entailment,
                "contradiction": prediction.contradiction,
                "confidence": prediction.confidence,
            }
        except Exception:
            pass
    support = lexical_support(claim, passage)
    contradiction = lexical_contradiction(claim, passage)
    # Verify each passage independently. Averaging a supporting clause and a
    # conflicting clause into one bag hides exactly the disagreement that
    # matters, so take the strongest signal from any segment.
    for segment in (part.strip() for part in passage.splitlines()):
        if not segment:
            continue
        support = max(support, lexical_support(claim, segment))
        contradiction = max(contradiction, lexical_contradiction(claim, segment))
    relation = (
        "contradicts" if contradiction >= 0.6
        else "supports" if support >= 0.5
        else "insufficient"
    )
    return {
        "method": "lexical",
        "relation": relation,
        "support": round(support, 4),
        "contradiction": round(contradiction, 4),
        "confidence": round(max(support, contradiction), 4),
    }


class ToolRegistry:
    def __init__(self, tools: list[Tool] | None = None):
        self._tools = {tool.name: tool for tool in (tools or default_tools())}

    def names(self) -> list[str]:
        return sorted(self._tools)

    def call(self, name: str, arguments: dict, *, timeout_seconds: float | None = None) -> dict:
        if timeout_seconds is not None:
            if timeout_seconds <= 0 or not _TOOL_SLOTS.acquire(blocking=False):
                return {"ok": False, "error": "Tool deadline or concurrency budget exhausted.", "timed_out": True}
            try:
                future = _TOOL_POOL.submit(self.call, name, arguments)
            except Exception:
                _TOOL_SLOTS.release()
                raise
            future.add_done_callback(lambda _: _TOOL_SLOTS.release())
            try:
                return future.result(timeout=timeout_seconds)
            except FutureTimeout:
                future.cancel()
                return {"ok": False, "error": "Tool deadline exceeded.", "timed_out": True,
                        "duration_ms": round(timeout_seconds * 1000, 2)}
        tool = self._tools.get(name)
        if tool is None:
            return {"ok": False, "error": f"Unknown tool {name!r}."}
        started = perf_counter()
        try:
            data = tool.run(**arguments)
            return {
                "ok": True,
                "data": data,
                "duration_ms": round((perf_counter() - started) * 1000, 2),
            }
        except Exception as error:  # observed by the agent, not swallowed
            return {
                "ok": False,
                "error": f"{type(error).__name__}: {error}",
                "duration_ms": round((perf_counter() - started) * 1000, 2),
            }


def default_tools() -> list[Tool]:
    return [
        Tool("search", "Hybrid search over indexed compliance documents.", search_documents),
        Tool("read_document", "Read the extracted text of a registered document.", read_document),
        Tool("verify", "Check whether a passage supports a claim.", verify_claim),
    ]
