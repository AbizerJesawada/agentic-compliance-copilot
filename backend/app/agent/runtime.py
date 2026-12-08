"""Policy-driven evidence agent with explicit state and budgeted termination.

The loop is deliberately inspectable. Each step records the tool, arguments,
observation, decision rationale, and the resulting evidence metrics. The policy
is deterministic so it can be unit-tested, but it is genuinely adaptive:

* it decomposes the goal into compliance-oriented sub-questions;
* it reformulates the query when coverage is low or results are empty;
* it verifies candidate passages before declaring support;
* it searches for counter-evidence after a contradiction;
* it stops on sufficiency, no progress, or an exhausted budget, and escalates
  to a human when the evidence is ambiguous.
"""

from __future__ import annotations

import re
from time import perf_counter

from app.agent.models import AgentState, Observation, ToolCall
from app.agent.tools import ToolRegistry
from app.services.answer_grounding import (
    lexical_contradiction,
    lexical_support,
    stem,
)

CONTENT = re.compile(r"\b[a-zA-Z]{3,}\b")
STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "are", "was", "were",
    "has", "have", "had", "not", "but", "you", "your", "its", "their", "they",
    "does", "can", "should", "must", "shall", "will", "would", "could", "may",
    "what", "when", "where", "which", "who", "how", "why", "into", "about",
    "document", "documents", "policy", "policies", "provide", "explain",
}
SUB_QUESTIONS = (
    ("exception", "exception unless excluded not apply"),
    ("deadline", "deadline within days notice period"),
    ("owner", "responsible owner accountable role"),
)
SUFFICIENT = 0.60
AMBIGUOUS_LOW = 0.40
PRIMARY_SOURCE = ("log", "exception", "incident", "audit", "event", "record")
SUMMARY_SOURCE = ("export", "summary", "report", "dashboard")
RULE_SOURCE = ("policy", "regulation", "standard", "clause", "agreement")


def content_terms(text: str) -> list[str]:
    seen: list[str] = []
    for word in CONTENT.findall((text or "").lower()):
        if word in STOPWORDS:
            continue
        term = stem(word)
        if term in seen:
            continue
        seen.append(term)
    return seen


def coverage(goal: str, passages: list[str]) -> float:
    terms = content_terms(goal)
    if not terms:
        return 0.0
    # Score the best single passage rather than the union of every retrieved
    # passage. Union coverage rewards piling up topical documents and lets an
    # out-of-scope question look answered because its generic words appear
    # somewhere in the corpus.
    best = 0.0
    for passage in passages:
        present = {
            stem(word) for word in CONTENT.findall((passage or "").lower())
        }
        best = max(best, sum(1 for term in terms if term in present) / len(terms))
    return best


def plan(goal: str) -> list[str]:
    base = goal.strip()
    return [base] + [f"{base} {suffix}" for _, suffix in SUB_QUESTIONS]


def reformulate(goal: str) -> str:
    terms = content_terms(goal)
    if len(terms) <= 2:
        return goal
    return " ".join(terms[:8])


class EvidenceAgent:
    def __init__(self, tools: ToolRegistry | None = None):
        self.tools = tools or ToolRegistry()

    # -- policy ---------------------------------------------------------
    def decide(self, state: AgentState) -> tuple[ToolCall | None, str]:
        if state.step == 0:
            return ToolCall("search", {"query": state.plan[0], "top_k": state.top_k}), "initial search"

        if not state.evidence:
            if state.empty_searches >= 2 or state.corrections >= 2:
                return None, "no evidence after reformulation"
            if state.plan_index + 1 < len(state.plan):
                state.plan_index += 1
                return ToolCall("search", {"query": state.plan[state.plan_index], "top_k": state.top_k}), "no evidence; try next sub-question"
            state.corrections += 1
            return ToolCall("search", {"query": reformulate(state.goal), "top_k": state.top_k}), "no evidence; reformulate query"

        coverage_now = coverage(state.goal, state.texts())
        if coverage_now < 0.5 and state.plan_index + 1 < len(state.plan):
            state.plan_index += 1
            return ToolCall("search", {"query": state.plan[state.plan_index], "top_k": state.top_k}), "low coverage; broaden search"

        # Verify whenever the evidence set grew. A second verification is what
        # lets an exception found by a later search overturn an earlier answer.
        if len(state.evidence) > state.verified_evidence_count:
            passage = state.evidence[state.verified_evidence_count]
            return ToolCall("verify", {
                "claim": state.goal,
                "passage": passage.get("text", ""),
            }), "verify next individual evidence passage"

        source_count = len({source for source in state.sources() if source})

        if state.contradictions and not state.requires_review:
            state.requires_review = True
            return ToolCall("search", {
                "query": f"{state.goal} exception", "top_k": state.top_k,
            }), "contradiction found; search for exception"

        # A single source is weak evidence for a multi-document duty. Walk the
        # remaining sub-questions before declaring sufficiency.
        if (
            state.plan_index + 1 < len(state.plan)
            and (coverage_now < 0.8 or source_count < 2)
        ):
            state.plan_index += 1
            return ToolCall("search", {
                "query": state.plan[state.plan_index], "top_k": state.top_k,
            }), "thin or single-source evidence; try next sub-question"

        if coverage_now < 0.5 and state.corrections < 2:
            state.corrections += 1
            return ToolCall("search", {"query": reformulate(state.goal), "top_k": state.top_k}), "still low coverage; reformulate"

        return None, "evidence sufficient"

    # -- metrics --------------------------------------------------------
    def sufficiency(self, state: AgentState) -> dict:
        coverage_now = coverage(state.goal, state.texts())
        source_count = len({source for source in state.sources() if source})
        diversity = min(1.0, source_count / 2) if state.evidence else 0.0
        support = max(
            (row.get("support", 0.0) for row in state.verifications), default=0.0,
        )
        contradiction = max(
            (row.get("contradiction", 0.0) for row in state.verifications), default=0.0,
        )
        provenance = self.provenance(state)
        score = round(0.5 * coverage_now + 0.25 * diversity + 0.25 * support, 4)
        return {
            "coverage": round(coverage_now, 4),
            "source_diversity": round(diversity, 4),
            "support": round(support, 4),
            "contradiction": round(contradiction, 4),
            "score": score,
            "score_kind": "heuristic_not_probability",
            "verified_passages": state.verified_evidence_count,
            "contradiction_provenance": provenance["contradiction"],
            "support_provenance": provenance["support"],
            "primary_contradiction": provenance["primary_contradiction"],
            "summary_only_support": provenance["summary_only_support"],
        }

    def provenance(self, state: AgentState) -> dict:
        """Classify where support and contradiction came from.

        A raw exception log outranks a summary export: when the log records a
        violation and only a summary report asserts compliance, the honest
        verdict is ``contradicted``, not ``needs_review``. Policies describe the
        rule and are not treated as evidence that the rule was followed.
        """
        contradicting, supporting = [], []
        source_types = {}
        for row in state.evidence:
            text = row.get("text", "")
            metadata = row.get("metadata") or {}
            source = str(metadata.get("source_path", ""))
            # File names are attacker-controlled labels, not evidence authority.
            source_types[source] = metadata.get("source_type", "unclassified") if metadata.get("provenance_verified") else "unclassified"
            if lexical_contradiction(state.goal, text) >= 0.6:
                contradicting.append(source)
                continue
            if lexical_support(state.goal, text) >= 0.5:
                supporting.append(source)
        primary = [source for source in contradicting if source_types[source] == "primary_record"]
        summary_support = [source for source in supporting if source_types[source] == "summary"]
        rule_support = [source for source in supporting if source_types[source] == "policy"]
        factual_support = [
            source for source in supporting
            if source not in rule_support
        ]
        return {
            "contradiction": sorted(set(contradicting)),
            "support": sorted(set(supporting)),
            "primary_contradiction": bool(primary),
            "summary_only_support": bool(factual_support) and all(
                source in summary_support for source in factual_support
            ),
        }

    def verdict(self, state: AgentState, metrics: dict) -> str:
        if metrics["contradiction"] >= 0.6:
            # A primary record beats a summary report. Otherwise strong support
            # and strong contradiction genuinely conflict and need a human.
            if metrics.get("primary_contradiction") and metrics.get("summary_only_support"):
                return "contradicted"
            return "contradicted" if metrics["support"] < 0.6 else "needs_review"
        if metrics["score"] >= SUFFICIENT and metrics["support"] >= 0.5 and metrics["coverage"] >= 0.65:
            return "supported"
        if metrics["score"] >= AMBIGUOUS_LOW:
            return "needs_review"
        return "insufficient_evidence"

    # -- loop -----------------------------------------------------------
    def run(self, goal: str, *, top_k: int = 6, max_steps: int = 8,
            budget_seconds: float = 20.0) -> dict:
        started = perf_counter()
        state = AgentState(
            goal=goal.strip(),
            top_k=top_k,
            max_steps=max_steps,
            budget_seconds=budget_seconds,
            plan=plan(goal),
        )
        if not state.goal:
            raise ValueError("Goal cannot be empty.")

        while state.step < state.max_steps:
            elapsed = perf_counter() - started
            if elapsed >= state.budget_seconds:
                state.termination = "budget_exhausted"
                break
            call, reason = self.decide(state)
            if call is None:
                state.termination = reason
                break
            state.step += 1
            remaining = max(0.0, state.budget_seconds - (perf_counter() - started))
            result = self.tools.call(call.tool, call.arguments, timeout_seconds=min(10.0, remaining))
            observation = self.observe(state, call, result)
            state.observations.append(observation)
            self.apply(state, call, result)
            if not result["ok"]:
                state.corrections += 1
            if result.get("timed_out"):
                state.termination = "tool_deadline_exceeded"
                break

        if state.termination is None:
            state.termination = "max_steps_reached"
        state.elapsed_ms = round((perf_counter() - started) * 1000, 2)
        metrics = self.sufficiency(state)
        verdict = self.verdict(state, metrics)
        if verdict == "supported" and (
            state.verified_evidence_count < len(state.evidence)
            or not state.verifications
            or any(row.get("method") != "nli" for row in state.verifications)
        ):
            # Lexical topical overlap is not semantic proof. Our held-out
            # classifier evaluation does not justify an affirmative verdict.
            verdict = "needs_review"
        if verdict in {"needs_review", "insufficient_evidence", "contradicted"}:
            state.requires_review = True
        return {
            "goal": state.goal,
            "plan": state.plan,
            "verdict": verdict,
            "sufficiency": metrics,
            "requires_review": state.requires_review,
            "termination": state.termination,
            "steps": state.step,
            "elapsed_ms": state.elapsed_ms,
            "evidence": state.evidence,
            "verifications": state.verifications,
            "contradictions": state.contradictions,
            "trace": [
                {
                    "step": item.step,
                    "tool": item.tool,
                    "arguments": item.arguments,
                    "ok": item.ok,
                    "summary": item.summary,
                    "duration_ms": item.duration_ms,
                }
                for item in state.observations
            ],
        }

    def observe(self, state: AgentState, call: ToolCall, result: dict) -> Observation:
        if not result["ok"]:
            summary = result.get("error", "tool failed")
        elif call.tool == "search":
            matches = result["data"].get("matches", [])
            summary = f"{len(matches)} passages retrieved"
        elif call.tool == "verify":
            data = result["data"]
            summary = (
                f"{data.get('method')} relation={data.get('relation')} "
                f"support={data.get('support')} contradiction={data.get('contradiction')}"
            )
        else:
            summary = "document read"
        return Observation(
            step=state.step,
            tool=call.tool,
            arguments=call.arguments,
            ok=result["ok"],
            summary=summary,
            duration_ms=result.get("duration_ms", 0.0),
            data=result.get("data") or {},
        )

    def apply(self, state: AgentState, call: ToolCall, result: dict) -> None:
        if not result["ok"]:
            return
        data = result["data"]
        if call.tool == "search":
            matches = data.get("matches", [])
            if not matches:
                state.empty_searches += 1
                return
            state.empty_searches = 0
            scores = [
                float(match.get("score") or match.get("hybrid_score") or 0.0)
                for match in matches
            ]
            best = max(scores, default=0.0)
            seen = {row.get("text", "").strip() for row in state.evidence}
            for match, score in zip(matches, scores):
                # A broad sub-question can return topical noise. Keep only
                # candidates reasonably close to that search's best match so
                # one weak hit cannot dilute the evidence set.
                if best > 0 and score < 0.25 * best:
                    continue
                text = (match.get("text") or "").strip()
                if not text or text in seen:
                    continue
                seen.add(text)
                state.evidence.append(match)
        elif call.tool == "verify":
            state.verifications.append(data)
            state.verified_evidence_count = min(len(state.evidence), state.verified_evidence_count + 1)
            if data.get("contradiction", 0) >= 0.6:
                state.contradictions.append({
                    "claim": call.arguments.get("claim"),
                    "relation": data.get("relation"),
                    "confidence": data.get("contradiction"),
                })


def single_shot(goal: str, *, top_k: int = 6, tools: ToolRegistry | None = None) -> dict:
    """Baseline: one search plus one verification. Used for honest comparison."""
    tools = tools or ToolRegistry()
    started = perf_counter()
    search = tools.call("search", {"query": goal, "top_k": top_k}, timeout_seconds=10.0)
    matches = search.get("data", {}).get("matches", []) if search["ok"] else []
    passages = "\n".join(row.get("text", "") for row in matches[:3])
    verify = tools.call("verify", {"claim": goal, "passage": passages}, timeout_seconds=10.0) if matches else {
        "ok": False, "error": "no evidence",
    }
    data = verify.get("data", {})
    coverage_now = coverage(goal, [row.get("text", "") for row in matches])
    support = float(data.get("support", 0.0))
    contradiction = float(data.get("contradiction", 0.0))
    score = round(0.5 * coverage_now + 0.5 * support, 4)
    affirmative = score >= SUFFICIENT and coverage_now >= 0.65 and support >= 0.5
    verdict = (
        "contradicted" if contradiction >= 0.6 and support < 0.6
        else "needs_review" if contradiction >= 0.6
        else "supported" if affirmative and data.get("method") == "nli"
        else "needs_review" if affirmative
        else "insufficient_evidence"
    )
    return {
        "verdict": verdict,
        "requires_review": verdict != "supported",
        "sufficiency": {
            "coverage": round(coverage_now, 4),
            "source_diversity": round(min(1.0, len({str((row.get("metadata") or {}).get("source_path", "")) for row in matches}) / 2), 4),
            "support": round(support, 4),
            "contradiction": round(contradiction, 4),
            "score": score,
        },
        "evidence": matches,
        "verifications": [data] if data else [],
        "evidence_count": len(matches),
        "tool_calls": 2 if matches else 1,
        "elapsed_ms": round((perf_counter() - started) * 1000, 2),
    }
