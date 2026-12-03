"""Document-local term weights for ranking evidence spans."""

from collections import Counter
from math import log1p


def span_keyword_weights(terms: list[set[str]]) -> dict[str, float]:
    frequencies = Counter(term for words in terms for term in words)
    return {term: log1p((len(terms) - count + 0.5) / (count + 0.5))
            for term, count in frequencies.items()}
