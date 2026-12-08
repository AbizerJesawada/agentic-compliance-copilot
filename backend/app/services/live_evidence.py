"""Bounded, read-only GitHub observations and deterministic unverified fixture evaluation."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def now():
    return datetime.now(timezone.utc)


def timestamp(value: str) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("Use an explicit UTC timestamp.")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError("Use an explicit UTC timestamp.")
    return parsed


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Login = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,99}(\[bot\])?$")]


class ScopeRequest(Strict):
    repository: str = Field(min_length=3, max_length=201, pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,99}/[A-Za-z0-9_.-]{1,100}$")
    branch: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9_./-]*$")
    period_start: str
    period_end: str
    required_approvals: int = Field(ge=1, le=10)

    @model_validator(mode="after")
    def validate_scope(self):
        if self.repository.split("/")[1] in {".", ".."} or ".." in self.branch or "//" in self.branch or self.branch.endswith(("/", ".", ".lock")):
            raise ValueError("Invalid repository or branch.")
        start, end = timestamp(self.period_start), timestamp(self.period_end)
        if not start < end <= now() or end - start > timedelta(days=366):
            raise ValueError("Use a past UTC period of at most 366 days.")
        return self


class Branch(Strict):
    required_approving_review_count: int | None = Field(ge=0, le=100)
    allow_force_pushes: bool | None


class Review(Strict):
    id: int = Field(gt=0)
    reviewer: Login
    state: Literal["APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED", "PENDING"]
    submitted_at: str | None

    @field_validator("submitted_at")
    @classmethod
    def valid_time(cls, value):
        if value is not None:
            timestamp(value)
        return value


class PullRequest(Strict):
    number: int = Field(gt=0, le=2147483647)
    author: Login
    base_branch: str = Field(min_length=1, max_length=100)
    merged_at: str | None
    reviews_complete: bool
    reviews: list[Review] = Field(max_length=100)

    @field_validator("merged_at")
    @classmethod
    def valid_time(cls, value):
        if value is not None:
            timestamp(value)
        return value

    @model_validator(mode="after")
    def unique_reviews(self):
        if len({r.id for r in self.reviews}) != len(self.reviews):
            raise ValueError("Duplicate review IDs.")
        return self


class Fixture(Strict):
    observed_at: str
    coverage_complete: bool
    branch: Branch | None
    pull_requests: list[PullRequest] = Field(max_length=100)

    @model_validator(mode="after")
    def validate_fixture(self):
        if timestamp(self.observed_at) > now():
            raise ValueError("Observation must not be in the future.")
        if len({p.number for p in self.pull_requests}) != len(self.pull_requests):
            raise ValueError("Duplicate pull request numbers.")
        return self


class ImportRequest(ScopeRequest):
    fixture: Fixture


def evaluate(request: ScopeRequest, fixture: Fixture, source_type: str, errors=None):
    collected = now().isoformat()
    observed = fixture.observed_at
    base = "https://github.com/" + request.repository
    evidence = []
    checks = []
    # The PR inventory and point-in-time branch settings are independent sources.
    pr_complete = fixture.coverage_complete

    def check(key, status, explanation, ids):
        checks.append({"control_key": key, "status": status, "explanation": explanation,
                       "evidence_ids": ids})

    branch = fixture.branch
    if branch:
        evidence.append({"id": "branch", "kind": "branch_configuration", "url": base + "/settings/branches",
                         "observed_at": observed, **branch.model_dump()})
    count = branch.required_approving_review_count if branch else None
    force = branch.allow_force_pushes if branch else None
    check("branch_required_approvals", "unknown" if count is None else "pass" if count >= request.required_approvals else "fail",
          "Point-in-time required approval configuration only; no historical inference.", ["branch"] if branch else [])
    check("branch_force_pushes_disabled", "unknown" if force is None else "pass" if not force else "fail",
          "Point-in-time force-push configuration only; no historical inference.", ["branch"] if branch else [])
    statuses, ids = [], []
    start, end = timestamp(request.period_start), timestamp(request.period_end)
    for pr in fixture.pull_requests:
        if pr.base_branch != request.branch:
            continue
        if pr.merged_at is None:
            pr_complete = False
            statuses.append("unknown")
            continue
        merged = timestamp(pr.merged_at)
        if not start <= merged < end:
            continue
        pr_complete = pr_complete and pr.reviews_complete
        eid = "pr-" + str(pr.number)
        ids.append(eid)
        evidence.append({"id": eid, "kind": "merged_pull_request", "url": base + "/pull/" + str(pr.number),
                         "observed_at": observed, **pr.model_dump()})
        latest, ambiguous = {}, merged > timestamp(observed)
        for review in pr.reviews:
            if review.reviewer.casefold() == pr.author.casefold():
                continue
            if review.submitted_at is None:
                ambiguous = True
                continue
            submitted = timestamp(review.submitted_at)
            if submitted > merged or submitted > timestamp(observed):
                continue
            if review.state == "COMMENTED":
                # A comment is not a new approval decision and does not revoke
                # an earlier APPROVED or CHANGES_REQUESTED review.
                continue
            if review.state in {"DISMISSED", "PENDING"}:
                # Current API state does not reconstruct the prior decision or
                # dismissal time. Never infer historical approval from it.
                ambiguous = True
                continue
            login = review.reviewer.casefold()
            previous = latest.get(login)
            if previous is not None and submitted == timestamp(previous.submitted_at) and previous.state != review.state:
                ambiguous = True
            if previous is None or submitted >= timestamp(previous.submitted_at):
                latest[login] = review
        approvals = sum(r.state == "APPROVED" for r in latest.values())
        statuses.append("unknown" if ambiguous or not pr.reviews_complete else "pass" if approvals >= request.required_approvals else "fail")
    complete = count is not None and force is not None and pr_complete
    status = "unknown" if not pr_complete or not statuses or "unknown" in statuses else "fail" if "fail" in statuses else "pass"
    coverage_note = "PR coverage incomplete; no conclusion for this period. " if not pr_complete else ""
    check("merged_pr_approvals", status, coverage_note + "Latest decisive APPROVED/CHANGES_REQUESTED review per non-author at/before merge; COMMENTED does not revoke a decision; dismissal/pending ambiguity is unknown. No immutable review-history attestation.", ids)
    return {"collected_at": collected, "scope": {"repository": request.repository, "branch": request.branch},
            "period_start": request.period_start, "period_end": request.period_end,
            "required_approvals": request.required_approvals, "source_type": source_type,
            "coverage_complete": complete, "checks": checks, "evidence": evidence,
            "errors": errors or []}


class ProviderFailure(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ProviderFailure("redirect_rejected")


class GitHub:
    def __init__(self, token):
        self.token = token
        self.deadline = time.monotonic() + 20
        self.requests = 0
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def get(self, path):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0 or self.requests >= 20:
            raise ProviderFailure("request_budget_exhausted")
        self.requests += 1
        # Paths are exclusively composed below; never consume provider URLs or Link targets.
        req = urllib.request.Request("https://api.github.com" + path, headers={
            "Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "Compliance-Live-Evidence"})
        try:
            with self.opener.open(req, timeout=min(3, remaining)) as response:
                chunks, size = [], 0
                while True:
                    if time.monotonic() > self.deadline:
                        raise ProviderFailure("response_limit_exceeded")
                    # read1 performs at most one underlying read, preventing a slow
                    # drip from keeping an unbounded buffered read alive forever.
                    chunk = response.read1(min(65536, 524289 - size))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    size += len(chunk)
                    if size > 524288:
                        raise ProviderFailure("response_limit_exceeded")
                return json.loads(b"".join(chunks)), bool(response.headers.get("Link") and 'rel="next"' in response.headers["Link"])
        except ProviderFailure:
            raise
        except Exception:
            # Never include provider response body, headers, URLs, exception text, or token.
            raise ProviderFailure("provider_unavailable_or_invalid") from None

    def pages(self, path):
        rows = []
        for page in range(1, 6):
            value, next_page = self.get(path + ("&" if "?" in path else "?") + f"per_page=30&page={page}")
            if not isinstance(value, list):
                raise ProviderFailure("invalid_list")
            rows.extend(value)
            if len(rows) > 100:
                return rows[:100], False
            if not next_page and len(value) < 30:
                return rows, True
            # A full page without Link still requires an empty follow-up page.
        return rows, False


def collect(request: ScopeRequest):
    token = os.environ.get("COMPLIANCE_GITHUB_TOKEN")
    fixture = Fixture(observed_at=now().isoformat(), coverage_complete=False, branch=None, pull_requests=[])
    errors = []
    if not token:
        return evaluate(request, fixture, "github_api", ["credential_not_configured"])
    client = GitHub(token)
    path = "/repos/" + request.repository
    complete = True
    try:
        raw, _ = client.get(path + "/branches/" + urllib.parse.quote(request.branch, safe="") + "/protection")
        reviews = raw.get("required_pull_request_reviews") or {}
        force = raw.get("allow_force_pushes") or {}
        fixture.branch = Branch(required_approving_review_count=reviews.get("required_approving_review_count"),
                                allow_force_pushes=force.get("enabled"))
    except Exception:
        errors.append("branch_observation_unavailable")
    try:
        prs, exhausted = client.pages(path + "/pulls?state=closed&sort=updated&direction=desc")
        complete = complete and exhausted
        for raw in prs:
            # All closed PR pages must be exhausted: updated order is not merge order.
            merged = raw.get("merged_at")
            if merged is None:
                # A known unmerged closed PR is irrelevant, but a missing field is uncertain.
                if "merged_at" not in raw:
                    complete = False
                continue
            if not timestamp(request.period_start) <= timestamp(merged) < timestamp(request.period_end):
                continue
            base_branch = (raw.get("base") or {}).get("ref")
            if isinstance(base_branch, str) and base_branch and base_branch != request.branch:
                continue
            number = raw.get("number")
            if type(number) is not int or number <= 0 or number > 2147483647:
                raise ProviderFailure("invalid_pr_number")
            if any(p.number == number for p in fixture.pull_requests):
                raise ProviderFailure("duplicate_pr")
            pr = PullRequest(number=number, author=(raw.get("user") or {}).get("login"),
                             base_branch=base_branch, merged_at=merged,
                             reviews_complete=False, reviews=[])
            # Preserve this safe PR observation even if its reviews are forbidden,
            # truncated, malformed, or exceed the remaining collection budget.
            fixture.pull_requests.append(pr)
            try:
                review_rows, reviews_complete = client.pages(path + f"/pulls/{number}/reviews")
                normalized = [Review(id=r.get("id"), reviewer=(r.get("user") or {}).get("login"),
                                     state=r.get("state"), submitted_at=r.get("submitted_at")) for r in review_rows]
                fixture.pull_requests[-1] = PullRequest(**{**pr.model_dump(), "reviews_complete": reviews_complete,
                                                           "reviews": normalized})
            except Exception:
                # Keep the PR trace and try the next PR within the same request budget.
                errors.append(f"pr_{number}_reviews_unavailable")
    except Exception:
        errors.append("pull_request_coverage_incomplete")
        complete = False
    fixture.observed_at = now().isoformat()
    fixture.coverage_complete = complete
    result = evaluate(request, fixture, "github_api", errors)

    def redact(value):
        if isinstance(value, str):
            return value.replace(token, "[REDACTED]")
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(value, dict):
            return {key: redact(item) for key, item in value.items()}
        return value

    # Even a provider that maliciously places the credential in a typed login
    # cannot cause it to be persisted or reflected. Raw bodies never survive.
    return redact(result)
