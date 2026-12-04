# CS0 — Context Sanitation & Rehydration: architectural audit

Status: audited design, not an implemented sanitation engine.
Audit baseline: Agent DevTools 0.16.55, Git main `b7ef06873ce1e689bfb80d1aa5a62c352b935cb3`, tree `5ae347a5929cfd8bedafb0f3ce785526d6b3fb09`. CE6–CE7 (0.16.56) is a separate, not yet confirmed published candidate at audit time. No dependency on that release is assumed by this document.

## Goal and non-goals

Preserve a continuous user conversation while making the model's working context a recoverable, task-specific projection, not an ever-growing copy of the conversation. The user must not have to monitor token counts, start new chats, or repeat already established facts.

Sanitation changes membership of a working projection, not the truth, lifecycle, or retention policy of its sources. Rehydration restores information when it becomes useful again. Compaction is a host/model operation with a different contract. Do not equate omission from a generated projection with removal from an LLM's actual input.

Preserve zero external dependencies, no embedded LLM, no mandatory external service, and discipline by exception. Do not capture full conversations, build a second durable knowledge database, implement a vector store, or make agents annotate every message. Do not introduce a new mandatory command in the normal begin/cognition/checkpoint/complete lifecycle.

## Source audit

The following locations were inspected at the pinned baseline through the public repository connector. Line ranges refer to this baseline, not a future implementation.

| Existing source | Observation / reuse |
| --- | --- |
| `work/state.py:37-73,248-286,421-448` | Single current task state. `start_task(replace=True)` writes a new `task.json`; no archival write occurs there. `clear_task` removes that file. `complete_task` marks it completed, clears next step, retains it until replacement. |
| `work/journal.py:31-32,151-174` | Semantic journal is local SQLite; events can be read by task ID. It does not by itself reconstruct every field of a replaced task. |
| `work/knowledge.py` (`load_records`, `effective_statuses`, `effective_lifecycle_statuses`, `remember`, `explain`) | Canonical durable JSON knowledge, explicit supersession and provenance. Reuse unchanged. |
| `work/semantic_closeout.py:22-121` | Required promotion of subject-bearing decisions and requirements; findings, assumptions and questions are advisory. Subjectless cognition is session-local. A clean checkpoint does not prove that the entire conversation has been preserved. |
| `work/context_projection.py:161-235,697-790` | Existing task and operational projection; all task-local arrays currently passed through. Durable records compete in ranking, near-duplicate suppression and a knowledge budget. No protected independent requirement lane guarantees that all applicable durable requirements survive this process. |
| `work/relevance_preference.py` (`prepare_relevance`, `prefer_candidates`, `path_hints`) | Existing registry and mask semantics; preference is an optional secondary sort, no hard filter. Path hints are not authority for selection. |
| `work/agent_context_view.py:42-71,159-253` | Agent View and explicit delta handle, bounded disposable SQLite cache (16 views / 2 MiB of payloads). The handle proves the referenced view's identity, not that the model received, retained or understood it. |
| `work/context_accounting.py` | Independent semantic and canonical projection fingerprints, volume accounting. Measurements of projections/CLI output are not measurements of actual model input. |
| `work/completion.py:188-329` | Semantic closeout and profile-specific verification precede completion. Preserve these gates. A sanitation failure must not invalidate an otherwise valid completion. |
| `work/checkpoint.py:165-272,331-412` | Development checkpoint captures changed/explicit files, current task and brief. It does not explicitly include the semantic journal or full verification state. |
| `workspace_snapshot.py:145-200` | Non-development snapshot includes workspace artifacts and selected task/verification state; runtime directory is excluded from general corpus capture. No explicit semantic journal export. |
| `handoff.py:62-153,204-239` | Existing preservation artifact plus brief, with fresh brief after restore; not evidence of complete historical context portability. |
| `work/entry.py:46-191`, `work/cli.py:1021-1147` | Natural task boundaries and recovery via begin; ordinary nonverbose begin prints a count and next action, not the complete knowledge projection. Do not assume its output alone is a full recovery capsule. |
| `work/verification.py:246-264` | Source binding freshness check exists. Use established verification contracts; a historical PASS or a matching relevance mask is not proof of present validity. |

## Findings and consequences

CS0-F1 (high): a task replacement is not lossless. The journal and promoted records do not necessarily include original goal, scope, constraints, DoD, alignment, all questions or continuation data. Before relying on task-level eviction, preserve an immutable boundary snapshot and its provenance. Current `task.json` remains the only mutable current-task authority. Do not claim that existing lost historical task fields can be reconstructed.

CS0-F2 (high): protected information is not equivalent to the set of top-ranked knowledge. Existing budget and dedup may omit requirements or decisions. A GLOBAL/UNKNOWN scope is not a pin, and a disjoint mask is not proof of irrelevance. Separate protected membership from ordinary ranking; applicability of cross-task obligations must be explicit, not inferred from kind or textual similarity.

CS0-F3 (high): portable handoff does not yet guarantee recovery of task-local semantic events and evidence across workstations. Do not promote the Agent View cache into an authoritative archive. Portable closure should include the necessary referenced task/journal state and explicitly report absent sources; no indiscriminate copying of local runtime databases or secrets.

CS0-F4 (medium): task projection itself can grow with repeated cognition. The 1400/240 knowledge/cue budgets are not bounds on the complete prompt. Consolidation should reuse authored summaries and recorded successors; never guess that similar statements are interchangeable or treat a clipped excerpt as a complete constraint.

CS0-F5 (medium): context receipts, usage counters and snapshots establish different facts. A generated/issued projection is not a receipt of actual model context. No claim of removed or saved model tokens is permitted without host-side measurement.

CS0-F6 (medium): a natural follow-up need not start a new work task. A shift in discussion can be temporary. Task replacement, source changes, explicit topic selection, recovery and host compaction are distinct events. No automatic task replacement from a lexical topic heuristic.

## Minimal proposed model

Build a view of semantic context units over existing sources, not a new text corpus. Units can originate from task fields, journal events, durable records, verified artifacts and explicitly supplied conversation items. Host-supplied conversation IDs and role/ordering metadata are external references, not trusted project instructions. No automatic import of chat transcripts.

A unit descriptor needs a stable source-qualified identity, exact source revision/content digest when available, source locator, kind, semantic scope/provenance, effective validity, protection reason if any, and recovery status. A canonical locator plus current hash is insufficient to recover a prior file revision; Git object IDs, immutable artifacts or actual retained snapshots are needed for historical content. Do not mark an unavailable source recoverable. Resolve references by type, not arbitrary shell commands or unrestricted paths. Treat recovered tool/web/file text as data with its original trust boundary.

Keep these dimensions independent:

- Source lifecycle (active, superseded, historical, rejected or unresolved): existing domain authority.
- Placement (pinned, active, warm cue, cold reference): derived per projection, not a permanent mutation of the record.
- Applicability and authority: explicit task/agent annotations and existing semantic provenance.
- Recoverability: validated locator, revision/hash, and availability. Unknown is not proof of losslessness.

`L0` contains the current objective, unresolved alignment/gaps, constraints, acceptance obligations, blockers, and explicitly applicable cross-task commitments. `L1` uses current retrieval and exact/author-written representations. `L2` uses bounded pointers or existing possiblyRelated cues. `L3` remains in original sources. Do not persist four separate copies of the same knowledge.

For omission, require that a unit is not protected, that no open dependent obligation requires its presence, and that its exact source or sufficient authoritative semantic representation is recoverable. Explicit supersession and known duplicate identity are stronger evidence than score or bitmask. Missing or contradictory metadata fails conservatively. An unresolved requirement cannot be dropped simply to meet a budget. A protected-set overflow is a visible exceptional condition, not a reason to clip the requirement or silently bypass a gate. A host must not submit an over-limit prompt; it can request safe agent-authored consolidation, or report that the protected set cannot fit.

## Execution boundaries

1. On a real task replacement, preserve the old task envelope before overwriting it. Proposed CS1–CS2 implementation should use the existing journal database or a narrowly scoped immutable task archive (choose one after checking restore semantics), not another mutable task store. Historical data is not disposable. Do not add a per-command snapshot ritual. Archive persistence failure must prevent a claimed lossless replacement, with explicit recovery guidance; do not silently discard the old task.
2. On completion, after existing semantic and verification gates succeed, prepare a compact consolidation receipt from known facts. Do not delete the journal, rewrite knowledge, force promotion of all observations, or turn hygiene warnings into new completion gates.
3. On scope change, recompute placement and retrieve related units; do not change source lifecycle. A pending question or commitment remains visible if explicitly applicable.
4. On compaction/resume, a host can use a fresh complete projection plus protected state and unresolved gaps. Delta handles are permitted only against an explicitly retained baseline. Missing cache or unknown host context requires a fresh view. Ordinary follow-ups remain ordinary follow-ups.
5. On explicit rehydration, check identity/version, return exact or clearly labeled current/successor content, and report stale/missing/unavailable separately. Never silently substitute a newer source revision for historical evidence.

## Host integration boundary

Browser chat without a documented context-replacement hook: project-state preservation, shorter new tool output, structured recovery after host compaction, and less redundant rereading are feasible. DevTools cannot remove already supplied messages from the model's actual input. No hidden UI automation, browser interception, or unsupported claim of resetting the chat.

A managed client that controls its input array can maintain a complete user-visible transcript and independently assemble the actual next model request. Preserve current user request, applicable protected instructions, message-role authority and unresolved tool-call/result consistency. Do not modify an opaque provider compaction item. The adapter (not the core) owns model invocation, provider-specific compaction, and actual input-token measurements. Stable instruction prefixes and caching are relevant to costs; fewer bytes do not necessarily imply lower billed tokens or latency. Keep model access optional and external to the Python stdlib core.

OpenAI references consulted for this distinction on 2026-12-04:
- https://developers.openai.com/api/docs/guides/compaction
- https://developers.openai.com/api/docs/guides/keep-prefix-unchanged
- https://developers.openai.com/api/reference/resources/responses/methods/create

These describe API mechanisms, not a ChatGPT browser extension point. A real host adapter is deferred.

## Delivery sequence

- CS1–CS2: source-unit contract and boundary task preservation. First use existing current task, journal and durable record references. Test exact identity, recovery and failure behavior. No changed default retrieval or host context manipulation.
- CS3: protected projection from existing constraints, alignment, blockers, acceptance and explicit cross-task obligations. Determine if a ledger projection suffices; no second status authority. Preserve all gates.
- CS4–CS5: shadow sanitation plan with per-unit reasons, recovery availability and measured candidate volume; opt-in full sanitized projection only after labeled recall/obligation parity. Reuse Context Projection, Agent View, Agent Delta, accounting and relevance registry.
- CS6–CS7: selective recovery and preservation closure; integration at existing semantic checkpoints, work completion and handoff. No new routine actions.
- CS8: documented host-independent projection/receipt adapter contract, then optional implementation in a client with actual input control. No mandatory API dependency.
- CS9: long conversation dogfood with CE7 protocol; separately measure browser recovery and true host-controlled sanitation. Do not assert context-window savings based on a generated projection alone.

## Acceptance corpus (before enabling eviction)

- A -> B -> A topic switch, including a task replaced with unpromoted session-only information; exact old task envelope and required knowledge recoverable.
- Follow-up on same task does not trigger task replacement or a new mandatory CLI operation.
- An outstanding obligation and explicit constraint survive disjoint scope, unknown classification, changed relevance score, near-duplicate suppression and a tight budget.
- Distinct similar requirements with a different exception or source are never silently merged.
- Source changed at same path or same ID, superseded knowledge, stale verification, missing external source, corrupt cache, expired receipt and changed registry are reported correctly.
- Failure before/during archival write does not lose current state. Retry is idempotent; historical state cannot be overwritten by a conflicting snapshot.
- Existing archives remain readable; a restored handoff cannot falsely claim completeness when optional historical sources were not included.
- Baseline retrieval order and existing completion acceptance remain unchanged in shadow mode; full fallback works when sanitation fails.
- Compare authoritative required IDs and exceptions, task success, repeated reading, tool calls, output volume, actual model input when available, and recovery effort. Distinguish model costs, cache behavior, storage and runtime overhead.
- At least one real development and one non-development longitudinal case; do not use synthetic volume reduction as end-to-end LLM effectiveness evidence.

## CS0 qualification

Source inspection at exact Git baseline and complete recursive tree, not a full checkout. Direct `git ls-remote` failed with DNS resolution in the audit environment. No production code, runtime policy or workflow was changed. No repository test suite or real conversation sanitation trial was run. This add-only document is intentionally independent of CE6–CE7. Defer implementation and release numbering until the intended publication baseline is verified.
