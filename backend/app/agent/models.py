"""Typed state for the evidence investigation agent."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ToolCall:
    tool: str
    arguments: dict


@dataclass
class Observation:
    step: int
    tool: str
    arguments: dict
    ok: bool
    summary: str
    duration_ms: float
    data: dict = field(default_factory=dict)


@dataclass
class AgentState:
    goal: str
    top_k: int = 6
    max_steps: int = 8
    budget_seconds: float = 20.0
    step: int = 0
    plan: list[str] = field(default_factory=list)
    plan_index: int = 0
    evidence: list[dict] = field(default_factory=list)
    verifications: list[dict] = field(default_factory=list)
    contradictions: list[dict] = field(default_factory=list)
    observations: list[Observation] = field(default_factory=list)
    corrections: int = 0
    empty_searches: int = 0
    verified_evidence_count: int = 0
    termination: str | None = None
    requires_review: bool = False
    elapsed_ms: float = 0.0

    def texts(self) -> list[str]:
        return [row.get("text", "") for row in self.evidence]

    def sources(self) -> list[str]:
        return [
            str((row.get("metadata") or {}).get("source_path", ""))
            for row in self.evidence
        ]
