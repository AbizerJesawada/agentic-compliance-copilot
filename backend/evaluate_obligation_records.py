"""Compare free-form NLI decisions with grounded structured deadline extraction."""

import json
import re
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.core.local_model import structured_chat
from app.services.evidence_investigation import AssessmentBatch


CASES = (
    ("Accounting staff must revoke access within 24 hours.", "Accounting access was revoked after 36 hours.",
     "contradicts"),
    ("Accounting staff must revoke access within 24 hours.", "Accounting access was revoked after 1 day.",
     "supports"),
    ("Vendor owners must acknowledge reports within 48 hours.", "Vendor owners acknowledged the report after 3 days.",
     "contradicts"),
    ("Operator passwords must be rotated within 2 days.", "Operator passwords were rotated after 25 hours.",
     "supports"),
    ("Operator passwords must be rotated within 2 days.", "Operator passwords should be rotated within 2 days.",
     "insufficient"),
    ("Production operators must revoke access within 24 hours.", "Sandbox operator access was revoked after 36 hours.",
     "scope_exception"),
    ("Vendor owners must acknowledge urgent reports within 48 hours.", "Vendor owners acknowledged a routine report after 3 days.",
     "scope_exception"),
    ("Reviewers must publish the access register within 2 days.", "The audit log lists when the access register was opened.",
     "insufficient"),
)
PATTERN = re.compile(r"(?:within|after) (\d+) (hours?|days?)", re.IGNORECASE)


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    candidate_id: int
    scope: Literal["same", "different", "uncertain"]
    kind: Literal["observation", "policy", "unknown"]
    limit_quote: str
    observed_quote: str


class Records(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    records: list[Record] = Field(max_length=4)


def hours(quote, source, prefix):
    quote = quote.strip()
    match = PATTERN.fullmatch(quote)
    if match and quote in source and quote.lower().startswith(prefix + " "):
        return int(match[1]) * (24 if match[2].lower().startswith("day") else 1)
    return None


def conclude(record, claim, passage):
    if record.scope == "different":
        return "scope_exception"
    if record.scope != "same" or record.kind != "observation":
        return "insufficient"
    limit = hours(record.limit_quote, claim, "within")
    observed = hours(record.observed_quote, passage, "after")
    if limit is None or observed is None:
        return "insufficient"
    return "contradicts" if observed > limit else "supports"


def evaluate():
    output = {name: [] for name in ("direct", "extraction")}
    with httpx.Client(base_url="http://127.0.0.1:11434", timeout=75, trust_env=False) as client:
        for offset in range(0, len(CASES), 4):
            batch = CASES[offset:offset + 4]
            payload = json.dumps([{"candidate_id": index, "claim": claim, "passage": passage}
                                  for index, (claim, passage, _) in enumerate(batch)])
            direct, _ = structured_chat(client, "qwen3.5:4b", AssessmentBatch, [
                ("system", "Determine whether each passage shows the requirement was met. Return supports if met, "
                 "contradicts if missed, scope_exception for a distinct population or condition, otherwise insufficient."),
                ("user", payload),
            ])
            extracted, _ = structured_chat(client, "qwen3.5:4b", Records, [
                ("system", "For each item extract a structured record. Compare populations, actions, and urgency before "
                 "setting scope. Set kind to observation only when it reports an actual elapsed time, otherwise "
                 "policy or unknown. Quote the exact 'within N hours/days' from the claim and exact "
                 "'after N hours/days' from the passage when present. Use empty quotes when absent. "
                 "Do not classify whether the requirement was met."),
                ("user", payload),
            ])
            classifications = {item.candidate_id: item.relation for item in direct.assessments}
            obligations = {item.candidate_id: item for item in extracted.records}
            for index, (claim, passage, gold) in enumerate(batch):
                candidate = obligations.get(index)
                output["direct"].append({"expected": gold, "actual": classifications.get(index, "unavailable")})
                output["extraction"].append({"expected": gold,
                                             "actual": conclude(candidate, claim, passage) if candidate else "unavailable"})
    return {name: {"correct": sum(row["expected"] == row["actual"] for row in rows), "cases": rows}
            for name, rows in output.items()}


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2))
