"""Obligation graph edges: exceptions, conditions, and dependencies.

Extraction produces obligation nodes. Auditors also need the relationships
between them: which exception narrows which duty, which condition triggers it,
and which prerequisite must happen first. This module builds those edges with
verbatim provenance so every relationship can be reviewed.

The edge builder is deliberately conservative. A false dependency edge sends an
auditor to the wrong clause, which is worse than a missing edge that the review
queue can surface. Every edge therefore needs an explicit linguistic cue plus
shared subject matter, not merely a shared actor or document.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from hashlib import sha256

from app.obligations.extract import (
    ACTION_MAP,
    CONDITION,
    canonical_action,
    sentences_with_lines,
)
from app.obligations.models import Obligation

DEPENDENCY = re.compile(r"\b(?:before|prior to)\b", re.IGNORECASE)
INTERNAL_EXCEPTION = re.compile(
    r"\b(?:unless|except|other than|with the exception of|excluding)\b",
    re.IGNORECASE,
)
EXTERNAL_EXCEPTION = re.compile(
    r"\b(?:not required|does not apply|do not apply|except|unless|"
    r"with the exception of|other than)\b",
    re.IGNORECASE,
)
BEFORE_CLAUSE = re.compile(
    r"\b(?:before|prior to)\b(?P<clause>[^.;]{2,180})", re.IGNORECASE,
)
NUMBER = re.compile(r"\b\d+(?:\.\d+)?\b")
STOP = {
    "the", "a", "an", "and", "or", "of", "to", "in", "for", "on", "with", "by",
    "from", "that", "this", "these", "those", "shall", "must", "will", "may",
    "should", "be", "is", "are", "was", "were", "as", "at", "it", "its", "their",
    "such", "any", "all", "each", "other", "within", "after", "before", "under",
    "where", "when", "upon", "unless", "except", "required", "into", "not",
    "also", "been", "being", "has", "have", "had", "who", "whom", "which",
    "would", "could", "there", "here", "than", "then", "only", "more", "most",
}

# Gerunds and inflections that appear in prerequisite clauses. Mapping them to
# canonical actions lets "before destroying records" attach to a delete duty.
GERUND_ACTIONS = {
    "destroying": "delete", "destroy": "delete", "deleting": "delete",
    "delete": "delete", "erasing": "delete", "erase": "delete",
    "retaining": "retain", "retain": "retain",
    "notifying": "notify", "notify": "notify", "informing": "notify",
    "reviewing": "review", "review": "review",
    "obtaining": "obtain", "obtain": "obtain",
    "revoking": "revoke", "revoke": "revoke",
    "sharing": "share", "share": "share",
    "engaging": "engage", "engage": "engage",
    "sending": "notify", "sent": "notify",
    "transferring": "transfer", "transfer": "transfer",
    "disclosing": "disclose", "disclose": "disclose",
    "approving": "approve", "approve": "approve",
    "assessing": "assess", "assess": "assess",
    "implementing": "implement", "implement": "implement",
    "training": "train", "train": "train",
    "testing": "test", "test": "test",
    "backing": "backup", "backup": "backup",
}


def _tokens(text: str | None) -> set[str]:
    if not text:
        return set()
    return {
        word[:-1] if word.endswith("s") and len(word) > 3 else word
        for word in re.findall(r"[a-z]{3,}", text.lower())
        if word not in STOP
    }


def _idf_weights(token_sets: list[set[str]]) -> dict[str, float]:
    frequencies = Counter(token for row in token_sets for token in row)
    total = max(1, len(token_sets))
    return {
        token: math.log1p((total - count + 0.5) / (count + 0.5))
        for token, count in frequencies.items()
    }


def _prefix_match(left: str, right: str) -> bool:
    if left == right:
        return True
    if len(left) < 5 or len(right) < 5:
        return False
    return left[:5] == right[:5]


def _weighted_overlap(
    left: set[str],
    right: set[str],
    weights: dict[str, float],
) -> tuple[float, int]:
    """Return (normalised IDF overlap, count of shared specific tokens)."""
    shared = left & right
    total = max(1e-9, sum(weights.get(token, 1.0) for token in left))
    score = sum(weights.get(token, 1.0) for token in shared) / total
    specific = sum(1 for token in shared if weights.get(token, 1.0) >= 1.0)
    return score, specific


def _edge_id(source: str, target: str, kind: str) -> str:
    raw = f"{source}:{target}:{kind}"
    return "edge_" + sha256(raw.encode("utf-8")).hexdigest()[:16]


def _edge(
    source: Obligation,
    target_quote: str,
    kind: str,
    rationale: str,
    confidence: float,
    target_id: str | None = None,
) -> dict:
    if target_id is None:
        target_id = "clause_" + sha256(target_quote.encode("utf-8")).hexdigest()[:16]
    return {
        "id": _edge_id(source.id, target_id, kind),
        "kind": kind,
        "source_id": source.id,
        "source_quote": source.quote,
        "target_id": target_id,
        "target_quote": target_quote,
        "document_id": source.document_id,
        "rationale": rationale,
        "confidence": round(confidence, 4),
    }


def _best_external_exception(
    obligation: Obligation,
    sentences: list[str],
    weights: dict[str, float],
    other_obligation_quotes: set[str],
) -> str | None:
    """Find a separate sentence that narrows this obligation.

    Only explicit carve-outs qualify. A shared actor is not enough: the carve-out
    must also share the object of the duty, measured with IDF so rare words such
    as "supervisory authority" outweigh generic words such as "data".

    Sentences that are themselves obligations are excluded: a separate duty is a
    sibling clause, not a carve-out of this one, even when it shares vocabulary.
    """
    obligation_tokens = _tokens(obligation.quote)
    best_score, best_specific, best_quote = 0.0, 0, None
    for sentence in sentences:
        if sentence == obligation.quote or sentence in other_obligation_quotes:
            continue
        if not EXTERNAL_EXCEPTION.search(sentence):
            continue
        if not re.search(r"\b(?:not required|does not apply|do not apply|except|unless)\b",
                         sentence, re.IGNORECASE):
            continue
        score, specific = _weighted_overlap(obligation_tokens, _tokens(sentence), weights)
        if score > best_score or (score == best_score and specific > best_specific):
            best_score, best_specific, best_quote = score, specific, sentence
    if best_quote and best_score >= 0.30 and best_specific >= 2:
        return best_quote
    return None


def _dependency_action(clause: str) -> str | None:
    for word in re.findall(r"[a-z]+", clause.lower()):
        if word in GERUND_ACTIONS:
            return GERUND_ACTIONS[word]
        if word in ACTION_MAP:
            return ACTION_MAP[word]
    return None


def _best_dependency_target(
    obligation: Obligation,
    group: list[Obligation],
    weights: dict[str, float],
) -> Obligation | None:
    match = BEFORE_CLAUSE.search(obligation.quote)
    if not match:
        return None
    clause = match.group("clause")
    clause_tokens = _tokens(clause)
    clause_action = _dependency_action(clause)
    clause_numbers = set(NUMBER.findall(clause))
    best_rank: tuple | None = None
    best: Obligation | None = None
    for candidate in group:
        if candidate.id == obligation.id:
            continue
        score, specific = _weighted_overlap(
            clause_tokens, _tokens(candidate.quote), weights,
        )
        score *= 2.0
        if clause_action and clause_action == canonical_action(candidate.action):
            score += 1.5
        if clause_numbers and clause_numbers & set(NUMBER.findall(candidate.quote)):
            score += 1.0
        # The prerequisite may name the same object with a different verb
        # ("before the team provisions accounts" versus "must grant account
        # access"). A distinctive shared object token is strong evidence when
        # the clause verb is unknown or agrees with the candidate.
        shared_object = clause_tokens & _tokens(candidate.object)
        if (
            shared_object
            and any(weights.get(token, 1.0) >= 1.0 for token in shared_object)
            and (clause_action is None or clause_action == canonical_action(candidate.action))
        ):
            score += 1.0
        # Prerequisites usually appear before the duty that references them.
        if candidate.start_line <= obligation.start_line:
            score += 0.15
        # A prerequisite names a duty to be performed; a prohibition is not a
        # duty, so it is a weaker attachment target.
        if candidate.modality == "prohibited":
            score -= 0.3
        # A prerequisite attaches to a duty, not to a carve-out prohibition.
        # When scores tie, prefer the matching action, then a non-prohibited
        # candidate, then the closest preceding clause.
        rank = (
            score,
            1 if clause_action and clause_action == canonical_action(candidate.action) else 0,
            0 if candidate.modality == "prohibited" else 1,
            candidate.start_line if specific > 0 else 0,
        )
        if best is None or rank > best_rank:
            best, best_rank = candidate, rank
    if best is None or best_rank[0] < 1.2:
        return None
    return best


def build_edges(obligations: list[Obligation], documents: list[dict]) -> list[dict]:
    if not obligations:
        return []
    document_text = {document["id"]: document.get("text", "") for document in documents}
    by_document: dict[str, list[Obligation]] = defaultdict(list)
    for obligation in obligations:
        by_document[obligation.document_id].append(obligation)

    edges: list[dict] = []
    for document_id, group in by_document.items():
        sentences = [sentence.text for sentence in sentences_with_lines(document_text.get(document_id, ""))]
        weights = _idf_weights([_tokens(sentence) for sentence in sentences])
        other_quotes = {item.quote for item in group}
        for obligation in group:
            has_dependency = bool(DEPENDENCY.search(obligation.quote))
            has_internal_exception = bool(INTERNAL_EXCEPTION.search(obligation.quote))

            # A "before ..." prerequisite is the more actionable relationship.
            # When both cues are present the exception usually restates the
            # timing, so emitting both would double-count one clause.
            if has_dependency:
                target = _best_dependency_target(obligation, group, weights)
                if target is not None:
                    edges.append(_edge(
                        obligation,
                        target.quote,
                        "dependency",
                        "The obligation depends on the referenced prerequisite; the "
                        "prerequisite must be evidenced before this duty is assessed.",
                        0.78,
                        target_id=target.id,
                    ))
                else:
                    edges.append(_edge(
                        obligation,
                        obligation.quote,
                        "dependency",
                        "The obligation contains an internal precondition; evidence "
                        "must show the precondition was satisfied.",
                        0.62,
                    ))
            elif has_internal_exception:
                edges.append(_edge(
                    obligation,
                    obligation.quote,
                    "exception",
                    "The obligation carries an internal exception; evidence must "
                    "show the exception was not triggered or was applied consistently.",
                    0.80,
                ))
            else:
                target_quote = _best_external_exception(
                    obligation, sentences, weights, other_quotes,
                )
                if target_quote:
                    edges.append(_edge(
                        obligation,
                        target_quote,
                        "exception",
                        "A separate carve-out narrows this obligation; evidence must "
                        "show the carve-out was not triggered or was applied consistently.",
                        0.76,
                    ))

            if obligation.condition and not has_dependency:
                # "unless ..." is the exception cue itself; emitting a condition
                # edge for the same phrase would double-count one relationship.
                cue = CONDITION.search(obligation.quote)
                cue_word = (cue.group(1) or "").lower() if cue else ""
                if not (has_internal_exception and cue_word in {"unless", "except"}):
                    edges.append(_edge(
                        obligation,
                        obligation.quote,
                        "condition",
                        "The obligation is triggered by the stated condition; evidence "
                        "must establish that the condition occurred.",
                        0.66,
                    ))

    unique: dict[str, dict] = {}
    for edge in edges:
        unique.setdefault(edge["id"], edge)
    return sorted(unique.values(), key=lambda item: (item["document_id"], item["kind"], item["source_id"]))
