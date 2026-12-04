# R2 — Scope-input interning, bounded dependencies and shadow history

Baseline: 0.16.51, commit `021950187e33353dd8a314177a61a4a8b21437ea`.
R2 remains shadow-only. It neither changes knowledge ranking/filtering nor
modifies CheckPolicy's verification selection. No new required CLI operation,
durable knowledge schema, service or third-party dependency is introduced.

## Derived classification index

R1 classified every eligible knowledge record independently. R2 interns the
complete effective scope vector (explicit scope or the existing subject fallback)
within one projection. Identical vectors share one Classification irrespective of
record IDs, statements, anchors or record types. The index is keyed by exact
strings; semantic classification and normalization remain owned by ScopeMapping.
Invalid vectors follow the ordinary classifier rather than being cached.

An optional persistent snapshot can carry classifications between CLI processes.
Only previously unseen/changed effective inputs are recalculated; an input still
shared by another record remains reusable. Unused vectors are removed from the
next snapshot. Changes to statements alone need not invalidate classification
because statements are not inputs to R1 mapping. Registry/mapping fingerprint
changes invalidate the entire snapshot; index version changes also invalidate it.
Hexadecimal masks retain arbitrary precision. Malformed snapshots or entries are
recomputed, not used as authorization to exclude knowledge. The index is
replaceable and is never read by legacy retrieval or evidence validation.

Optional additions to the existing `knowledgeRelevance` policy section:

```json
{
  "version": 1,
  "scopeMap": {"documents": ["docs"]},
  "dependencyDepth": 1,
  "persistIndex": false
}
```

Defaults: one forward hop, no persistent index. `dependencyDepth` is an integer
0..3, and `persistIndex` is a boolean. No independent component registry is
introduced. Local scope interning is active whenever the shadow experiment is
configured. Persistent reuse is opt-in because it is not uniformly cheaper than
reclassification. Projects that did not opt into shadow remain unaffected.

## Bounded expansion

For SCOPED tasks, traverse the existing directed `features.*.affects` edges for
at most the configured number of hops. Cycles terminate by a visited mask.
This is a hypothetical preference, not proof of semantic relevance and not a
replacement for the transitive safety closure used by CheckPolicy. Direct
intersection has priority over indirect intersection. GLOBAL/UNKNOWN retain R1
semantics and are never converted to disjoint/indirect by a partial mask.

The existing R1 `relations`, `disjointIds` and `additionalComponentMatchIds`
remain direct-only for compatibility. Separate `expandedRelations`,
`indirectIds`, `expandedDisjointIds`, `expandedDisjointLegacySelectedIds`,
`expandedDisjointLegacySelectedRelatedIds` and `expandedAdditionalComponentMatchIds`
expose bounded expansion. The report includes actual expanded task features,
mask and configured depth. Compare registry fingerprint AND depth when comparing
expanded results. No filtering, ranking or skipping of checks is enabled.

## Local diagnostics

The existing `last-relevance-shadow.json` remains the detailed last report.
`relevance-shadow-state.json` in the same work root stores an optional index
snapshot plus a ring of the latest 64 successful shadow comparisons. History
stores aggregate counts, timing, task/projection ID, stage, registry fingerprint,
expansion depth and cache statistics, not copied knowledge text or lists of IDs.
`localHits`, `persistedHits`, `misses`, `uniqueInputs`, `invalidEntries`,
`prunedInputs`, and `resetReason` are diagnostic counts. A hit is classification
reuse, not evidence that the agent used the knowledge.

`elapsedMs` includes shadow computation and state read, not the state write or
final report write; `stateWriteMs` measures the state write separately.
`stateWriteStatus=unavailable` is nonblocking. Compare the latest report's
projection ID against `last-context-projection.json` as in R1. Malformed or
missing state is rebuildable. Atomic replacement uses a unique temporary file;
concurrent writers are last-writer-wins, so history is not an authoritative audit
log. Disabled/unavailable shadow retains earlier historical observations; it does
not append a successful observation. Turning off persistence while shadow remains
active removes the persisted index on the next successful state write.
No extra context is injected into the normal CLI response.

## Benchmark and decision

Run `python scripts/benchmark_relevance_index.py`. It asserts parity for each
comparison using synthetic scope vectors, a registry protocol fixture, 32
components and 9 repetitions by default. It measures shadow comparison, NOT
knowledge loading, old retrieval scoring, LLM tokens, or total task latency.
The persistent mode includes state read/write/history; direct and memo modes
exclude history I/O, so this is not a complete like-for-like production benchmark.

Observed Python 3.13.5 medians (ms, representative local run):

| Records | Distinct vectors | Direct | Local interning | Persistent + state I/O |
|---:|---:|---:|---:|---:|
| 60 | 12 | 0.1331 | 0.1010 | 0.8330 |
| 1000 | 32 | 1.7420 | 0.9998 | 1.7241 |
| 1000 | 1000 | 1.8104 | 2.2685 | 9.3853 |
| 10000 | 32 | 20.0343 | 11.4447 | 12.8871 |
| 10000 | 10000 | 21.3001 | 27.6435 | 113.2798 |

An earlier per-record cache experiment was slower than direct classification
on all three tested sizes. The shipped candidate therefore interns by effective
scope input instead of record ID. Persistent reuse is disabled by default; its
benefit requires actual repeated complex inputs and must be measured by dogfood.
Local interning can also be slower on all-unique data. No claim of context token
savings or end-to-end acceleration is made from this benchmark.

## Qualification and next steps

Six existing R1 pure tests and six R2 pure tests passed in the isolated source
subset. The R2 tests cover dependency depth/direction/cycles, config, shared
inputs, invalidation/pruning, malformed cache, >64-bit parity and bounded history.
Two additional integration tests exercise actual prepare_context, persistent
reuse, scope edits, unchanged retrieval and nonblocking state write failure.
The complete checkout and canonical qualification were not available locally;
run the full existing release workflow on the published baseline before publish.
No policy classification was narrowed: previously unclassified work modules
continue to trigger the conservative UNKNOWN fallback.

R3 should review scope provenance/inheritance, preserving incomplete/unknown
classification instead of treating inherited task scope as exhaustive. Real
shadow history and labeled recall checks are required before R4 can affect
retrieval. A persistent index must remain optional unless end-to-end benefit
is demonstrated on representative projects.
