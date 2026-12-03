"""Compile audit-ready evidence tests from extracted obligations."""

from __future__ import annotations

from app.obligations.extract import canonical_action
from app.obligations.models import EvidenceTest, Obligation

TEMPLATES: dict[str, dict] = {
    "notify": {
        "test_type": "sample_testing",
        "procedure": "Select incidents or events from the review period and verify that each required notification was sent to the correct recipient within the stated deadline.",
        "evidence_request": "Incident register, notification tickets, timestamps, recipient confirmations, and escalation records.",
        "acceptance_criteria": "Every sampled event has a notification timestamp inside the deadline and a confirmed recipient.",
        "sample_size": 25,
    },
    "report": {
        "test_type": "sample_testing",
        "procedure": "Trace sampled events from detection to the required report and verify completeness, timeliness, and recipient.",
        "evidence_request": "Event log, report submissions, acknowledgements, and exception approvals.",
        "acceptance_criteria": "Reports are complete, submitted within the deadline, and supported by source records.",
        "sample_size": 25,
    },
    "retain": {
        "test_type": "configuration_review",
        "procedure": "Inspect retention configuration and reconcile it to the required period, then verify destruction after expiry.",
        "evidence_request": "Retention configuration export, storage inventory, deletion logs, and legal-hold exceptions.",
        "acceptance_criteria": "Retention matches the obligation and expired records are deleted unless a documented hold applies.",
    },
    "delete": {
        "test_type": "sample_testing",
        "procedure": "Select expired or erasure-requested records and verify deletion across primary stores, backups, and downstream systems.",
        "evidence_request": "Deletion tickets, system logs, backup expiry records, and third-party confirmations.",
        "acceptance_criteria": "Records are deleted within the deadline and residual copies are documented.",
        "sample_size": 25,
    },
    "protect": {
        "test_type": "configuration_review",
        "procedure": "Inspect encryption, access-control, and key-management configuration for the in-scope systems.",
        "evidence_request": "Configuration exports, key-management policy, encryption attestations, and scope inventory.",
        "acceptance_criteria": "Required controls are enabled for all in-scope systems and keys are rotated per policy.",
    },
    "review": {
        "test_type": "document_inspection",
        "procedure": "Inspect review records, minutes, and sign-offs; sample decisions to verify evidence and independence.",
        "evidence_request": "Review minutes, attendee lists, decision records, and sampled supporting evidence.",
        "acceptance_criteria": "Reviews occurred at the required frequency, covered the required scope, and decisions are evidenced.",
        "sample_size": 25,
    },
    "audit": {
        "test_type": "document_inspection",
        "procedure": "Inspect audit plans, reports, and management responses; verify findings were tracked to closure.",
        "evidence_request": "Audit plan, report, issue log, remediation evidence, and closure approvals.",
        "acceptance_criteria": "Audit coverage matches the obligation and findings have owners, dates, and closure evidence.",
    },
    "train": {
        "test_type": "sample_testing",
        "procedure": "Reconcile the in-scope population to training completion records and sample completion evidence.",
        "evidence_request": "LMS completion report, employee roster, training content, and completion certificates.",
        "acceptance_criteria": "All in-scope personnel completed the required training within the deadline.",
        "sample_size": 25,
    },
    "monitor": {
        "test_type": "configuration_review",
        "procedure": "Inspect logging, monitoring, and alerting configuration; verify coverage, retention, and response ownership.",
        "evidence_request": "SIEM configuration, log-source inventory, alert rules, retention settings, and sample alerts.",
        "acceptance_criteria": "In-scope events are logged, retained, and routed to an accountable responder.",
    },
    "log": {
        "test_type": "configuration_review",
        "procedure": "Verify that required events are logged, protected from tampering, and retained for the required period.",
        "evidence_request": "Log configuration, sample log entries, integrity controls, and retention settings.",
        "acceptance_criteria": "Required events are present, complete, protected, and retained.",
    },
    "restrict": {
        "test_type": "sample_testing",
        "procedure": "Sample users, systems, or records and verify that access restrictions match the obligation.",
        "evidence_request": "Access matrix, entitlement export, approval records, and sampled system configuration.",
        "acceptance_criteria": "Only authorised populations have access and restrictions are evidenced.",
        "sample_size": 25,
    },
    "grant": {
        "test_type": "sample_testing",
        "procedure": "Sample access grants and verify approval, least privilege, and timely provisioning.",
        "evidence_request": "Access requests, approvals, entitlement export, and provisioning tickets.",
        "acceptance_criteria": "Every sampled grant has an approval and matches the requested scope.",
        "sample_size": 25,
    },
    "revoke": {
        "test_type": "sample_testing",
        "procedure": "Sample leavers and role changes and verify access was revoked within the deadline.",
        "evidence_request": "HR termination report, access revocation tickets, system logs, and manager attestations.",
        "acceptance_criteria": "Access is revoked within the deadline for every sampled leaver or mover.",
        "sample_size": 25,
    },
    "consent": {
        "test_type": "document_inspection",
        "procedure": "Inspect consent records and verify purpose, scope, freshness, and withdrawal handling.",
        "evidence_request": "Consent forms, capture logs, purpose inventory, and withdrawal records.",
        "acceptance_criteria": "Consent is specific, informed, recorded, and honoured on withdrawal.",
    },
    "assess": {
        "test_type": "document_inspection",
        "procedure": "Inspect the assessment methodology, scope, and conclusions; reperform a sample of judgments.",
        "evidence_request": "Assessment template, completed assessment, evidence references, and reviewer sign-off.",
        "acceptance_criteria": "The assessment covers the required scope and conclusions are supported by evidence.",
    },
    "investigate": {
        "test_type": "sample_testing",
        "procedure": "Sample investigations and verify intake, evidence preservation, root cause, and closure.",
        "evidence_request": "Investigation register, case files, timeline, root-cause analysis, and closure approval.",
        "acceptance_criteria": "Investigations are timely, evidence-based, and tracked to closure.",
        "sample_size": 15,
    },
    "remediate": {
        "test_type": "sample_testing",
        "procedure": "Sample remediation actions and verify ownership, due dates, implementation, and effectiveness.",
        "evidence_request": "Remediation plan, tickets, implementation evidence, and retest results.",
        "acceptance_criteria": "Remediation is implemented by the due date and retested successfully.",
        "sample_size": 15,
    },
    "verify": {
        "test_type": "reperformance",
        "procedure": "Reperform the verification activity on a sample and compare the result to the recorded outcome.",
        "evidence_request": "Verification procedure, source data, recorded result, and reviewer sign-off.",
        "acceptance_criteria": "Reperformance reproduces the recorded result within tolerance.",
        "sample_size": 15,
    },
    "default": {
        "test_type": "document_inspection",
        "procedure": "Inspect the governing document and obtain evidence that the required action occurred for the review period.",
        "evidence_request": "The governing document, operating records, approvals, and sample evidence of execution.",
        "acceptance_criteria": "The obligation is assigned, performed, and evidenced for the review period.",
    },
}


def _priority(obligation: Obligation) -> str:
    if obligation.modality == "prohibited":
        return "high"
    if obligation.deadline_hours is not None and obligation.deadline_hours <= 72:
        return "high"
    if obligation.needs_review or obligation.confidence < 0.7:
        return "medium"
    if obligation.deadline_hours is not None:
        return "medium"
    return "low"


def _frequency(obligation: Obligation) -> str | None:
    if obligation.deadline_unit in {"daily", "weekly", "monthly", "quarterly", "annually", "annual"}:
        return obligation.deadline_unit
    if obligation.deadline_hours is not None:
        if obligation.deadline_hours <= 24:
            return "per event, within 24 hours"
        if obligation.deadline_hours <= 168:
            return "per event, within one week"
    return None


def compile_evidence_test(obligation: Obligation) -> EvidenceTest:
    action = canonical_action(obligation.action)
    template = TEMPLATES.get(action, TEMPLATES["default"])
    return EvidenceTest(
        test_type=template["test_type"],
        procedure=template["procedure"],
        evidence_request=template["evidence_request"],
        acceptance_criteria=template["acceptance_criteria"],
        sample_size=template.get("sample_size"),
        frequency=_frequency(obligation),
        priority=_priority(obligation),
    )


def compile_evidence_tests(obligations: list[Obligation]) -> list[dict]:
    tests = []
    for obligation in obligations:
        test = compile_evidence_test(obligation)
        obligation.evidence_test = test
        tests.append({
            "obligation_id": obligation.id,
            "document_id": obligation.document_id,
            "document_name": obligation.document_name,
            "action": obligation.action,
            "actor": obligation.actor,
            "deadline": obligation.deadline,
            "priority": test.priority,
            "test_type": test.test_type,
            "procedure": test.procedure,
            "evidence_request": test.evidence_request,
            "acceptance_criteria": test.acceptance_criteria,
            "sample_size": test.sample_size,
            "frequency": test.frequency,
            "quote": obligation.quote,
        })
    return tests
