# R9.1–R9.4 — applicability-first retrieval and useful entry output

Candidate 0.16.68; base 0.16.67, `bf812a25aa651e1fecf59ff94db6b14817ddc042`.

## Observed problem

Two agent reports from `parametric.fig` described empty/irrelevant knowledge
selection, counts instead of useful entry content, and excessive CLI work.
The archived project contains an actual materializer task with 12 pre-existing
records and a later semantic-closeout verification task with 30 records.
Baseline entry replay selects 0 and 2 primary records respectively. The
units decision and the supersession finding are not delivered. The former
shares no lexical terms with the new task; the latter's composite subject
and seven overlapping terms are rejected by the source-task-goal gate.
The archived CLI telemetry also exposed `--help` incorrectly counted as exit 2.

## Design

- Retain the single existing CheckPolicy feature registry, ScopeMapping and
  RelevanceIndex. Add opt-in `knowledgeRelevance.selectionMode: "applicable"`.
  Existing `shadow` and `prefer` configuration remains supported; no required
  policy migration, numerical masks in durable records, or new storage.
- Direct/global classification is an independent positive admission over
  lifecycle-eligible records; it no longer has to pass lexical matching.
  Prior lexical candidates remain eligible. UNKNOWN (including partial or
  missing classification) is not proof of disjointness. No hard exclusion of
  disjoint candidates. Forward dependency matches become bounded related cues
  if they were not already primary. Explicit global task scope is broad.
  Existing scope-to-feature and subject fallback rules remain authoritative
  classification inputs, with their existing unconfirmed coverage provenance.
- Direct/global decisions and requirements precede other matches. They are
  not removed by lexical near-deduplication. Reserve their cue costs in the
  existing primary budget before upgrading individual records to full text.
  Legacy excerpts can use 300 characters here; authored summaries and
  qualifiers are retained intact. Budget exhaustion is reported, not a
  guarantee of exhaustive constraint delivery. This is not a new protected
  L0 budget or modification of the host compaction protocol.
- Without a configured applicable map, a corroborated composite subject
  leaf match (at least one matching leaf word of length >=4 and at least
  three existing lexical overlaps) is enough to admit a record irrespective
  of the source task goal. Weak lexical filtering and the existing tokenizer
  for other purposes are retained. The change is positive evidence, not
  an assertion of semantic correctness. The earlier source goal remains
  provenance, never a veto on direct applicability.
- Normal and verbose `begin` render primary and related knowledge with the
  existing Agent View item renderer. Counts alone are insufficient. Excerpts
  are labeled and expansion references remain available. On a zero-primary
  entry with 1–12 lifecycle/semantic-eligible records, offer a separately
  labeled active catalogue under the unused primary budget (240-character
  legacy excerpts; authored summaries untouched). A catalogue is not a
  relevance match: `selectedRecords` remains truthful, catalogue content has
  separate `entryCatalogue*` fields, and duplicate related cues are omitted.
  No catalogue for ordinary `context prepare`, explicit history, protected
  sanitation or `begin --no-context`. It is accounted as knowledge content
  in the existing canonical projection accounting; primary/related retrieval
  selection metrics remain distinct. No claim about actual provider tokens.
- Keep old shadow/prefer baseline comparison fields meaningful. In applicable
  mode compare to current lexical retrieval, not to the already augmented
  candidate set. This comparison baseline includes the subject corroboration
  repair; it is not a replay of an old engine version.
- Correct CLI metric for SystemExit(0) while preserving exit behavior.
- CLI/workflow contract versions 44/26. No new routine phase or mandatory
  action; use existing scope identifiers where known.

## Activation example

Merge the following into the existing `agent-check.policy.json` for the
archived sample project. This is deliberately a coarse map onto **existing**
features, not a replacement of the project's verification configuration.
For more precise retrieval, project authors can review a finer scope map.

```json
{
  "knowledgeRelevance": {
    "version": 1,
    "selectionMode": "applicable",
    "scopeMap": {
      "cnc-param-geometry": ["source"],
      "parametric-cnc-studio": ["source"],
      "agent-devtools": ["devtools-regression"]
    },
    "dependencyDepth": 0
  }
}
```

```sh
python devtools/agent/agent.py begin --goal "Implement materializer" --scope cnc-param-geometry/materialization
```

This scope may be supplied when opening a new task. Do not start a duplicate
work session just to reclassify an active task. Existing `context prepare
--scope ...` is available for additional read-only retrieval when needed.
No automatic language-based scope guessing or automatic classification of
all records. Unknown scope retains lexical fallback; a large unmatched
corpus is not dumped. File-path-derived applicability, one-action knowledge
revision and review corroboration require separate qualification.

## Qualification

- Exact published blob hashes verified for all modified runtime preimages
  from the supplied 0.16.67 installed runtime. Test on a disposable copy,
  never alter the archived application's project or managed stores.
- Ten new tests exercise mask admission, language changes, retained lexical
  candidates and related cues, lifecycle filtering, constraint reservation,
  corroborated subject admission, real entry delivery, small/large catalogue
  behavior, and CLI exit-code telemetry. No external dependencies.
- Actual entry replay uses the archived task goals and records created before
  the archived task start time, copied into temporary fixtures. Later
  in-place lifecycle edits cannot be perfectly undone; this is a corpus
  reconstruction, not a replay of the actual provider interaction.
- Baseline materializer: 0 primary, 0 related. Candidate without a map:
  11 active catalogue cues, ~1339/1400 estimated catalogue tokens; the actual
  sourceUnit no-rescaling sentence is visible. Candidate with the example
  map and explicit scope: 8 primary, 0 related, ~1390/1400 estimated tokens;
  the units decision is present and the same prohibition is visible.
- Baseline supersession task: 2 primary, 2 related, ~277 primary tokens;
  the direct finding absent. Candidate without a map: 3 primary, 2 related,
  ~425 primary tokens, direct finding first. With the example map and
  scope: 3 primary, 2 related, ~464 primary tokens. Text is now delivered.
- These are delivery/coverage improvements, not demonstrated LLM correctness,
  time/token savings, or real cross-host continuity. Real agent dogfood
  remains the acceptance gate. The corpus and private paths are not checked
  into the public repository.

Deferred R9.5–R9.6: capture/supersede ergonomics, accurate knowledge review,
repeat-check diagnostics, and matched real-agent runs. Do not widen the
feature set before observing the effect of this change.
