import re

from app.services.answer_grounding import ABSTENTION


def build_context_from_matches(matches: list[dict]) -> str:
    context_parts = []

    for index, match in enumerate(matches, start=1):
        source = match.get("metadata", {}).get("source_path", "unknown source")
        chunk_index = match.get("metadata", {}).get("chunk_index", "unknown chunk")
        text = match.get("text", "")

        context_parts.append(
            f"[{index}] Source: {source} (chunk {chunk_index})\n{text}"
        )

    return "\n\n".join(context_parts)


def split_into_sentences(text: str) -> list[str]:
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    return [sentence.strip() for sentence in sentences if sentence.strip()]


def choose_evidence_excerpt(question: str, text: str) -> str:
    sentences = split_into_sentences(text)

    if not sentences:
        return text[:900]

    question_words = {
        word.lower()
        for word in re.findall(r"\b[a-zA-Z]{3,}\b", question)
    }

    best_index = 0
    best_score = 0

    for index, sentence in enumerate(sentences):
        sentence_words = {
            word.lower()
            for word in re.findall(r"\b[a-zA-Z]{3,}\b", sentence)
        }

        score = len(question_words.intersection(sentence_words))

        if score > best_score:
            best_score = score
            best_index = index

    start = max(0, min(best_index - 1, len(sentences) - 3))
    supporting = sentences[start:start + 3]
    return " ".join(supporting)[:900]


def remove_duplicate_matches(matches: list[dict]) -> list[dict]:
    unique_matches = []
    seen_texts = set()

    for match in matches:
        text = match.get("text", "").strip()

        if not text:
            continue

        if text in seen_texts:
            continue

        seen_texts.add(text)
        unique_matches.append(match)

    return unique_matches


def calculate_confidence(matches: list[dict]) -> str:
    if not matches:
        return "low"

    best_distance = matches[0].get("distance")

    if best_distance is None:
        return "unknown"

    if best_distance <= 0.30:
        return "high"

    if best_distance <= 0.70:
        return "medium"

    return "low"


def _sources(matches: list[dict]) -> list[dict]:
    sources = []
    for match in matches:
        metadata = match.get("metadata", {})
        sources.append({
            "chunk_id": match.get("id"),
            "source_path": metadata.get("source_path"),
            "chunk_index": metadata.get("chunk_index"),
            "document_id": metadata.get("document_id"),
            "document_version": metadata.get("document_version"),
            "document_name": metadata.get("document_name"),
            "historical": metadata.get("historical", False),
            "distance": match.get("distance"),
            "text": match.get("text", ""),
        })
    return sources


def strip_leading_heading(text: str) -> str:
    """Drop a short document title before the first paragraph.

    Extracted text often begins with ``Vendor Addendum`` on its own line. That
    line is metadata, not a claim, so removing it keeps the extractive answer
    focused on the evidence sentence.
    """
    lines = text.split("\n", 1)
    if len(lines) == 2 and lines[0].strip() and len(lines[0].split()) <= 8:
        if not re.search(r"[.!?]$", lines[0].strip()):
            remainder = lines[1].lstrip()
            if remainder:
                return remainder
    return text


def cite_sentences(text: str, marker: str = "[1]") -> str:
    """Append a citation marker inside every sentence of an extractive answer.

    The verifier requires a citation on each claim, and it splits sentences on
    terminal punctuation. The marker therefore goes before the final ``.``/``!``/
    ``?`` so it stays attached to the sentence it supports.
    """
    sentences = split_into_sentences(text)
    if not sentences:
        stripped = text.strip()
        return f"{stripped} {marker}".strip()
    cited = []
    for sentence in sentences:
        if sentence.endswith(marker):
            cited.append(sentence)
        elif sentence[-1] in ".!?":
            cited.append(f"{sentence[:-1]} {marker}{sentence[-1]}")
        else:
            cited.append(f"{sentence} {marker}")
    return " ".join(cited)


def generate_grounded_answer(question: str, matches: list[dict]) -> dict:
    matches = remove_duplicate_matches(matches)

    if not matches:
        return {
            "answer": ABSTENTION,
            "sources": [],
            "context_used": "",
            "confidence": "low",
        }

    confidence = calculate_confidence(matches)
    if confidence == "low":
        return {
            "answer": ABSTENTION,
            "sources": [],
            "context_used": "",
            "confidence": confidence,
        }

    best_text = strip_leading_heading(matches[0].get("text", ""))
    excerpt = choose_evidence_excerpt(question, best_text)
    sources = _sources(matches)

    return {
        "answer": cite_sentences(excerpt),
        "sources": sources,
        "context_used": build_context_from_matches(matches),
        "confidence": confidence,
    }
