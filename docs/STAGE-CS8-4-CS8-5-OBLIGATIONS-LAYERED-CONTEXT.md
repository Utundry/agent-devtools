# CS8.4–CS8.5 — boundary obligations and layered residency

Baseline: 0.16.60, `ea79395a9fd344757baf24e9fd7cc1e15ae2dd5f`.
Candidate: 0.16.61. Standard library + existing SQLite only.

## CS8.4: explicit disposition of archived task obligations

A historical envelope is immutable. Its `status`, goal, constraints, requirements,
open questions, verification and evidence remain historical facts. The *current
pending-work projection* may change after the agent explicitly reviews the
remaining obligations. A disposition is a new `boundary-disposition` semantic
event in the existing journal, anchored to one exact `task:<id>@SHA256`.
It is not a new task entity, nor an independent task/obligation database.

The initial granularity is the entire archived boundary. Terminal dispositions
attest that **all** remaining obligations in that exact envelope are accounted
for. If any part remains unresolved, do not mark the envelope terminal. A future
item-level projection can use these events as provenance, but must not silently
interpret free-form historical text as separately closed obligations.

| Status | Pending projection | Required information |
| --- | --- | --- |
| `open` | Retained / explicitly reopened | Reason |
| `blocked` | Retained | Reason describing blocker |
| `delegated` | Retained | Reason and named recipient or task |
| `fulfilled` | Excluded from pending projection | Reason and one or more evidence descriptions/references |
| `cancelled` | Excluded | Reason and explicit user approval attestation |
| `superseded` | Excluded; successor remains protected | Reason attesting all work is covered, exact newer unresolved archived successor |

Evidence and approval are agent attestations, not automatic verification of an
external report or identity. Delegation by itself does not discharge the work.
Supersession only targets a different, newer archived task boundary; direction
of sequence order rules out cycles. To hand work to a current task, use
`delegated`; only attest fulfillment or cancellation when it is actually settled.
Reopening an exact discharged boundary adds another event. A newer revision of
the same archived task is unaffected by any disposition on the old revision.
A completed snapshot with no pending review or blockers is not a pending task
and cannot be reopened using this operation. This is not task reactivation.

Examples (use the actual references from the first command):

```sh
agent context obligations
agent context obligation 'task:ID@SHA256' --status delegated \
  --delegate 'QA reviewer' --reason 'Acceptance review handed to QA'
agent context obligation 'task:ID@SHA256' --status fulfilled \
  --reason 'All remaining boundary work reviewed and accepted' \
  --evidence 'Acceptance report A-123'
agent context obligation 'task:ID@SHA256' --status cancelled \
  --reason 'User explicitly withdrew this request' --user-approved
agent context obligation 'task:ID@SHA256' --status open \
  --reason 'New evidence requires review'
```

`context obligations` returns a compact list of unresolved boundaries with count
and offset-based pagination (`--limit 1..100`, `--offset`). Pagination is a view
of the current projection, not a frozen history cursor. The exact archived
reference and the event receipt remain expandable using `context unit`.
The ordinary `begin` pending-boundary receipt automatically sees the revised
projection. No new mandatory calls in routine work/checkpoint/completion.

### Integrity and portability

- No rewriting or deletion of snapshots, current task, or existing events.
- Append in an immediate SQLite transaction; latest archive, source, successor,
  current-task conflict, schema, status, evidence/approval checks before append.
- Identical retry of the latest disposition is idempotent. Explicit reopening is
  supported. A current-task change detected during recording fails closed;
  this is not a cross-file atomic multi-agent transaction.
- Generic `append_event(s)` cannot create this specialized kind.
- Projection reads dispositions and archived snapshots in one read transaction.
  Every disposition source/successor is decoded and checked. Invalid events or
  missing/corrupt anchors fail closed; an error is not proof of closure.
- Existing history transfer validates disposition schema, source and successor
  anchors before merge; no extra history table or member is required. Existing
  sequence/prefix checks and rollback behavior remain in force. Older runtimes
  reject the unknown event kind rather than interpreting it as ordinary work.
  Use the new runtime to restore a bundle containing these events.
- Existing constraints on handoff size, divergent histories and filesystem/SQL
  atomicity are unchanged. Approval is not an authentication mechanism.

## CS8.5: opt-in layered working set

`context sanitize --layered` implies preview and retained residency. Legacy
`context prepare`, `context sanitize --preview --residency`, and existing
`begin --recover-context` remain compatible. The latter is still conservative;
this pilot is explicit. No physical change to any host/model context.

The existing CS8.1–CS8.3 residency planner remains the sole authority on
which protected records may be deferred. Layering does not authorize extra
exclusions. The protected budget is still hard; resident text is not truncated.

| Level | Content |
| --- | --- |
| L0 | Task, operations, unresolved archived boundaries, `pinnedKnowledge` (global, unknown, current/pending source, linked, non-deferable kinds and resident protected qualifiers) |
| L1 | `protectedKnowledge` (scoped resident), normal `knowledge`, `possiblyRelated` |
| L2 | Compact `reserveSummary` + `restoreWhen`; exact protected reserve is retained locally, with an external manifest |
| L3 | Historical task snapshots, journal events and knowledge accessible on demand; no entire-history enumeration |

L0 and L1 retain full protected rows. The classification of resident rows does
not change source authority. `levels` describes the fields belonging to each
level. Other context metadata in the preview remains available. The preview
format is `agent-devtools-layered-working-set-preview`, version 1, distinct from
legacy `agent-devtools-sanitized-working-set-preview`.

Previously every reserve reference (including a 64-character digest and scope)
was sent with the preview. With large reserves, even this inventory can exceed
the protected budget. Layered preview replaces the full list with its count,
SHA256 fingerprint and recovery command. The full manifest is still constructed
for integrity and measurement, but not emitted in the normal layered report.

```sh
agent context sanitize --layered
agent context sanitize --reserve-manifest SHA256
```

The second command is a machine/host diagnostic; its successful JSON response
contains only `status`, `fingerprint`, and `manifest` (not a second copy of the
preview). The manifest contains sorted exact retained references and scopes,
restore conditions, and the task ID. Its fingerprint is calculated using the
existing canonical `fingerprint()` algorithm. It is recomputed from current
sources; there is no new cache or retention ledger. If its fingerprint differs,
return blocked without exposing a manifest or preview. Repeat the same explicit
budget options if necessary. A receipt is not a durable copy of a manifest;
a host needing the old manifest after changing state must retain it itself.
Even if an old manifest cannot be recomputed, retained exact units remain
addressable via `context rehydrate`. The manifest must not be blindly appended
to the model context. Host delivery/replacement acknowledgement is CS8.6.

The current/pending task scopes, retrieval hits before budget, unknown/global
scope, explicit dependencies and full symmetric component closure still govern
restoration. Re-evaluation is at preview time, not an interception of changes.
This avoids making claims about an unobservable task transition. A physical host
integration must bind the delivered working set to its inputs and re-evaluate
before applying materially changed work scope/path activity. Unknown information
remains conservative. Layered output will still block if resident material or
open boundary envelopes are too large. No automatic closure based on age.

## Synthetic volume regression

Fixture: 100 retained, explicitly attested release-specific decisions, disjoint
documentation work, no outstanding archived tasks or retrieval matches. Protected
budget 1,000 approximate tokens. Fixture uses deterministic mapping (not a live
LLM). Compact JSON measurements:

| | Legacy residency preview | Layered |
| --- | ---: | ---: |
| Protected section bytes | 19,943 | 924 |
| Approximate tokens (ceil(chars/4)) | 4,986 | 231 |
| Outcome | blocked | ok |
| External manifest bytes | n/a | 19,870 |

95.37% smaller protected representation in this particular synthetic fixture.
The full layered report is 2,452 UTF-8 bytes. Computation still loads current
records and verifies retained revisions; this is a bound on the transmitted
reserve inventory, not on CPU, database size, number of relevant records, or
actual platform token usage. Explicit manifest retrieval has its own output cost.
No A/B/C LLM runs were conducted.

## Verification

- 14 new unit-level tests and 46 applicable previous-stage regressions: 60 PASS
  in the reconstructed partial runtime (real SQLite, verified source modules,
  fixture mapping). Includes exact/idempotent/reopened dispositions, newer
  revision safety, invalid inputs, corruption, transfer, successor relation,
  compact reserve, manifest drift, mandatory overflow, pending-scope retention.
- One previously existing CLI regression could not run because the partial
  runtime lacks the complete CLI module/dependencies. Two new full-integration
  tests are included for canonical release testing: real CLI + retrieval,
  and actual handoff create/resume. Do not equate partial qualification with the
  entire release suite.
- The six modified existing source/policy files were reconstructed exactly and
  compared against pinned Git blob IDs. Three old CLI hunk regions checked
  against pinned source (full CLI execution unavailable). `git apply --check`
  and actual replay/reverse verification on that partial baseline, compilation
  of changed Python modules and tests, `git diff --check`.

Next: CS8.6–CS8.7 host protocol and reference adapter. CS9 must evaluate real
longitudinal LLM work and compare actual model costs and quality. New artifacts
must distinguish prepared/delivered/replaced; no claim of model understanding.
