# CE6–CE7: self-host policy and agent efficiency experiment

Base: 0.16.55 / b7ef06873ce1e689bfb80d1aa5a62c352b935cb3. Candidate: 0.16.56.

## CE6 — self-host scope

The existing six component features remain unchanged. Current `work/` modules
are explicitly assigned to core (lifecycle, orchestration, knowledge), context
(projection, presentation, relevance, accounting), or core + check (verification).
No new bit positions, competing registry or wildcard catch-all. A newly added
unclassified work module still triggers UNKNOWN/full selection until reviewed.
The recursive policy coverage test enforces this. Both tests and compile remain
selected for every work module; this slice does not introduce selective test
execution or change the default shadow relevance mode. Classification is a
structural signal, not proof of exhaustive semantic applicability.

## CE7 — experimental design

The offline `scripts/compare_agent_runs.py` evaluates recorded experiments, not
LLM performance by simulation. It introduces no normal workflow command,
service, external dependency, new durable store, or automatic API calls.

Three arms:

- A: no Agent DevTools, ordinary agent workflow.
- B: pinned pre-relevance baseline 0.16.49.
- C: pinned candidate (e.g. 0.16.56).

Use the same model/build, reasoning effort, platform/tool access, time/call/token
budget, initial application state, task instructions and independent acceptance
criteria. Pin versions and disable automatic updates before running B/C. Keep
product source and tooling separate, use separate clean workspaces and distinct
sessions, with no transfer of solutions between arms. Match the available
semantic information across arms: A receives the equivalent raw documentation
and evidence, B/C receive equivalent durable knowledge built from that material.
Do not give A extra answers or B/C future information. Record the exact inputs,
including task instructions and the underlying knowledge corpus, with SHA-256.
Different runtime/config encodings of the same corpus can be documented as arm
specific artifacts; the case's knowledge hash identifies the common semantic
source. Establish acceptance criteria before any run; a reviewer should be blind
to the arm if feasible, and judge artifacts and evidence rather than agent claims.

Use at least two projects with distinct profiles (e.g. software development and
research) and multi-step tasks, including follow-up, cross-session recovery and
knowledge reuse. Each case/replicate begins from the same frozen initial state.
Within a run, allow normal follow-ups and a preplanned context-loss/recovery
point. Record all sessions in its artifact evidence; `sessionId` identifies the
isolated run, not necessarily every sub-session. Compare the entire sequence,
including failures and recovery. No extra mandatory DevTools steps. The schedule
cycles all six permutations of A/B/C; six repetitions per case give exact
order balance, fewer repetitions are a pilot, not statistical certification.

### Prepare a plan

Create a JSON plan. Replace the illustrative 64-character hashes below with
actual SHA-256 hashes of the frozen input artifacts; do not treat the sample as
an executed experiment. Additional model settings and evidence definitions can
be included in the plan. All fields are part of the plan fingerprint.

```json
{
  "format": "agent-devtools-abc-plan",
  "formatVersion": 1,
  "arms": {"A": null, "B": "0.16.49", "C": "0.16.56"},
  "model": {"id": "exact-model-build", "effort": "fixed"},
  "environment": {"platform": "same-platform", "tools": "same-tool-access"},
  "budget": {"maxCalls": 100, "maxMinutes": 60},
  "measurementProtocol": {"source": "same-counter-v1", "review": "frozen-rubric"},
  "repetitions": 6,
  "cases": [{
    "id": "document-lifecycle-sequence",
    "sourceSha256": "1111111111111111111111111111111111111111111111111111111111111111",
    "knowledgeSha256": "2222222222222222222222222222222222222222222222222222222222222222",
    "taskSha256": "3333333333333333333333333333333333333333333333333333333333333333",
    "acceptanceSha256": "4444444444444444444444444444444444444444444444444444444444444444",
    "criteria": ["tests", "invariants", "recovery"]
  }]
}
```

```sh
python3 scripts/compare_agent_runs.py schedule plan.json > schedule.json
```

Use the returned plan and case fingerprints in every run record. Each run
record contains:

- `caseId`, `repetition`, `arm`, `runtimeVersion` (null for A),
  `planFingerprint`, `caseFingerprint`, unique `sessionId`;
- `isolationConfirmed: true` only after confirming the independent frozen start;
- `status`: completed, blocked or aborted; `artifactEvidence`: traceable artifact
  or run evidence (including actual tested runtime identity and input hashes);
- `acceptance`: a map of exactly the frozen criterion IDs, each with `status`
  pass/fail/not-run and `evidence` (log, artifact reference or reason for not-run);
- `metrics`: measurements; omit unknown metrics or use null. Never fabricate a
  token count from bytes or from the internal chars/4 approximation.

A measurement example (illustrative, not evidence):

```json
{"value": 12000, "kind": "platform", "source": "provider-usage-v1", "evidence": "usage-export.json#run-id"}
```

Supported metrics and units:

| Name | Units | Source kind |
|---|---|---|
| modelInputTokens, modelOutputTokens | tokens | platform |
| toolCalls | calls | platform or observer |
| repeatedReads | reads | platform or observer |
| elapsedMs, recoveryMs | ms | platform or observer |
| cliCalls | calls | devtools-cli-log |
| cliStdoutBytes, cliStderrBytes | bytes | devtools-cli-log |
| cliDurationMs | ms | devtools-cli-log |

Define tool calls, repeated reads (including file/range equivalence), wall time,
recovery start/end and token accounting (including cache/reasoning semantics) in
advance. Metric source labels must match within a pair; labels are attestations,
not independently validated access to provider data. Include failure runs and
missing metrics rather than discarding them. CLI calls are not total tool calls,
and CLI durations are not total elapsed time. The CLI measures Python text
streams only, not necessarily all subprocess or binary output or model inputs.

To collect existing telemetry, copy a fresh, isolated **run-scoped**
`.agent-work/cli-overhead.jsonl` after the run. Do not mix preflight/setup commands
or multiple sessions from other runs. Preserve the log with the evidence:

```sh
python3 scripts/compare_agent_runs.py collect-cli run-cli.jsonl --runtime-version 0.16.56
```

Merge this output into the run record's metrics. Legacy logs without stderr
produce null, not zero. Mixed runtime versions are rejected. A has no DevTools
CLI telemetry. For B/C, compare only equivalent capture semantics. The collector
cannot prove that a log covers the whole run; the operator must verify scope.

### Compare

Save run records as a JSON array, then:

```sh
python3 scripts/compare_agent_runs.py compare plan.json runs.json > report.json
```

The report includes missing runs, accepted and nonaccepted counts by arm,
paired quality regressions/improvements, and C-vs-A/C-vs-B metrics. Each metric
uses only matched case/repetition pairs where both arms passed all acceptance
criteria and the measurement kinds and sources agree. It reports pair coverage,
median absolute paired change and median percent paired change (only for nonzero
baseline measurements). Negative change means lower candidate cost. Never
interpret successful-pair cost results without the quality and missingness
counts; selection bias is possible. No confidence interval or significance claim
is made. With missing data the report may be incomplete or have null metrics;
with candidate quality failures it must not be certified. CLI exits 1 on missing
runs or quality failures, 2 on invalid input. Exit 0 means evaluation completed,
not that an efficiency claim was demonstrated. A true certification requires
independent review, evidence, coverage and uncertainty assessment.

## CE8 remains open

The deterministic fixtures in tests verify protocol mechanics only, not agent
behavior. Real A/B/C runs, cross-project evidence, independent acceptance and
actual platform token measurements are still needed. Do not enable hard
relevance exclusion or add new workflow rituals based on these synthetic tests.
