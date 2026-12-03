"""Shared NLI types.

Kept separate from the model wrappers so the trained and cross-encoder backends
can import them without a circular dependency.
"""

from __future__ import annotations

from dataclasses import dataclass


class NLIUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class NLIPrediction:
    label: str
    contradiction: float
    entailment: float
    neutral: float
    confidence: float
