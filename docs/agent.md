# Evidence agent

`app/agent/` implements an agentic evidence investigation loop. It is
deliberately small, deterministic, and inspectable: every decision is a function
of the current state, so the trace explains exactly why the next tool was
chosen.

## Why not an LLM planner

The research question was whether agentic control flow improves evidence
quality over a single retrieval + verification step. Using an LLM to choose
tools would confound that measurement with prompt variance, latency, and cost.
The policy below is the agentic part — dynamic planning, tool selection,
observation-driven adaptation, sufficiency checks, self-correction, and budgeted
termination — while the tools themselves can be model-backed (`verify` uses the
cross-encoder when NLI is enabled).

## State

`AgentState` records the goal, plan, plan cursor, evidence, verifications,
contradictions, observations, correction count, empty-search count, termination
reason, and elapsed time. Each `Observation` stores the tool, arguments,
success flag, summary, duration, and raw data.

## Policy

```
step 0                      → search(goal)
no evidence yet             → next sub-question, then reformulate (max 2)
coverage < 0.5, plan left   → search(next sub-question)
no verification yet         → verify(top 3 passages against the goal)
contradiction found         → search("<goal> exception")   [once]
coverage < 0.5, < 2 fixes   → search(reformulated terms)
otherwise                   → stop: evidence sufficient
```

The plan is the goal plus three compliance sub-questions (exception,
deadline, owner). Reformulation keeps the most informative content terms.

## Sufficiency and verdict

```
score = 0.5 × goal-term coverage
      + 0.25 × source diversity   (distinct source paths, capped at 2)
      + 0.25 × support            (max verification support)
```

| Condition | Verdict |
|---|---|
| contradiction ≥ 0.6 | `contradicted` |
| score ≥ 0.60 and support ≥ 0.50 | `supported` |
| score ≥ 0.40 | `needs_review` |
| otherwise | `insufficient_evidence` |

Any verdict other than `supported` sets `requires_review`, so the human remains
the control of record.

## Termination

The loop stops on the first of:

- sufficiency ("evidence sufficient"),
- no progress ("no evidence after reformulation"),
- the step budget (`max_steps`, default 8),
- the wall-clock budget (`budget_seconds`, default 20).

The termination reason is stored with the run.

## Tools

| Tool | Contract |
|---|---|
| `search` | Hybrid retrieval; returns id, text, metadata, distance, fused score. |
| `read_document` | Reads extracted text of a registered document, capped at 120 kB. |
| `verify` | Cross-encoder NLI when enabled, otherwise lexical support. Returns relation, support, contradiction, confidence, and method. |

Tool failures are returned as observations rather than raised, so the agent can
react to them; a failed call increments the correction counter.

## Comparison baseline

`single_shot()` runs one search and one verification and reports the same
sufficiency fields. `POST /agent/investigate` with `compare: true` returns both,
which is how the agent's benefit (or lack of it) is measured honestly.

## API

| Method | Path | Notes |
|---|---|---|
| `POST` | `/agent/investigate` | `{goal, top_k, max_steps, compare}` → `201` run |
| `GET` | `/agent/runs` | Owner-scoped list |
| `GET` | `/agent/runs/{id}` | Full run with trace and evidence |
| `POST` | `/agent/runs/{id}/review` | Reviewer/admin only |
| `GET` | `/agent/runs/{id}/export` | JSON export |

Runs persist in `agent_runs`; investigation and review are audited.

## Limits

- The policy is fixed. It adapts within a small set of moves and will not invent
  a novel research strategy.
- Coverage is a lexical proxy for sufficiency, so paraphrased evidence can score
  low even when it is relevant. This is why the verdict can be `needs_review`
  rather than confidently wrong.
- The agent does not browse the web or call external systems.
