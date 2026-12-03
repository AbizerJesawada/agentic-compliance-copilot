"""Citation enforcement and answer grounding.

Every generated sentence that makes a claim must cite at least one retrieved
source using ``[n]`` markers that refer to the numbered context. The verifier
checks that the markers exist, that they point at a real source, and (when
enabled) that the cited passage actually entails the sentence using a
cross-encoder NLI model. Unsupported sentences lower the grounding score; an
answer with no valid citations is never reported as high confidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.core.config import settings

CITATION = re.compile(r"\[(\d{1,2})\]")
SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+")
CONTENT_WORD = re.compile(r"\b[a-zA-Z]{3,}\b")
STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "are", "was", "were",
    "has", "have", "had", "not", "but", "you", "your", "its", "their", "they",
    "based", "according", "context", "document", "documents", "provided",
    "must", "shall", "should", "will", "would", "may", "might", "can", "could",
    "any", "all", "each", "such", "also", "than", "then", "when", "where",
    "which", "who", "whom", "what", "how", "why", "into", "about", "upon",
    "here", "there", "these", "those", "been", "being", "does", "did", "done",
}
ABSTENTION = "I could not find relevant information in the indexed documents."


@dataclass
class SentenceVerdict:
    sentence: str
    citations: list[int]
    supported: bool
    score: float
    reason: str


@dataclass
class GroundingReport:
    citations: list[int] = field(default_factory=list)
    invalid_citations: list[int] = field(default_factory=list)
    unsupported_sentences: list[str] = field(default_factory=list)
    sentences: list[SentenceVerdict] = field(default_factory=list)
    score: float = 0.0
    method: str = "lexical"
    should_abstain: bool = False

    def as_dict(self) -> dict:
        return {
            "citations": self.citations,
            "invalid_citations": self.invalid_citations,
            "unsupported_sentences": self.unsupported_sentences,
            "sentences": [vars(sentence) for sentence in self.sentences],
            "score": round(self.score, 4),
            "method": self.method,
            "should_abstain": self.should_abstain,
        }


def stem(word: str) -> str:
    """Very light suffix stripping so ``breaches``/``breach`` and
    ``reported``/``report`` compare equal. Deliberately conservative: it never
    shortens a word below four characters.
    """
    word = word.lower()
    for suffix, replacement in (
        ("ies", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", ""),
    ):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)] + replacement
    return word


def _content_words(text: str) -> set[str]:
    return {
        stem(word) for word in CONTENT_WORD.findall(text)
        if word.lower() not in STOPWORDS
    }


def lexical_support(sentence: str, passage: str) -> float:
    claim = _content_words(sentence)
    if not claim:
        return 1.0
    evidence = _content_words(passage)
    if not evidence:
        return 0.0
    return len(claim & evidence) / len(claim)


NUMBER = re.compile(r"\b\d+(?:\.\d+)?\b")
NEGATION = re.compile(
    r"\b(?:not|no|never|without|except|unless|excluding|prohibit(?:ed)?|"
    r"shall\s+not|must\s+not|may\s+not)\b",
    re.IGNORECASE,
)
PERMISSION = re.compile(
    r"\b(?:may|permitted|allowed|entitled)\b", re.IGNORECASE,
)
OBLIGATION = re.compile(
    r"\b(?:must|shall|required|will)\b", re.IGNORECASE,
)


def lexical_contradiction(sentence: str, passage: str) -> float:
    """Detect hard contradictions that lexical overlap alone would miss.

    A claim and a passage can share almost every word and still disagree on the
    number, polarity, or deontic force. Those are exactly the disagreements an
    auditor must not average away, so they are scored separately from support.
    """
    claim = _content_words(sentence)
    evidence = _content_words(passage)
    if not claim or not evidence:
        return 0.0
    shared = len(claim & evidence)
    overlap = shared / len(claim)
    claim_numbers = set(NUMBER.findall(sentence))
    passage_numbers = set(NUMBER.findall(passage))
    if (
        claim_numbers and passage_numbers
        and not (claim_numbers & passage_numbers)
        and shared >= 2
        and overlap >= 0.25
    ):
        return 0.8
    if overlap < 0.4:
        return 0.0
    interrogative = sentence.strip().endswith("?") or bool(
        re.match(
            r"^(?:is|are|was|were|does|do|did|can|could|may|might|must|"
            r"should|shall|will|would|what|when|where|which|who|whom|how|why)\b",
            sentence.strip(), re.IGNORECASE,
        )
    )
    if interrogative:
        # A question is not a factual assertion. Only a hard numeric conflict
        # (for example, a 24-hour limit against a 52-hour fact) contradicts it;
        # polarity and modality disagreements merely answer the question.
        return 0.0
    claim_negated = bool(NEGATION.search(sentence))
    passage_negated = bool(NEGATION.search(passage))
    if claim_negated != passage_negated:
        return 0.72
    if OBLIGATION.search(sentence) and PERMISSION.search(passage) and not OBLIGATION.search(passage):
        return 0.68
    if PERMISSION.search(sentence) and OBLIGATION.search(passage) and not PERMISSION.search(passage):
        return 0.68
    return 0.0


def _nli_support(sentence: str, passage: str) -> tuple[bool, float] | None:
    try:
        from app.nli.model import NLIUnavailable, classify_pair
        prediction = classify_pair(passage, sentence)
    except Exception:
        return None
    return prediction.entailment >= 0.5 and prediction.contradiction < 0.5, prediction.entailment


def verify_answer(
    answer: str,
    sources: list[dict],
    *,
    use_nli: bool | None = None,
    minimum_score: float = 0.5,
) -> GroundingReport:
    """Validate citations and estimate whether the answer is grounded.

    ``sources`` must be ordered like the context (source 1 at index 0) and may
    carry a ``text`` field with the passage content.
    """
    report = GroundingReport()
    answer = (answer or "").strip()
    if not answer:
        report.should_abstain = True
        return report

    use_nli = settings.nli_enabled if use_nli is None else use_nli
    report.method = "nli+lexical" if use_nli else "lexical"

    all_citations: list[int] = []
    for sentence in (part.strip() for part in SENTENCE_BOUNDARY.split(answer)):
        if not sentence:
            continue
        citations = [int(value) for value in CITATION.findall(sentence)]
        if not citations:
            # Sentences without a claim (headings, the abstention string) are ignored.
            if sentence == ABSTENTION or len(_content_words(sentence)) < 3:
                continue
            report.unsupported_sentences.append(sentence)
            report.sentences.append(SentenceVerdict(sentence, [], False, 0.0, "no citation"))
            continue

        all_citations.extend(citations)
        valid = [value for value in citations if 1 <= value <= len(sources)]
        report.invalid_citations.extend(value for value in citations if value not in valid)
        if not valid:
            report.unsupported_sentences.append(sentence)
            report.sentences.append(SentenceVerdict(sentence, citations, False, 0.0, "invalid citation"))
            continue

        passages = "\n".join(
            sources[value - 1].get("text") or "" for value in valid
        )
        lexical = lexical_support(sentence, passages)
        score = lexical
        reason = "lexical overlap"
        if use_nli:
            nli = _nli_support(sentence, passages)
            if nli is not None:
                supported, entailment = nli
                score = max(lexical, entailment) if supported else min(lexical, entailment)
                reason = f"nli entailment {entailment:.2f}"
        supported = score >= minimum_score
        report.sentences.append(SentenceVerdict(sentence, valid, supported, round(score, 4), reason))
        if not supported:
            report.unsupported_sentences.append(sentence)

    report.citations = sorted(set(all_citations))
    checked = report.sentences
    report.score = (
        sum(sentence.score for sentence in checked) / len(checked) if checked else 0.0
    )
    report.should_abstain = (
        not checked
        or not report.citations
        or report.score < minimum_score
        or len(report.unsupported_sentences) > len(checked) / 2
    )
    return report


def format_context(matches: list[dict]) -> str:
    """Numbered context whose indices match the ``[n]`` citation markers."""
    parts = []
    for index, match in enumerate(matches, start=1):
        metadata = match.get("metadata") or {}
        parts.append(
            f"[{index}] File: {metadata.get('source_path', 'unknown source')} "
            f"(chunk {metadata.get('chunk_index', '?')})\n{match.get('text', '')}"
        )
    return "\n\n".join(parts)
