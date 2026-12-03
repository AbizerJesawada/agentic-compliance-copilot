"""Cross-document obligation conflict detection.

Candidate pairs are blocked by canonical action and object overlap before any
model call. Deterministic checks handle deadlines, modality, and scope; an
optional NLI verifier adds semantic contradiction detection with explicit
confidence and provenance.
"""

from __future__ import annotations

import re
from itertools import combinations
from hashlib import sha256

from app.obligations.extract import canonical_action
from app.obligations.models import Obligation, ObligationConflict

STOP = {
    "the", "a", "an", "and", "or", "of", "to", "in", "for", "on", "with", "by",
    "from", "that", "this", "these", "those", "shall", "must", "will", "may",
    "should", "be", "is", "are", "was", "were", "as", "at", "it", "its", "their",
    "such", "any", "all", "each", "other", "within", "after", "before", "under",
}
MAX_PAIRS_PER_ACTION = 300

# Actions that are semantic opposites should be compared even though they are
# different canonical verbs. Deletion versus retention is the canonical
# example: "must delete within 30 days" conflicts with "may retain where
# required by law".
CONFLICT_FAMILIES = {
    "delete": "delete_retain",
    "retain": "delete_retain",
    "grant": "grant_revoke",
    "revoke": "grant_revoke",
    "disclose": "disclose_protect",
    "protect": "disclose_protect",
    "terminate": "terminate_renew",
    "renew": "terminate_renew",
}


def _conflict_family(action: str | None) -> str:
    canonical = canonical_action(action)
    return CONFLICT_FAMILIES.get(canonical, canonical)


def _tokens(text: str | None) -> set[str]:
    if not text:
        return set()
    return {
        word[:-1] if word.endswith("s") and len(word) > 3 else word
        for word in re.findall(r"[a-z]{3,}", text.lower())
        if word not in STOP
    }


def _conflict_id(left: Obligation, right: Obligation, kind: str) -> str:
    raw = ":".join(sorted((left.id, right.id))) + ":" + kind
    return "conf_" + sha256(raw.encode("utf-8")).hexdigest()[:16]


# A prohibition that is scoped to a proper subset does not contradict a general
# mandate: "approve every supplier" and "never approve a supplier that lacks a
# DPA" can both hold. These markers identify a restrictive qualifier.
_RESTRICTIVE = re.compile(
    r"\b(?:that|which|who)\s+[a-z]{2,}"  # restrictive relative clause
    r"|\bunless\b|\bexcept\b|\bwithout\b|\bwhere\b"
    r"|\bsubject\s+to\b|\bunder\b|\bpending\b"
    r"|\bonly\s+(?:if|where|when)\b",
    re.IGNORECASE,
)


def _restricted_subset(obligation: Obligation) -> bool:
    return bool(_RESTRICTIVE.search(obligation.quote))


def _same_subject(left: Obligation, right: Obligation) -> bool:
    """Two obligations only conflict if they govern the same subject matter.

    Different deadlines or modalities attached to different objects (for
    example reviewing the consent register annually versus reviewing the
    monitoring impact assessment every two years) are separate rules, not
    contradictions.

    A single shared word is not enough: "privileged access register" and
    "access matrix" share only "access", which is a generic word in an access
    control corpus. Two shared content words, or two identical object phrases,
    are required before the pair is treated as the same subject.
    """
    left_tokens, right_tokens = _tokens(left.object), _tokens(right.object)
    shared = left_tokens & right_tokens
    if len(shared) >= 2:
        return True
    if shared and left_tokens == right_tokens:
        return True
    if not left_tokens and not right_tokens:
        return len(_tokens(left.quote) & _tokens(right.quote)) >= 2
    return False


def _substantially_same_object(prohibited: Obligation, other: Obligation) -> bool:
    """Whether a prohibition governs the same object as another modality.

    A permission that adds a qualifier to the same object ("may grant access to
    auditors where required by law") is still a tension with "must not grant
    access to auditors". A permission about a different recipient ("may disclose
    contact details to the emergency services" versus "must not disclose contact
    details to mailing lists") is a separate rule. Containment of the
    prohibition's own content words captures that distinction.
    """
    prohibited_tokens = _tokens(prohibited.object)
    other_tokens = _tokens(other.object)
    if not prohibited_tokens or not other_tokens:
        return False
    shared = prohibited_tokens & other_tokens
    return len(shared) / len(prohibited_tokens) >= 0.75


def _deadline_conflict(left: Obligation, right: Obligation) -> ObligationConflict | None:
    if left.deadline_hours is None or right.deadline_hours is None:
        return None
    if abs(left.deadline_hours - right.deadline_hours) < 1e-6:
        return None
    if not _same_subject(left, right):
        return None
    if left.modality == "permissive" or right.modality == "permissive":
        severity = "medium"
    else:
        severity = "high"
    return ObligationConflict(
        id=_conflict_id(left, right, "deadline"),
        kind="deadline",
        severity=severity,
        obligation_a=left.id,
        obligation_b=right.id,
        explanation=(
            f"Different time limits for the same action: {left.deadline or 'unspecified'} "
            f"vs {right.deadline or 'unspecified'}."
        ),
        confidence=0.9,
    )


def _modality_conflict(left: Obligation, right: Obligation) -> ObligationConflict | None:
    modalities = {left.modality, right.modality}
    if len(modalities) < 2:
        return None
    if not _same_subject(left, right):
        return None
    if "prohibited" in modalities:
        prohibited = left if left.modality == "prohibited" else right
        other = right if left.modality == "prohibited" else left
        # "Must not X" against a duty or permission to X is only a contradiction
        # when both govern the same object. A narrower or qualified prohibition
        # is a carve-out of the general rule.
        if not _substantially_same_object(prohibited, other):
            return None
        if _restricted_subset(prohibited):
            return None
        return ObligationConflict(
            id=_conflict_id(left, right, "modality"),
            kind="modality",
            severity="high" if "mandatory" in modalities else "medium",
            obligation_a=left.id,
            obligation_b=right.id,
            explanation=(
                "One obligation prohibits the action while the other "
                + (
                    "requires it."
                    if "mandatory" in modalities
                    else "explicitly permits it."
                )
            ),
            confidence=0.85 if "mandatory" in modalities else 0.75,
        )
    if modalities == {"mandatory", "permissive"}:
        return ObligationConflict(
            id=_conflict_id(left, right, "modality"),
            kind="modality",
            severity="medium",
            obligation_a=left.id,
            obligation_b=right.id,
            explanation=(
                "One obligation requires the action while the other permits an "
                "exception or retention. Confirm which rule governs the data."
            ),
            confidence=0.72,
        )
    return None


def _semantic_conflicts(
    obligations: list[Obligation],
    pairs: list[tuple[Obligation, Obligation]],
) -> list[ObligationConflict]:
    from app.nli.model import NLIUnavailable
    from app.nli.service import classify_pairs

    if not pairs:
        return []
    try:
        predictions = classify_pairs([(left.quote, right.quote) for left, right in pairs])
        reverse = classify_pairs([(right.quote, left.quote) for left, right in pairs])
    except NLIUnavailable:
        return []
    conflicts = []
    for (left, right), forward, backward in zip(pairs, predictions, reverse):
        contradiction = max(forward.contradiction, backward.contradiction)
        if contradiction < 0.70:
            continue
        conflicts.append(ObligationConflict(
            id=_conflict_id(left, right, "semantic"),
            kind="semantic",
            severity="high" if contradiction >= 0.85 else "medium",
            obligation_a=left.id,
            obligation_b=right.id,
            explanation=(
                "NLI verification finds the two obligation statements contradictory "
                f"(contradiction probability {contradiction:.2f})."
            ),
            confidence=round(contradiction, 4),
            nli={
                "forward": {"contradiction": forward.contradiction, "entailment": forward.entailment},
                "reverse": {"contradiction": backward.contradiction, "entailment": backward.entailment},
            },
        ))
    return conflicts


def detect_conflicts(
    obligations: list[Obligation],
    *,
    use_nli: bool = False,
) -> list[ObligationConflict]:
    by_action: dict[str, list[Obligation]] = {}
    for obligation in obligations:
        by_action.setdefault(_conflict_family(obligation.action), []).append(obligation)

    conflicts: list[ObligationConflict] = []
    semantic_pairs: list[tuple[Obligation, Obligation]] = []
    for action, group in by_action.items():
        if len(group) < 2:
            continue
        candidates = []
        for left, right in combinations(group, 2):
            shared_object = _tokens(left.object) & _tokens(right.object)
            shared_quote = _tokens(left.quote) & _tokens(right.quote)
            same_actor = bool(left.actor and right.actor and left.actor.lower() == right.actor.lower())
            same_document = left.document_id == right.document_id
            if same_document:
                # Within one document, only review opposing modalities or
                # genuinely different limits for the same actor/object. This
                # captures "must delete within 30 days" versus "may retain
                # where required by law" without pairing unrelated clauses.
                opposing = (
                    {"mandatory", "prohibited", "permissive"} & {left.modality, right.modality}
                    and left.modality != right.modality
                )
                if not opposing and not (same_actor and len(shared_object) >= 1
                                         and left.deadline_hours is not None
                                         and right.deadline_hours is not None):
                    continue
                if not shared_object and len(shared_quote) < 2:
                    continue
            else:
                if not shared_object and not same_actor and len(shared_quote) < 2:
                    continue
                if (left.actor and right.actor and not same_actor
                        and len(shared_object) < 2 and len(shared_quote) < 3):
                    continue
                cross_action = canonical_action(left.action) != canonical_action(right.action)
                if cross_action and not same_actor and len(shared_quote) < 3:
                    # Opposite actions in different documents need a stronger
                    # shared context than two generic object words.
                    continue
            candidates.append((left, right))
        # Prioritise deadline and modality differences, then cap the pair count.
        candidates.sort(key=lambda pair: (
            pair[0].deadline_hours is None or pair[1].deadline_hours is None,
            pair[0].modality == pair[1].modality,
        ))
        for left, right in candidates[:MAX_PAIRS_PER_ACTION]:
            deadline = _deadline_conflict(left, right)
            if deadline:
                conflicts.append(deadline)
            modality = _modality_conflict(left, right)
            if modality:
                conflicts.append(modality)
            if use_nli and left.deadline_hours == right.deadline_hours and left.modality == right.modality:
                semantic_pairs.append((left, right))
    if use_nli:
        conflicts.extend(_semantic_conflicts(obligations, semantic_pairs[:200]))

    # Deduplicate while preserving the strongest explanation.
    unique: dict[str, ObligationConflict] = {}
    for conflict in conflicts:
        key = ":".join(sorted((conflict.obligation_a, conflict.obligation_b))) + conflict.kind
        current = unique.get(key)
        if current is None or conflict.confidence > current.confidence:
            unique[key] = conflict
    return sorted(unique.values(), key=lambda item: (-item.confidence, item.kind))
