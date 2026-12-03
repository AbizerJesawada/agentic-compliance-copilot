"""Deterministic obligation extraction with sentence-level provenance.

The extractor is deliberately conservative: it emits an obligation only when a
deontic cue is present, keeps the exact source sentence, and marks records that
lack an actor or a recognisable action for human review. Optional model
enrichment can be layered on top, but the baseline must remain inspectable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from hashlib import sha256
from typing import Iterable

from app.obligations.models import Obligation

DEONTIC = re.compile(
    r"\b(shall|must|will|is required to|are required to|required to|has to|have to|"
    r"should|recommended to|is encouraged to|may|is entitled to|is permitted(?: to)?|"
    r"are permitted(?: to)?|is allowed(?: to)?|are allowed(?: to)?|"
    r"is required (?:to|for)|are required (?:to|for)|is obligated to|are obligated to|"
    r"must not|shall not|may not|prohibited from|is prohibited from|are prohibited from|"
    r"not permitted to|is not allowed to)\b",
    re.IGNORECASE,
)
NEGATIVE = re.compile(
    r"\b(must not|shall not|may not|prohibited|not permitted|is not allowed|"
    r"is not required|are not required|under no circumstances|"
    r"no .{0,40} (?:may|shall|must))\b",
    re.IGNORECASE,
)
PERMISSIVE = re.compile(
    r"\b(may|is entitled to|is permitted|are permitted|is allowed|are allowed)\b",
    re.IGNORECASE,
)
RECOMMENDED = re.compile(r"\b(should|recommended|encouraged)\b", re.IGNORECASE)
SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9“\"(])")
BULLET = re.compile(r"^(?:[-*•]|\d+[.)]|[a-zA-Z][.)])\s+(?P<body>.+)$")
DEADLINE = re.compile(
    r"(?:within|no later than|not later than|at least every|every|for at least|"
    r"at least|no less than|after|before|for)\s+"
    r"(?P<value>\d+(?:\.\d+)?)\s*"
    r"(?P<unit>minute|hour|day|week|month|quarter|year)s?\b",
    re.IGNORECASE,
)
DEADLINE_ALT = re.compile(
    r"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>minute|hour|day|week|month|year)s?\s+"
    r"(?:of|after|from|following|prior to)\b",
    re.IGNORECASE,
)
UNDUE_DELAY = re.compile(r"\bwithout undue delay\b", re.IGNORECASE)
# "every month" and "every quarter" carry no number but are still periodic
# deadlines. They are checked before the named-period list.
EVERY_PERIOD = re.compile(
    r"\bevery\s+(?P<unit>minute|hour|day|week|month|quarter|year)\b", re.IGNORECASE,
)
PERIODIC = re.compile(
    r"\b(daily|weekly|monthly|quarterly|annually|annual|semi-annually|bi-annually)\b",
    re.IGNORECASE,
)
CONDITION = re.compile(
    r"\b(if|when|upon|after|before|unless|provided that|subject to|in the event of|"
    r"where|as required by|in accordance with|pursuant to)\b"
    r"(?P<condition>[^.;]{2,160})",
    re.IGNORECASE,
)
EXCEPTION = re.compile(
    r"\b(except|unless|other than|excluding|does not apply|not apply to|"
    r"where required by|as required by|to the extent|subject to|provided that|"
    r"with the exception of)\b"
    r"(?P<exception>[^.;]{2,160})",
    re.IGNORECASE,
)
SCOPE = re.compile(
    r"\b(?:applies?|scope(?:d)?|limited)\s+(?:only\s+)?(?:to|in)\s+(?P<scope>[^.;]{2,140})",
    re.IGNORECASE,
)
JURISDICTION = re.compile(
    r"\b(European Union|EU|United States|US|Canada|Australia|India|United Kingdom|UK|"
    r"Singapore|Japan|Brazil|California|GDPR|CCPA|HIPAA|SOX)\b",
    re.IGNORECASE,
)
ACTION_VERBS = (
    "notify", "report", "inform", "retain", "delete", "destroy", "erase", "encrypt",
    "protect", "review", "audit", "assess", "train", "monitor", "restrict", "grant",
    "revoke", "maintain", "document", "record", "approve", "disclose", "store",
    "transmit", "update", "test", "backup", "log", "certify", "verify", "validate",
    "implement", "establish", "ensure", "conduct", "perform", "complete", "provide",
    "obtain", "consent", "dispose", "transfer", "publish", "designate", "appoint",
    "cooperate", "respond", "investigate", "remediate", "mitigate", "segregate",
    "terminate", "suspend", "renew", "escalate", "classify", "label", "anonymise",
    "anonymize", "pseudonymise", "pseudonymize", "minimise", "minimize",
    "preserve", "include", "change", "lock", "enable", "share", "assist", "use",
    "have", "apply", "assign", "limit", "purge", "remove", "return", "send",
    "submit", "support", "track", "secure", "restore", "recover", "communicate",
    "consult", "cooperate", "facilitate", "refrain", "avoid", "prohibit",
    "access", "install", "bypass", "download", "distribute", "process",
)
ACTION_MAP = {
    "inform": "notify", "notification": "notify", "alert": "notify",
    "erase": "delete", "destroy": "delete", "purge": "delete", "disposal": "delete",
    "dispose": "delete", "retention": "retain",
    "encrypt": "protect", "encryption": "protect", "secure": "protect",
    "audit": "review", "inspect": "review", "examine": "review",
    "certify": "attest", "attestation": "attest",
    "validate": "verify", "check": "verify",
    "minimise": "minimize", "anonymise": "anonymize", "pseudonymise": "pseudonymize",
}
UNIT_HOURS = {
    "minute": 1 / 60, "hour": 1, "day": 24, "week": 168,
    "month": 720, "quarter": 2160, "year": 8760,
}
PERIOD_HOURS = {
    "daily": 24, "weekly": 168, "monthly": 720, "quarterly": 2160,
    "annually": 8760, "annual": 8760, "semi-annually": 4320, "bi-annually": 4320,
}


@dataclass(frozen=True)
class Sentence:
    text: str
    start_line: int
    end_line: int
    context: str | None = None


def sentences_with_lines(text: str) -> list[Sentence]:
    """Split a document into sentences while preserving list-item context.

    A bullet list inherits the deontic lead-in above it: ``Users must not:``
    followed by ``- Share passwords`` is a prohibition even though the bullet
    itself contains no modal verb. The lead-in is carried as ``context`` so the
    quote stays verbatim while actor and modality remain recoverable.
    """
    result: list[Sentence] = []
    pending: str | None = None
    for number, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            pending = None
            continue
        bullet = BULLET.match(line)
        if bullet and pending:
            result.append(Sentence(
                bullet.group("body").strip(), number, number, context=pending,
            ))
            continue
        if line.endswith(":") and DEONTIC.search(line):
            pending = line.rstrip(":").strip()
            continue
        pending = None
        for sentence in SENTENCE_BOUNDARY.split(line):
            sentence = sentence.strip()
            if sentence:
                result.append(Sentence(sentence, number, number))
    return result


def _normalise(text: str) -> str:
    return " ".join(text.split())


def _actor(sentence: str, cue: re.Match) -> str | None:
    prefix = sentence[:cue.start()].strip(" ,;:-")
    prefix = re.sub(
        r"^(?:and|or|but|however|additionally|furthermore|moreover|also|then|"
        r"in addition|as such|accordingly)\b[ ,]*",
        "", prefix, flags=re.IGNORECASE,
    )
    if not prefix:
        return None
    words = prefix.split()
    if len(words) > 10:
        words = words[-8:]
    candidate = " ".join(words).strip(" ,;:-")
    candidate = re.sub(r"^(?:the|a|an|each|all|any|every|such|this|these|those)\s+", "", candidate,
                       flags=re.IGNORECASE)
    if len(candidate) < 2 or len(candidate) > 80:
        return None
    return candidate


def _action_from_words(words: list[str]) -> tuple[str, str | None]:
    lowered = [re.sub(r"[^a-z]", "", word.lower()) for word in words]
    for index, word in enumerate(lowered):
        if word in ACTION_VERBS:
            action = word
            object_words = words[index + 1:index + 7]
            object_text = " ".join(object_words).strip(" ,;:-")
            object_text = re.split(
                r"\b(?:within|no later than|not later than|for at least|at least|"
                r"no less than|if|when|upon|unless|except|where required|as required|"
                r"subject to|pursuant to|in accordance with|in order to|to the extent|"
                r"as required|after|before|annually|annual|quarterly|monthly|weekly|"
                r"daily|every)\b",
                object_text, maxsplit=1, flags=re.IGNORECASE,
            )[0].strip(" ,;:-.")
            object_text = re.sub(r"^(?:the|a|an)\s+", "", object_text, flags=re.IGNORECASE)
            return action, object_text or None
    # Fallback: the first content word.
    for word in words:
        cleaned = re.sub(r"[^A-Za-z-]", "", word)
        if len(cleaned) >= 3 and cleaned.lower() not in {"the", "and", "for", "with", "that", "this"}:
            return cleaned.lower(), " ".join(words[1:5]).strip(" ,;:-") or None
    return "comply", None


def _action(sentence: str, cue: re.Match) -> tuple[str, str | None]:
    rest = sentence[cue.end():].strip(" ,;:-")
    # "must not close ..." leaves a negation particle in front of the verb. It
    # is not the action, so it is removed before the verb scan.
    rest = re.sub(
        r"^(?:not|never|also|only|immediately|promptly|first|then)\b\s*", "",
        rest, count=1, flags=re.IGNORECASE,
    )
    return _action_from_words(rest.split())


def _action_from_text(text: str) -> tuple[str, str | None]:
    return _action_from_words(text.split())


def _deadline(sentence: str) -> tuple[str | None, float | None, str | None, float | None]:
    undue = UNDUE_DELAY.search(sentence)
    if undue:
        return undue.group(0), None, "undue_delay", None
    for pattern in (DEADLINE, DEADLINE_ALT):
        match = pattern.search(sentence)
        if match:
            value = float(match.group("value"))
            unit = match.group("unit").lower()
            return match.group(0), value, unit, value * UNIT_HOURS.get(unit, 0)
    periodic = EVERY_PERIOD.search(sentence)
    if periodic:
        unit = periodic.group("unit").lower()
        return periodic.group(0), None, unit, UNIT_HOURS.get(unit)
    periodic = PERIODIC.search(sentence)
    if periodic:
        period = periodic.group(1).lower()
        return periodic.group(0), None, period, PERIOD_HOURS.get(period)
    return None, None, None, None


def _scope(sentence: str) -> str | None:
    match = SCOPE.search(sentence)
    if match:
        return _normalise(match.group("scope"))[:160]
    jurisdiction = JURISDICTION.search(sentence)
    if jurisdiction:
        return jurisdiction.group(1)
    return None


def _condition(sentence: str) -> str | None:
    match = CONDITION.search(sentence)
    return _normalise(match.group("condition"))[:160] if match else None


def _exception(sentence: str) -> str | None:
    match = EXCEPTION.search(sentence)
    return _normalise(match.group("exception"))[:160] if match else None


def _modality(sentence: str) -> str:
    if NEGATIVE.search(sentence):
        return "prohibited"
    if RECOMMENDED.search(sentence):
        return "recommended"
    mandatory = re.search(
        r"\b(?:must|shall|will)\b|\b(?:is|are)\s+required\s+(?:to|for)\b",
        sentence, re.IGNORECASE,
    )
    if PERMISSIVE.search(sentence) and not mandatory:
        return "permissive"
    return "mandatory"


def extract_obligations(document: dict) -> list[Obligation]:
    document_id = document["id"]
    document_name = document.get("name") or document.get("original_filename") or document_id
    obligations: list[Obligation] = []
    seen: set[str] = set()
    for sentence in sentences_with_lines(document.get("text", "")):
        if sentence.context:
            cue = DEONTIC.search(sentence.context)
            if not cue:
                continue
            quote = _normalise(sentence.text)
            if len(quote) < 8 or quote in seen:
                continue
            seen.add(quote)
            actor = _actor(sentence.context, cue)
            action, object_text = _action_from_text(sentence.text)
            modality = _modality(sentence.context)
            analysis_text = f"{sentence.context} {sentence.text}"
        else:
            cue = DEONTIC.search(sentence.text)
            if not cue:
                continue
            quote = _normalise(sentence.text)
            if len(quote) < 20 or quote in seen:
                continue
            seen.add(quote)
            actor = _actor(sentence.text, cue)
            action, object_text = _action(sentence.text, cue)
            modality = _modality(sentence.text)
            analysis_text = sentence.text
        if action in {"complete", "conduct", "perform"}:
            lowered = analysis_text.lower()
            if "training" in lowered:
                action = "train"
            elif "assessment" in lowered or "assessment" in (object_text or "").lower():
                action = "assess"
            elif "review" in lowered:
                action = "review"
            elif "audit" in lowered:
                action = "audit"
        deadline, value, unit, hours = _deadline(analysis_text)
        condition = _condition(analysis_text)
        exception = _exception(analysis_text)
        scope = _scope(analysis_text)
        confidence = 0.45 + 0.15
        if actor:
            confidence += 0.1
        if action and action != "comply":
            confidence += 0.1
        if deadline or condition:
            confidence += 0.1
        if scope or exception:
            confidence += 0.05
        if sentence.context:
            confidence -= 0.05
        confidence = round(min(0.95, confidence), 2)
        identifier = sha256(f"{document_id}:{quote}".encode("utf-8")).hexdigest()[:16]
        obligations.append(Obligation(
            id=f"obl_{identifier}",
            document_id=document_id,
            document_name=document_name,
            quote=quote,
            start_line=sentence.start_line,
            end_line=sentence.end_line,
            modality=modality,
            actor=actor,
            action=action,
            object=object_text,
            deadline=deadline,
            deadline_value=value,
            deadline_unit=unit,
            deadline_hours=hours,
            condition=condition,
            exception=exception,
            scope=scope,
            context=sentence.context,
            confidence=confidence,
            needs_review=not actor or action == "comply" or confidence < 0.6,
        ))
    return obligations


def canonical_action(action: str | None) -> str:
    value = (action or "").lower().strip()
    return ACTION_MAP.get(value, value)
