import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class ComparisonFinding(Finding):
    topic: str
    document_a_excerpt: str
    document_b_excerpt: str
    explanation: str


class GapFinding(Finding):
    requirement: str
    status: Literal["present", "missing"]
    evidence: str
    recommendation: str


def normalize_quote(text: str) -> str:
    return " ".join(text.split())


def verified_comparisons(items: list, document_a: str, document_b: str) -> list[dict]:
    sources = (normalize_quote(document_a), normalize_quote(document_b))
    findings = []
    seen = set()
    for item in items:
        try:
            finding = ComparisonFinding.model_validate(item)
        except ValidationError:
            continue
        quotes = tuple(map(normalize_quote, (finding.document_a_excerpt, finding.document_b_excerpt)))
        if quotes in seen or not finding.topic or not finding.explanation:
            continue
        if not all(quote and quote in source for quote, source in zip(quotes, sources)):
            continue
        seen.add(quotes)
        findings.append({**finding.model_dump(), "evidence_status": "quotes_matched"})
    return findings


def verified_gaps(items: list, contract: str, checklist: str) -> list[dict]:
    source = normalize_quote(contract)
    requirements = normalize_quote(checklist).casefold()
    findings = {}
    for item in items:
        try:
            finding = GapFinding.model_validate(item)
        except ValidationError:
            continue
        key = normalize_quote(finding.requirement).casefold()
        if not key or key not in requirements:
            continue
        evidence = normalize_quote(finding.evidence)
        verified = finding.status == "present" and bool(evidence and evidence in source)
        status = "present" if verified else "needs_review"
        row = {
            **finding.model_dump(),
            "status": status,
            "evidence": finding.evidence if verified else "",
            "evidence_status": "quote_matched" if verified else "insufficient_evidence",
            "recommendation": (
                finding.recommendation if verified
                else "Review the contract and confirm whether this requirement is addressed."
            ),
        }
        if key in findings and findings[key] != row:
            row = {
                **row,
                "status": "needs_review",
                "evidence": "",
                "evidence_status": "conflicting_candidates",
                "recommendation": "Review the contract and resolve the conflicting candidates.",
            }
        findings[key] = row
    return list(findings.values())


def parse_json_array(response: str, operation: str) -> list:
    cleaned = re.sub(r"^\x60\x60\x60(?:json)?\s*|\s*\x60\x60\x60$", "", response.strip())
    try:
        result = json.loads(cleaned)
    except json.JSONDecodeError as error:
        raise ValueError(f"Gemini returned invalid JSON for {operation}.") from error
    if not isinstance(result, list):
        raise ValueError(f"Gemini {operation} response must be a JSON array.")
    return result


def grounded_controls(items: list, passages: list[str]) -> list[dict]:
    controls = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        fields = [item.get(key) for key in ("control_name", "evidence", "recommendation")]
        if not all(isinstance(value, str) and value.strip() for value in fields):
            continue
        name, evidence, recommendation = (value.strip() for value in fields)
        key = (name.casefold(), evidence)
        if key in seen or not any(evidence in passage for passage in passages):
            continue
        seen.add(key)
        controls.append({
            "control_name": name,
            "evidence": evidence,
            "recommendation": recommendation,
            "status": "pending_review",
        })
    return controls
