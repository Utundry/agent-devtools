# CE3–CE5 — Agent View, Agent Delta, authored compact knowledge

Baseline: published `0.16.54`, main `6331d70c5121aa35f29f68383f1dd12b5cbe4164`. Candidate for canonical release builder: `0.16.55`.

## CE3 — One projection, multiple views

`context prepare` now renders a semantic Agent View rather than the old ranking diagnostics. It retains task constraints, requirements, definition of done, decisions, findings, assumptions, open questions, evidence, blockers, next action, operational obligations, selected knowledge and separately labeled possibly-related cues. Repeated objective/stage/scope/blocker data are suppressed when identical. Ranking scores, reasons and the telemetry receipt are omitted. Omission counts remain visible; the projection is not an exhaustive knowledge inventory. The existing approximate knowledge budgets are unchanged; task and operational information remain outside those budgets. Full Agent View can be larger than the previous human default because the latter omitted important task facts and the related channel. `--details` exposes ranking reasons and expansion references; `--json` retains the canonical machine projection and existing fields. `context why` and `context expand` remain available. No retrieval scoring, hard exclusion, verification validity or task closeout policy is changed. The ordinary `begin` receipt is unchanged; it does not pretend to have transmitted the whole projection or issue a new view handle.

## CE4 — Explicit retained view baseline

```sh
python devtools/agent/agent.py context prepare
python devtools/agent/agent.py context prepare --since <handle-returned-by-first-command>
python devtools/agent/agent.py context prepare --details
python devtools/agent/agent.py context prepare --json
```

The 24-hex handle is a prefix of SHA-256 of the versioned semantic Agent View. A handle is not proof of receipt, understanding or model memory. Use it only when the prior content is still available to the agent. Omitted `--since` always yields a full view; after compaction, session change or uncertainty request the full view. The disposable baseline table in existing `context-usage.sqlite3` retains up to 16 views and at most 2 MiB of logical serialized view bodies, not a physical SQLite file-size limit. Entries are scoped by the resolved project root, keyed by their handle and verified against the full digest on read. Collisions, cache I/O failure, invalid handles, eviction, tampering, absent task identity or a different task cause a full fallback; a delta larger than a full view is not emitted. The cache uses SQLite transactions, no daemon and no new authoritative state. It contains only the semantic view, not another copy of full ranking diagnostics. Cache failure does not suppress the full view.

A delta compares task fields, operational fields, scope/query/paths, omission counts, warnings and both knowledge channels. It reports added/changed records, removal from the projection (not a lifecycle change), movement between channels, ordering and cleared fields. A changed statement/summary/qualifier under the same ID is not treated as unchanged. Pure score/reason changes or receipt IDs do not invalidate the semantic view. This is a human/agent view delta, not a new lossless JSON reconstruction contract. `--json --delta-from <file>` remains the original machine delta, with exact full-projection hashes. The `--since` option cannot be combined with `--details`, `--json` or `--delta-from`. No automatic baseline selection. Retrieval still executes before the delta is produced; do not claim CPU savings for retrieval.

## CE5 — Authored compact knowledge

Optional summary and qualifiers are captured through the existing cognition workflow:

```sh
python devtools/agent/agent.py cognition decision 'Full decision text' \
  --subject documents/revision --summary 'Fixed revisions are immutable.' \
  --constraint 'Corrections create a successor.' \
  --exception 'External operational metadata may change.'
python devtools/agent/agent.py cognition checkpoint --promote-required
```

`cognition batch` items can carry the optional namespaced object `compactKnowledge`:

```json
{"kind":"decision","subject":"documents/revision","text":"Full decision text","compactKnowledge":{"summary":"Fixed revisions are immutable.","constraints":["Corrections create a successor."],"exceptions":["External operational metadata may change."]}}
```

The journal carries the author-provided object, promotion inherits it through the exact event, and the durable record stores it beside the untouched full `statement`. This namespaced object intentionally avoids collisions with legacy custom top-level metadata. `knowledge promote` and `knowledge remember` also accept the optional summary/constraint/exception flags for expert use. A conflicting compact representation on an already identical durable record requires explicit supersession rather than silent rewriting. No summary is required; no LLM or automatic semantic synthesis is included. Inputs must be nonempty strings, qualifiers require a summary, and invalid batch metadata is rejected during existing preflight. Existing snapshots are not migrated or rewritten. Existing records keep the historical JSON preview behavior; Agent View and details explicitly label such cues as excerpts, not authored summaries. Authored summaries and all qualifiers are passed without clipping; they count against the existing primary/related budget. If a cue does not fit, it may be omitted by the normal budget rule. Full statements still carry qualifiers. Summary correctness remains the author's responsibility.

## Validation and measurements

14 isolated tests passed on Python 3.13 (semantic view, explicit baseline, task switch, changed same ID, both channels, ordering, cleared fields, eviction, corrupt cache, collision, byte cap, legacy cue compatibility, malformed compact metadata). Three integration tests are supplied for normal cognition/checkpoint, batch preflight and CLI compatibility; they require the full repository. Direct clone failed due to DNS; 24 exact old hunk ranges were independently compared with the published commit. Partial replay is not a full integration run. Canonical release qualification remains required.

Synthetic example (10 primary knowledge records + 1 related cue, authored exceptions and constraints): compact JSON 4431 UTF-8 bytes, pretty JSON 6498, full Agent View 2945, one changed knowledge and exception delta 364, unchanged receipt 46 (all including terminal newline). Prior diagnostic renderer produces 1878 bytes in a comparison with the same semantic fixture and budget metadata, but omits task details, qualifiers and related cue; not content-equivalent. The numbers are byte measurements only, not model token savings or an end-to-end benchmark. CE1–CE2 telemetry can measure actual text output during dogfood.

Next: CE6 conservative self-host policy classification, CE7–CE8 matched A/B/C evaluation on real projects. No new required workflow steps.
