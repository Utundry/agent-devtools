# CS1–CS2 — Recoverable context units and task-boundary history

Candidate: 0.16.57. Source baseline: published 0.16.55 (`b7ef06873ce1e689bfb80d1aa5a62c352b935cb3`); policy delta is based on the separately prepared CE6–CE7 candidate 0.16.56. A combined patch from 0.16.55 includes CE6–CE7. Use one variant, not both. The CS0 audit is included.

## CS1: typed references

`context unit <reference>` returns a JSON descriptor. Add `--content` only when the full source is needed. The supported sources are the existing task envelope, semantic journal and durable knowledge:

- `task:<taskId>` resolves the current envelope for that ID, or the latest archived envelope when the task is not current.
- `event:<taskId>:<eventId>` resolves an event scoped to its actual task.
- `knowledge:<id>` resolves a canonical normalized durable record, with its current effective lifecycle and semantic status.

Every successful resolution produces a full SHA-256 reference `...@<64 hexadecimal digits>`. SHA-256 uses the existing canonical JSON fingerprint function. A pinned reference resolves the exact normalized semantic payload or reports `revision-mismatch`, `missing` or `unavailable`; it never silently returns a newer record as the requested old revision. A mismatch may include an explicitly labeled `currentReference` to be examined separately. A task reference can recover a retained archived version even if another task is current or the current task file is corrupt. A knowledge record modified in place is not historically recoverable from a digest alone. An event with invalid metadata cannot be certified as recoverable. Source lifecycle and content identity are independent; supersession can change validity without rewriting a predecessor. The descriptor's `recovery=verified` means the source was read and validated at resolution time, not that it is guaranteed to remain available. No assumption of exhaustive applicability, authority or protection is made (`protection=unassessed`, `placement=null`). No automatic conversation import or arbitrary file/shell resolver is provided.

## CS2: local boundary snapshots

`task.json` remains the only mutable current-task authority. Immediately before a normal `start_task(replace=True)` (also reached by ordinary entry when a completed task is replaced) or explicit `clear_task()`, preserve the outgoing validated task envelope in `task_boundary_snapshots`, a table in the **existing** `.agent-work/semantic-journal.sqlite3`. No new DB or required command, no per-cognition snapshots. The normalized envelope includes goal, scope, constraints, DoD, alignment, progress, next step, blockers and all task-local arrays. Journal events continue to be stored by their original task IDs in the same journal. This is not a full chat transcript, an image of the raw JSON file bytes, or a duplicate source of durable knowledge.

The snapshot identity is `(task_id, SHA-256 of canonical validated state)`. Write and commit the archive before changing current state. A retry of the same snapshot is idempotent and verifies its existing body; a different content digest is a different immutable snapshot. The archive is not modified by the regular runtime after insertion. An archive write/validation error fails closed with the current task retained; repair the journal before retrying. Re-read the current envelope after archival to detect an interleaved change. This is not a cross-file atomic transaction or a new multi-writer locking protocol: use the existing single-writer task workflow; true concurrent writer safety is deferred. If writing the new current state fails, the old envelope remains and the already committed archive can safely be reused. No archive pruning. `clear_task` now clears the current pointer while preserving its historical envelope; it is not a privacy erasure operation.

History is local to the configured project work root (do not share an override between projects). Treat the journal as retained work history, not as a disposable context cache. No changes to the `.agent-knowledge` authority, retrieval selection, completion gates, Agent View, Agent Delta, or ordinary cognition output. The new core/history modules are explicitly classified in the existing CE6 policy; no new feature bits or verification shortcuts.

## Recovery interface

```sh
python3 devtools/agent/agent.py context task-history
python3 devtools/agent/agent.py context task-history --limit 10 --json
python3 devtools/agent/agent.py context task-history --before 42
python3 devtools/agent/agent.py context unit 'task:ID@SHA256' --content
python3 devtools/agent/agent.py context unit 'event:TASK_ID:EVENT_ID' --content
python3 devtools/agent/agent.py context unit 'knowledge:ID' --content
```

History results are bounded (1–100 per page, default 20), newest boundary first, with `nextBefore` for older pages. `context unit` is explicitly JSON, success exit code 0, unresolved 1, invalid reference 2. Reading does not reactivate an archived task or mutate knowledge. Inspect an old task to recover relevant facts; active task switching/reopening remains a separate explicit domain decision. The history snapshot contains event-related task fields, not copies of all journal rows or verification artifacts. Old states overwritten before installation cannot be reconstructed by this change.

## Limitations and next stages

- CS3 adds the protected information projection and cross-task obligation semantics. Archiving alone does not ensure every open obligation enters the next prompt.
- CS4–CS5 will measure a shadow sanitation proposal before an opt-in working set. Current retrieval and host input are unchanged.
- CS6–CS7 must cover selective rehydration and portable checkpoint/handoff closure (including semantic journal and boundary snapshots). Forced restore through other paths can still replace task state; no guarantee of full history portability yet.
- Browser ChatGPT context cannot be physically evicted by this Python tool. No host adapter or actual token saving claim.

## Verification

A complete checkout was unavailable (GitHub DNS failure). Actual upstream `state.py`, `journal.py`, `core/io.py`, `projection_delta.py`, and `knowledge_compact.py` were reconstructed and verified against Git blob SHA; the `default_work_root` function was matched exactly to the upstream source (the remainder of the local workspace module is a reconstruction, not certified byte-identical). Tests run on these modules plus the patched state and new CS modules, using actual SQLite files and task JSON. 13 task/history/reference tests passed, including failure injection, idempotency, exact revision recovery, corruption, pagination, legacy journal, and a return to the prior task's information without changing the current task. Two additional tests (canonical Knowledge Core lifecycle and CLI integration) are included for the full release suite, not run in this partial checkout. CLI hunk preimages were matched to the published source; policy replay checked against the exact CE6 policy. Full release qualification, portable restore, concurrent writer locking and real LLM dogfood remain outstanding.
