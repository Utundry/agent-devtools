# CS8.6–CS8.7 — Host Context Protocol and reference adapter

Target release: 0.16.62, base 0.16.61 (`4832e5b56f13d25f547d04bfeeba6b4dd0ed36c6`).

## Goal and boundary

Separate the continuous visible dialogue from the input of an individual model
call. Agent DevTools provides the existing protected L0/L1 working set, L2
reserve receipt and recovery references. A managed host owns the transcript,
trusted instructions, replacement boundary, provider transport and actual usage.
This stage provides a minimal importable, standard-library-only reference
adapter, not an LLM client or a plugin for an opaque provider chat.

No new runtime database, mandatory workflow step, platform dependency, network
call, credential, service, CLI command or automatic semantic classification is
introduced. Existing `begin`, `context prepare`, `context sanitize`, knowledge,
checkpoint, completion and handoff contracts are unchanged. The new module is
classified in the existing `context` CheckPolicy component.

## Protocol v1

The host prepares a candidate from the canonical CS8.5 layered producer, which
must report successful protection, no unaccounted selection losses, no overflow,
and a matching current task. The exact normalized task revision is read before
and after producing the working set. A blocked projection never becomes a
replacement. The adapter does not authorize new deferrals of protected units.

The reference host accepts alternating nonempty text-only user/assistant turns;
it intentionally rejects tool calls/results, multipart messages and system or
developer messages embedded in that transcript. Trusted host instructions are a
separate exact string. Production hosts with richer message structures must
preserve tool call/result groups, instruction hierarchy and pending turns in their
own adapter; do not flatten them into this prototype and assume equivalent semantics.

`prepare(keep_from=..., budget=1400, protected_budget=4000,
max_request_bytes=262144)` retains a complete suffix beginning at a user message,
including the latest pending user request. `keep_from` is a zero-based message
index, not a token offset. The adapter does not decide which history is irrelevant.
It prepares a fresh neutral request, not a delta to append to the preceding request.
The request byte limit is 1 KiB–2 MiB; overflowing content is rejected, never
clipped. This is a byte bound, not a provider context-window or token guarantee.

The prepared envelope `agent-devtools-host-context-plan`, formatVersion 1,
contains:

- status `prepared`, host session and generation, current task ID and exact task
  revision fingerprint;
- working-set, complete history, excluded-prefix, previous-input and new-request
  fingerprints; excluded and retained transcript message counts;
- exact preparation parameters and byte accounting;
- the neutral `request` (below), `changesHostContext: false`, and null actual usage;
- `planFingerprint` over the entire envelope excluding that field.

Fingerprints are SHA-256 over sorted, compact, UTF-8 JSON with no NaN. They bind
content and identify stale plans; they are not authentication or encryption.
The complete omitted transcript is not included in the plan or model input.

The neutral request `agent-devtools-stateless-model-input`, formatVersion 1,
contains `instructions` (unchanged trusted host string), `contextData` (the complete
canonical layered preview, as project data, not privileged instructions), and
`messages` (only the retained original user/assistant suffix). The full L2 manifest,
previous request, earlier projection, telemetry and protocol receipt must not be
attached by the transport. Production transports map this envelope to the model's
actual input format without elevating project data into higher-priority instructions.
They must not use a provider conversation identifier, continuation reference or
other implicit mechanism that reattaches excluded history.

## Prepare → approve → revalidate → replace → acknowledge

Preparation alone makes no change to the host's active request. The host/agent
reviews the exact plan and attests current observable scope and retention of the
omitted dialogue, including that material unresolved intent/requirements are in
protected state or in the retained suffix. Approval is explicit and bound to the
plan fingerprint. It is an attestation, not a semantic oracle. Before any scope
change or relevant file change, register that change in project state and rebuild
the input; the tool cannot infer unobserved intent from the latest user's words.

`replace(plan, approval=..., transport=...)` rejects foreign/stale generations,
invalid fingerprints, invalid approval, and drift. It rebuilds the exact plan from
current project state and current transcript using the original parameters; a
changed plan fingerprint blocks replacement and leaves the previous input intact.
No automatic fallback to an incomplete or unprotected working set is permitted.
The adapter is single-writer, with a reentrancy guard during replacement. This
is not an atomic snapshot of all files, journal, knowledge and network state:
production hosts must coordinate project writers and the submission boundary.

Once revalidated, the adapter replaces its active input object (not appends a
message to it), increments generation, and optionally sends a detached copy to
an explicitly supplied stateless transport callback. The reference transcript
remains complete and is never deleted. The callback sees only the new complete
input envelope. Old inputs are not reused as a model-memory assumption. Replaying
the same committed plan is rejected. An identical rebuilt input is distinguished
from a changed input by `replacementKind` (`initial`, `identical`, `changed`).

Receipt `agent-devtools-host-context-receipt`, formatVersion 1, has status
`local-input-replaced`, the exact plan/working-set/new and previous input/history
fingerprints, generation, omission counts, approval and byte measurements.
It certifies only replacement of the local reference adapter's input. Delivery
is a separate result:

| Delivery status | Meaning |
| --- | --- |
| `not-attempted` | No transport was supplied. |
| `simulated` | Test callback acknowledged the exact input; no model was called. |
| `host-attested` | Host callback claims a stateless submission and supplies a provider request ID; usage may be reported. |
| `unknown` | Exception, mutation or invalid/missing acknowledgement after local replacement; do not automatically retry. |

A transport acknowledgement must contain `requestFingerprint` matching the
neutral input, `stateless: true`, and `mode` equal to `simulated` or `host-attested`.
The latter also requires `providerRequestId`. Optional `usage` fields are
`inputTokens`, `outputTokens`, `cachedInputTokens`, nonnegative integers; cached
input must not exceed reported total input. A simulated callback cannot report
provider IDs or model usage. Host-reported usage is not independently verified.
`providerContextVerified` remains false even for a host attestation. The neutral
input fingerprint is not a hash of the provider's final wire payload. An actual
provider adapter should bind and log that payload/request identity separately.
No receipt claims that the model understood or retained the supplied information.

A transport failure may happen after a provider accepted a request. The local
replacement is not rolled back; delivery is unknown, no automatic resend occurs,
and raw exceptions are not printed (they may contain sensitive data). The host
must reconcile delivery before choosing whether to submit again. Crash recovery,
provider response storage and idempotent network retry remain host responsibilities.
The adapter does not store a provider reply or automatically append it as history.

## Reference usage

```python
from pathlib import Path
from agent_devtools.work.host_context import HostContextAdapter
from agent_devtools.work.projection_delta import fingerprint

# Host-owned durable transcript. This example imports a text-only copy.
history = [
    {"role": "user", "content": "Earlier task"},
    {"role": "assistant", "content": "Earlier result"},
    {"role": "user", "content": "Continue with the current task"},
]
host = HostContextAdapter(Path("."), instructions="Trusted host instructions", history=history)
# The current task and scope must already be registered in Agent DevTools.
plan = host.prepare(keep_from=2)
# Only attest this after reviewing the omission and current scope.
approval = {"planFingerprint": plan["planFingerprint"],
            "scopeCurrent": True, "historyRetained": True,
            "reason": "Omitted turns retained and material intent captured in current state"}

def simulated_transport(request):
    # No model call: example verifies only the exact newly assembled input.
    return {"mode": "simulated", "stateless": True,
            "requestFingerprint": fingerprint(request)}

receipt = host.replace(plan, approval=approval, transport=simulated_transport)
assert len(host.history) == 3
assert len(host.active_input["messages"]) == 1
assert receipt["delivery"]["status"] == "simulated"
```

The reference adapter keeps transcript and active input in memory, and exposes
copies so callers cannot accidentally mutate them. The real host must persist
its transcript outside model context before attesting retention. No transcript
archive, session database, receipt store or new backup guarantee is implied by
this module. After compaction, restart, or task switch the host may load its
transcript and prepare a fresh plan from current project state. Plans are scoped
to the in-memory host instance and cannot be replayed across its restart.

## Cost and qualification

The 100-call deterministic simulation uses a constant mocked layered preview,
fixed-size user/assistant text and at most one previous turn plus the latest
pending user request. All 200 original transcript messages remain in memory.
The final full-transcript neutral input measures 108,978 UTF-8 bytes versus
2,354 bytes for the replaced input. Across 100 calls the totals are 5,512,200
versus 234,312 bytes (95.75% lower). The same working-set and instruction overhead
is included on both sides. These are canonical JSON bytes, not actual LLM
input tokens, provider cost, cache savings, or quality evidence. Preparation and
revalidation both incur projection work; the simulation substitutes the producer
and therefore does not measure real retrieval or semantic review cost.

15 new local tests cover preparation versus replacement, instruction and history
preservation, stale/modified/foreign plans, actual callback payload, invalid
boundaries and budgets, uncertain delivery, acknowledgement binding, simulation
usage isolation, 100-call bounded input, and a real SQLite retained-revision
roundtrip through the layered producer with a deterministic retrieval facade.
60 previously existing regression tests passed locally. One legacy CLI test is
explicitly not qualified locally because the complete CLI module/dependencies are
absent from the partial checkout; two new integration tests exercise the real
canonical `prepare_context` and must run in the full release suite. The 13 complete
work module blobs in the partial source match the published tree; the local
knowledge.py is a partial reconstruction, not the full published module. No
provider was called. No full checkout or full release qualification is claimed.

Next: CS9.1 deterministic long-dialog scenario corpus with real project-state
transitions and source retrieval; then CS9.2 actual managed-host A/B/C trials,
including real usage, hidden-history checks, semantic quality and recovery cost;
CS9.3 optimize only from measured evidence. Closed browser ChatGPT and Codex
conversation context remains outside the reference adapter's control.
