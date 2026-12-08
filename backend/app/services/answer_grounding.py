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


QUANTITY = re.compile(
    r"\b(\d+(?:\.\d+)?)\s*[- ]?\s*(minutes?|hours?|days?|weeks?|months?|years?|%)\b",
    re.IGNORECASE,
)
QUALIFIER = re.compile(r"\b(?:unless|except|only|provided that|subject to|if|when|until|before|after)\b", re.I)
CAPITALIZED = re.compile(r"\b[A-Z][a-zA-Z]{2,}\b")
NAMED_SCOPE = re.compile(r"\b(?:in|outside|within|for)\s+(?:the\s+)?([A-Z][A-Za-z]*(?:\s+[A-Z][A-Za-z]*){0,3})\b")
ACTOR_ROLES = {"controller", "processor", "vendor", "supplier", "employee", "officer", "manager", "administrator", "auditor", "reviewer", "operator", "customer", "provider", "contractor"}
MODAL_BOUNDARY = re.compile(r"\b(?:must|shall|may|should)\b", re.I)
UNIT_FACTORS = {"minute": 1, "hour": 60, "day": 1440, "week": 10080}


def _quantities(text: str) -> set[tuple[float, str]]:
    result = set()
    for number, unit in QUANTITY.findall(CITATION.sub("", text)):
        unit = unit.lower().rstrip("s")
        factor = UNIT_FACTORS.get(unit)
        result.add((float(number) * (factor or 1), "minute" if factor else unit))
    return result


def _active_actor(text: str) -> set[str]:
    parts = MODAL_BOUNDARY.split(text, maxsplit=1)
    if len(parts) != 2 or re.match(r"\s*(?:not\s+)?be\b", parts[1], re.I):
        return set()  # Do not invent an actor for a passive sentence.
    return _content_words(parts[0]) & ACTOR_ROLES


def critical_mismatch(claim: str, evidence: str) -> str | None:
    """Conservative veto, not an entailment model. Compare individual clauses.

    Citation numbers are never evidence. Exact quotations are safe from this
    veto; paraphrases must preserve quantities, polarity and material qualifiers.
    """
    clean = CITATION.sub("", claim).strip().rstrip(".!?")
    if " ".join(clean.lower().split()) == " ".join(evidence.lower().strip().rstrip(".!?").split()):
        return None
    claim_quantities, source_quantities = _quantities(clean), _quantities(evidence)
    if claim_quantities and not claim_quantities <= source_quantities:
        return "quantity or unit is not supported"
    # Bare numbers (counts, percentages, monetary values) must also be sourced.
    bare_claim = set(NUMBER.findall(QUANTITY.sub("", clean)))
    bare_source = set(NUMBER.findall(QUANTITY.sub("", evidence)))
    if not bare_claim <= bare_source:
        return "number is not supported"
    if bool(NEGATION.search(clean)) != bool(NEGATION.search(evidence)):
        return "polarity or exception differs"
    source_qualifiers = {match.group().lower() for match in QUALIFIER.finditer(evidence)}
    claim_qualifiers = {match.group().lower() for match in QUALIFIER.finditer(clean)}
    if not source_qualifiers <= claim_qualifiers:
        return "source condition, exception or temporal direction was changed or omitted"
    evidence_words = _content_words(evidence)
    for word in CAPITALIZED.findall(clean):
        if word.lower() not in STOPWORDS and stem(word) not in evidence_words:
            return "named entity or capitalized subject is not supported"
    normalized_claim = " ".join(clean.lower().split())
    for scope in NAMED_SCOPE.findall(evidence):
        if not re.search(r"\b" + re.escape(scope.lower()) + r"\b", normalized_claim):
            return "named source scope was changed or omitted"
    claim_actor, evidence_actor = _active_actor(clean), _active_actor(evidence)
    if len(claim_actor) == len(evidence_actor) == 1 and claim_actor != evidence_actor:
        return "obligation actor or recipient direction differs"
    if OBLIGATION.search(clean) and PERMISSION.search(evidence) and not OBLIGATION.search(evidence):
        return "permission was promoted to obligation"
    if PERMISSION.search(clean) and OBLIGATION.search(evidence) and not PERMISSION.search(evidence):
        return "obligation was changed to permission"
    return None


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
    minimum_score: float = 0.7,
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
            if sentence == ABSTENTION or sentence.startswith("#"):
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

        # Never combine unrelated sentences into a bag of words that can
        # accidentally support a fabricated composite claim.
        candidates = [
            part.strip()
            for value in valid
            for part in SENTENCE_BOUNDARY.split(sources[value - 1].get("text") or "")
            if part.strip()
        ]
        score, reason = 0.0, "no supporting passage"
        for passage in candidates:
            lexical = lexical_support(sentence, passage)
            mismatch = critical_mismatch(sentence, passage)
            candidate_score = 0.0 if mismatch else lexical
            candidate_reason = mismatch or "lexical overlap; critical facts preserved"
            if use_nli and not mismatch:
                nli = _nli_support(sentence, passage)
                if nli is not None:
                    supported, entailment = nli
                    candidate_score = max(lexical, entailment) if supported else 0.0
                    candidate_reason = f"nli entailment {entailment:.2f}"
                else:
                    candidate_reason += "; NLI unavailable (lexical fallback)"
            if candidate_score > score or reason == "no supporting passage":
                score, reason = candidate_score, candidate_reason
        supported = score >= minimum_score and not any(value not in valid for value in citations)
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
        or bool(report.unsupported_sentences)
        or bool(report.invalid_citations)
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
