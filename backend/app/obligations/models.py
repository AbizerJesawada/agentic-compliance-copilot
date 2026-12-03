"""Typed models for the obligation graph and evidence test compiler."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class EvidenceTest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    test_type: Literal[
        "document_inspection", "configuration_review", "sample_testing",
        "observation", "attestation", "reperformance",
    ]
    procedure: str
    evidence_request: str
    acceptance_criteria: str
    sample_size: int | None = None
    frequency: str | None = None
    priority: Literal["low", "medium", "high"] = "medium"


class Obligation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    document_id: str
    document_name: str
    quote: str
    start_line: int
    end_line: int
    modality: Literal["mandatory", "prohibited", "permissive", "recommended"]
    actor: str | None = None
    action: str
    object: str | None = None
    deadline: str | None = None
    deadline_value: float | None = None
    deadline_unit: str | None = None
    deadline_hours: float | None = None
    condition: str | None = None
    exception: str | None = None
    scope: str | None = None
    context: str | None = None
    confidence: float = Field(ge=0, le=1)
    needs_review: bool = False
    evidence_test: EvidenceTest | None = None


class ObligationConflict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    kind: Literal["deadline", "modality", "semantic", "scope"]
    severity: Literal["low", "medium", "high"]
    obligation_a: str
    obligation_b: str
    explanation: str
    confidence: float = Field(ge=0, le=1)
    nli: dict | None = None


class ObligationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: str = "obligation_graph_v1"
    documents: list[dict]
    obligations: list[Obligation]
    conflicts: list[ObligationConflict]
    evidence_tests: list[dict]
    edges: list[dict] = Field(default_factory=list)
    summary: dict
    trace: dict
