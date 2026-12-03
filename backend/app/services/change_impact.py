import re
from collections import defaultdict, deque
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256


MAX_BYTES = 120_000
MAX_PASSAGES = 160
MAX_CHANGES = 40
NUMBER = re.compile(
    r"(?<![\w.,+-])([0-9]+(?:\.[0-9]+)?)\s+(minutes?|hours?|days?|weeks?|months?|years?)\b",
    re.I,
)
STOP = {
    "that", "this", "shall", "must", "should", "will", "with", "from", "within",
    "each", "their", "have", "into", "upon", "policy", "requirement", "hours",
    "hour", "minute", "minutes", "days", "day", "weeks", "week", "months", "month", "years", "year",
}
ALIASES = {
    "inform": "report", "notify": "report", "notification": "report",
    "erase": "delete", "purge": "delete", "deletion": "delete",
    "supplier": "vendor",
    "retention": "retain",
}


class ImpactLimit(ValueError):
    pass


@dataclass(frozen=True)
class Passage:
    text: str
    start_line: int
    end_line: int

    def reference(self) -> dict:
        return {
            "quote": self.text,
            "start_line": self.start_line,
            "end_line": self.end_line,
        }


def passages(text: str) -> list[Passage]:
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ImpactLimit("A document exceeds the 120,000-byte analysis limit.")
    result = []
    lines = []
    start = 0
    for number, line in enumerate(text.splitlines() + [""], 1):
        if line.strip():
            if not lines:
                start = number
            lines.append(line)
        elif lines:
            result.append(Passage("\n".join(lines), start, number - 1))
            lines.clear()
    if len(result) > MAX_PASSAGES or any(len(item.text) > 4000 for item in result):
        raise ImpactLimit("Split documents into at most 160 passages of up to 4,000 characters.")
    return result


def normalized(text: str) -> str:
    return " ".join(text.split())


def keywords(text: str) -> set[str]:
    terms = {
        token.removesuffix("s")
        for token in re.findall(r"[a-z]{4,}", text.lower())
        if token not in STOP
    }
    return terms - STOP


def canonical_terms(terms: set[str]) -> set[str]:
    return {ALIASES.get(term, term) for term in terms}


def align(old: list[Passage], new: list[Passage]) -> list[tuple[Passage | None, Passage | None]]:
    exact = defaultdict(deque)
    for index, passage in enumerate(old):
        exact[normalized(passage.text)].append(index)
    unchanged_old, unchanged_new = set(), set()
    for index, passage in enumerate(new):
        matches = exact[normalized(passage.text)]
        if matches:
            unchanged_old.add(matches.popleft())
            unchanged_new.add(index)

    before = [passage for index, passage in enumerate(old) if index not in unchanged_old]
    after = [passage for index, passage in enumerate(new) if index not in unchanged_new]
    old_terms, new_terms = [keywords(item.text) for item in before], [keywords(item.text) for item in after]
    old_rank = defaultdict(list)
    new_rank = defaultdict(list)
    for i, left in enumerate(old_terms):
        for j, right in enumerate(new_terms):
            shared = left & right
            if len(shared) >= 2:
                score = len(shared) / len(left | right)
                if score >= 0.60:
                    old_rank[i].append((score, j))
                    new_rank[j].append((score, i))

    def unique_best(options):
        ordered = sorted(options, reverse=True)
        if not ordered or (len(ordered) > 1 and ordered[0][0] - ordered[1][0] < 0.10):
            return None
        return ordered[0][1]

    changes = []
    paired = set()
    for i, passage in enumerate(before):
        j = unique_best(old_rank[i])
        if j is not None and unique_best(new_rank[j]) == i:
            changes.append((passage, after[j]))
            paired.add(j)
        else:
            changes.append((passage, None))
    changes.extend((None, passage) for j, passage in enumerate(after) if j not in paired)
    if len(changes) > MAX_CHANGES:
        raise ImpactLimit("More than 40 passages changed. Compare smaller document sections.")
    return changes


def time_limits(text: str) -> set[tuple[Fraction, str]]:
    limits = set()
    for value, unit in NUMBER.findall(text):
        amount = Fraction(value)
        unit = unit.lower().removesuffix("s")
        if unit == "hour":
            amount *= 60
            unit = "minute"
        limits.add((amount, unit))
    return limits


def analyze(before: dict, after: dict, policies: list[dict], *, expand: bool = True) -> dict:
    old_passages, new_passages = passages(before["text"]), passages(after["text"])
    if not old_passages or not new_passages:
        raise ImpactLimit("Both versions must contain extracted text.")
    indexed = [
        (policy, passage, keywords(passage.text))
        for policy in policies for passage in passages(policy["text"])
    ]
    changes = []
    for left, right in align(old_passages, new_passages):
        active = right or left
        kind = "modified" if left and right else "added" if right else "removed"
        terms = keywords(active.text)
        related = find_evidence(terms, indexed, active, right is not None)
        strategy = "direct"
        if not related and expand:
            strategy = "expanded"
            related = find_evidence(terms, indexed, active, right is not None, expand=True)
        related.sort(key=lambda evidence: (
            evidence["signal"] != "different_time_limit", -len(evidence["shared_terms"]),
            evidence["document_id"], evidence["start_line"],
        ))
        changes.append({
            "kind": kind,
            "before": left.reference() if left else None,
            "after": right.reference() if right else None,
            "evidence": related[:3],
            "omitted_evidence": max(0, len(related) - 3),
            "retrieval_pass": strategy,
        })

    def identity(document):
        return {
            "id": document["id"], "name": document["name"],
            "sha256": sha256(document["text"].encode("utf-8")).hexdigest(),
        }

    return {
        "before": identity(before),
        "after": identity(after),
        "policies": [identity(policy) for policy in policies],
        "changes": changes,
        "method": "passage_alignment_v2",
    }


def find_evidence(terms, indexed, active, compare_time, *, expand=False):
    query = canonical_terms(terms) if expand else terms
    expected = time_limits(active.text)
    related = []
    for document, passage, candidate in indexed:
        shared = query & (canonical_terms(candidate) if expand else candidate)
        # Expanded matches still require a literal topic term for corroboration.
        if len(shared) < 2 or len(shared) / len(query) < 0.40 or (expand and not terms & candidate):
            continue
        observed = time_limits(passage.text)
        different = (
            compare_time and len(expected) == len(observed) == 1
            and next(iter(expected))[1] == next(iter(observed))[1] and expected != observed
        )
        related.append({
            "document_id": document["id"],
            "document_name": document["name"],
            **passage.reference(),
            "signal": "different_time_limit" if different else "related_passage",
            "shared_terms": sorted(shared),
        })
    return related
