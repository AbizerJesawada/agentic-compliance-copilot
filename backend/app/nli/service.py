"""Evidence-aware NLI aggregation and calibrated abstention."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from app.nli.model import NLIUnavailable, NLIPrediction, classify_pairs


@dataclass(frozen=True)
class PassageJudgment:
    passage_id: str
    relation: str
    support: float
    contradiction: float
    neutral: float
    confidence: float


@dataclass(frozen=True)
class EvidenceVerdict:
    finding: str
    confidence: float
    judgments: list[PassageJudgment]
    rationale: str


def judge_passages(
    claim: str,
    passages: Sequence[dict],
    *,
    entailment_threshold: float = 0.60,
    contradiction_threshold: float = 0.70,
) -> EvidenceVerdict:
    """Classify each passage independently, then aggregate conservatively.

    A single strong contradiction dominates support. Two independent supporting
    passages are required before the aggregate finding is ``supported``; a
    single support yields ``potential_support`` and should be reviewed.
    """
    if not passages:
        return EvidenceVerdict("insufficient_evidence", 0.0, [], "No candidate passages.")
    try:
        predictions = classify_pairs([(row["text"], claim) for row in passages])
    except NLIUnavailable as error:
        raise NLIUnavailable(str(error)) from error

    judgments: list[PassageJudgment] = []
    for row, prediction in zip(passages, predictions):
        relation = "insufficient"
        if prediction.contradiction >= contradiction_threshold:
            relation = "contradicts"
        elif prediction.entailment >= entailment_threshold:
            relation = "supports"
        judgments.append(PassageJudgment(
            passage_id=str(row.get("id", "")),
            relation=relation,
            support=prediction.entailment,
            contradiction=prediction.contradiction,
            neutral=prediction.neutral,
            confidence=prediction.confidence,
        ))

    contradictions = [item for item in judgments if item.relation == "contradicts"]
    supports = [item for item in judgments if item.relation == "supports"]
    if contradictions:
        strongest = max(contradictions, key=lambda item: item.contradiction)
        return EvidenceVerdict(
            "contradicted",
            round(strongest.contradiction, 4),
            judgments,
            f"{len(contradictions)} passage(s) contradict the claim; strongest probability "
            f"{strongest.contradiction:.2f}.",
        )
    if len(supports) >= 2:
        score = sum(item.support for item in supports[:3]) / min(3, len(supports))
        return EvidenceVerdict(
            "supported",
            round(score, 4),
            judgments,
            f"{len(supports)} independent passages support the claim.",
        )
    if supports:
        return EvidenceVerdict(
            "potential_support",
            round(supports[0].support, 4),
            judgments,
            "One passage supports the claim; a second independent source is required.",
        )
    return EvidenceVerdict(
        "insufficient_evidence",
        round(max(item.neutral for item in judgments), 4),
        judgments,
        "No passage crossed the calibrated support or contradiction threshold.",
    )


def contradiction_score(premise: str, hypothesis: str) -> float:
    prediction: NLIPrediction = classify_pairs([(premise, hypothesis)])[0]
    return prediction.contradiction


def entailment_score(premise: str, hypothesis: str) -> float:
    prediction: NLIPrediction = classify_pairs([(premise, hypothesis)])[0]
    return prediction.entailment
