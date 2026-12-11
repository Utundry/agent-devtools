# UPK-7A — Knowledge effectiveness (0.17.3 candidate)

## Observed motivation

The first Gipric dogfood report for 0.17.2 describes 25 durable records, zero
primary candidates and zero budget omissions (budget 1400), six lifecycle
exclusions, fourteen irrelevant records, five weak candidates, two delivered
cues. The goal had no explicit scope or paths. Common Russian terms participated
in weak matching; known storage and verification rules were missed. Markdown
sources were configured but unmarked. This is a report of one run, not the raw
corpus, exact query or a controlled A/B experiment. Regression tests are
synthetic reconstructions of the failure classes, not an exact replay.

## Contract

- Lexical matching excludes bounded Russian/English stop terms before scoring
  or evaluating source-goal/record overlap. Existing duplicate-overlap
  tokenization and canonical record fingerprints remain unchanged. No stemming,
  automatic translation or model calls. Explicit scope/path matching is not
  filtered by stop terms.
- Weak cross-task cues can use multiple specific terms in the record even when
  the previous task goal differs. They remain weak, not primary or proof of
  applicability. Declared component relationships rank ahead of lexical cues;
  record overlap ranks ahead of prior-goal-only overlap. Existing authored
  `compactKnowledge.summary` is preferred as a tiebreaker and delivered intact
  with qualifiers if it fits; a mechanical excerpt is not called a summary.
- `knowledgeRelevance.queryAliases` is an optional extension to the existing
  check-policy relevance registry. It maps explicitly authored phrases to
  existing scope IDs or component IDs. No separate taxonomy or stored scope
  is introduced. Matching uses casefolded NFC Unicode word sequences, exact
  token boundaries, no morphological guessing. Configure separate inflected
  forms where needed. At most 256 phrases, 128 characters and eight words each,
  at most 16 mapped scopes. Unknown/global mappings and ambiguous normalized
  duplicate phrases are rejected. Only `selectionMode: applicable`, when there
  is no declared task scope, uses derived scopes for additive applicability.
  Shadow/prefer modes do not change selection through aliases; explicit scope
  always wins. The check suite planner and task state are not modified. Invalid
  relevance configuration falls back to canonical lexical matching as before.
- Projection JSON exposes `knowledgeCoverage` and `retrievalDiagnostics`.
  These are observations, not knowledge-quality scores. Empty primary reason:
  `no-records`, `no-lifecycle-eligible-records`, `no-primary-candidates`,
  `budget`, or `selection-filtered`. No candidate is not proof that no knowledge
  is applicable. `hasPaths` includes current task changed files. Unscoped records
  may still be classifiable through existing subject fallback.
- Configured Markdown coverage counts discovered documents, documents with
  canonical records and records (not the unknowable denominator of all knowledge).
  Zero matched files and zero records in existing files are different cases.
  No scan or migration of unconfigured sources; strict source validation is
  unchanged. Zero semantic records is advisory, never a gate.
- `begin` renders one concrete reason for an empty primary selection, bounded
  weak cue explanations, source coverage where useful and optional alias-derived
  scope. Archived-task count does not assert relevance. No mandatory command.

## Example

In the existing `agent-check.policy.json`, assuming feature `storage` exists:

```json
{
  "knowledgeRelevance": {
    "version": 1,
    "selectionMode": "applicable",
    "scopeMap": {
      "gipric.storage": ["storage"],
      "gipric.gallery.storage": ["storage"]
    },
    "queryAliases": {
      "очистка ресурсов": ["gipric.storage"],
      "очистки ресурсов": ["gipric.storage"],
      "garbage collection": ["gipric.storage"]
    }
  }
}
```

This is illustrative, not the actual Gipric policy. Keep existing features,
source rules, suites and mappings. Add aliases only for known relationships.

When `agent-tools.json` already configures `knowledgeSources.markdown.include`,
edit the relevant existing documentation section with native tools. Example:

```markdown
## Resource retention
<!-- knowledge: {"id":"D-storage-retention","kind":"requirement","subject":"gipric.storage","scope":["gipric.storage"],"status":"active"} -->

Never delete a resource reachable from any retained revision.
```

Use the actual project ID and scope; do not copy this illustrative rule into an
unrelated project. A directly documented fact does not require cognition or
JSON mirroring. For already captured events, use existing exact matching or the
explicit represented-by mechanism as appropriate. Do not mark unrelated
historical documents to satisfy a numerical quota.

## Deferred

The raw Gipric projection, starting corpus, original goal and policy were not
supplied. Exact replay, genuine agent A/B/C comparison and actual model token
measurement remain unqualified. External evidence import, granular check reuse,
affected-knowledge maintenance and archive relevance are follow-up work; this
iteration does not alter gates, verification contracts, lifecycle validation,
recovery history or release policy.
