# Project Language Profile (MALA)

The project may opt into language-aware **durable knowledge projection** (`begin`,
`context prepare`). Existing projects without the profile keep the 0.17.6 lexical
path. This is not a translator or an assertion of semantic relevance.

## Initial selection

Use known human preferences and the languages of project documentation/knowledge.
Do not infer the developer's language from `LANG`, the OS or programming languages.
For a new project the normal Bootstrap accepts optional explicit language flags:

```sh
python AGENT-DEVTOOLS-BOOTSTRAP-RUN-ME.py --primary-language ru --language en
```

The source CLI equivalent is `python agent.py bootstrap <target> --primary-language
ru --language en --apply` (plus its existing preset options). Without flags the
agent may set the profile during ordinary setup, once the project's languages are
known. For an existing project edit its root `agent-tools.json` directly. Runtime
updates preserve consumer configuration; forced preset specialization preserves
this profile, and does not replace a different profile implicitly.

## Project-owned configuration

The following is a fragment to merge into the existing config, not a replacement
for the project's check/verification settings:

```json
{
  "languageProfile": {
    "version": 1,
    "primary": "ru",
    "languages": ["ru", "en"],
    "lexicalAnalysis": {
      "morphology": "light",
      "corpusWeighting": true,
      "identifierTokenization": true
    },
    "overrides": {
      "stopWords": {
        "add": ["приступай"],
        "remove": ["change"]
      },
      "protectedTerms": ["beforeunload", "медиатека"],
      "termWeights": {"галерея": 1.5, "сценарий": 0.5},
      "lexicalAliases": {
        "unsaved-changes": ["несохранённые изменения", "dirty state", "beforeUnloadHandler"]
      }
    }
  }
}
```

Values are examples only, not automatically selected defaults for a particular
project. No language review or additional CLI command is mandatory.

- `primary` must be included in `languages`. Lowercase language tags; built-in
  stop-word and light morphology packs for `ru` and `en` (including regional
  variants), Unicode tokenization for other tags. The primary language is a
  preference, not an instruction to ignore other scripts.
- `morphology` is `light` or `none`. Light normalization uses bounded suffix
  rules, not full lemmatization. Original words remain available for exact
  matching and diagnostics. Exact matches receive higher weight than stems.
- `identifierTokenization` splits camelCase, snake_case and compound identifiers
  while retaining the complete identifier. It is not a programming-language parser.
- `stopWords.add/remove` are project deltas, with conflict validation after
  normalization. `protectedTerms` preserve exact terms against stop lists and
  stemming. All three are single-term lists (phrases belong in alias declarations).
- `termWeights` are finite multipliers in [0,4], applied to normalized terms;
  zero excludes that lexical signal, not the knowledge record. These settings
  cannot override explicit ID/scope/path applicability or verification gates.
- `lexicalAliases` declares groups of equivalent phrases for lexical evidence
  only. Group labels are local identifiers, **not** scopes, knowledge IDs or a
  second component registry. Phrases are contiguous, light-normalized and
  explicitly authored; no automatic translation. Conflicting normalized
  groups are rejected. At most 128 groups, 16 phrases per group, 8 words per
  phrase. Use existing `knowledgeRelevance.queryAliases` plus `scopeMap` for
  actual declared scope mappings; exact phrase matches take priority, and
  unambiguous light normalization may help with inflections.

The project keeps only its deltas to runtime packs. No new external dependencies,
server, persistent language index or inferred semantic classification.

## Adaptation in ordinary work

A per-projection corpus computes document frequency among eligible knowledge
records. Repeated occurrences in one statement do not increase that frequency.
Bounded IDF weighting decreases common terms' lexical influence; for fewer than
five records a conservative floor avoids suppressing all useful terms. The
ranking still cannot establish applicability, and lexical evidence alone cannot
authorize full disclosure of long constraints. A previous task's goal alone is
not a reliable content match.

When a concrete miss/noise is found, the agent may update the existing project
profile or the existing scope mapping during native work. Prefer a specific
phrase equivalence over globally excluding an important domain word. Compare the
same query against the same eligible corpus and budget; existing diagnostic
snapshots preserve the language-policy fingerprint and selection reasons. Do not
mass-tune terms or add rules merely to satisfy workflow.

`retrievalDiagnostics.lexicalAnalysis` reports profile/rule fingerprint, language
packs, corpus size, common query terms and alias group count. Guidance can
recommend an initial profile when Cyrillic queries and Latin subjects are
observed, or review of high-frequency terms when useful. Both are advisory,
subject to the existing guidance override/dedup policies. Invalid profile config
produces a diagnostic and falls back to legacy retrieval, without relaxing gates.

Configuration changes take effect on the next projection: the derived corpus
is built from current canonical records, not an independently persistent term
index. Canonical knowledge, IDs and revision fingerprints are not rewritten.

## Current boundaries

This slice adapts durable knowledge projection, not the independent SQLite FTS
repository search (`context search`). It does not ship domain-specific preset
libraries or claim comprehensive linguistic coverage for any language. Extend
language packs and project rules only with observed retrieval needs and
regression cases. Language identification is not automatic, and normalized
matches remain heuristic; review protected requirements through their exact
source. The full Gipric corpus was not supplied; regression fixtures model the
observed query and noise pattern rather than replaying private project data.

## Selective retrieval (0.17.8, lexical rules v2)

The fourth Gipric dogfood found higher recall sensitivity but substantially
more irrelevant records with the initial MALA algorithm. A stage/type bonus
and a hard lexical cap also reduced ranking resolution. The new rules operate
only when the project has opted into a valid `languageProfile`; no new schema
keys or mandatory commands are required. The existing no-profile path retains
its legacy selection rules.

1. Keep original token/phrase spans on both sides. A full identifier, its
   fragments, repeated terms and an alias covering the same span do not count
   as several independent clues. Short mixed-case tokens such as `WebP` retain
   exact matching without generating a `web` clue. A phrase cannot be formed
   across canonical record fields.
2. Distinguish exact identifiers, declared lexical aliases, exact words,
   normalized words and identifier components. Normalization is still a
   heuristic; a stem such as `стать` does not independently admit a record.
3. Admit a primary lexical candidate on sufficient independent evidence:
   a sufficiently weighted complete identifier/declared phrase, corroborated
   literal terms, or an adjacent corroborated pair of normalized words. Weak
   independent evidence may be a bounded related cue; isolated morphological
   matches and identifier fragments do not independently admit a candidate.
   Source-task goals and stage/type bonuses are not admission criteria.
4. Ranking uses `60*w/(w+4)` for independent lexical weight, rather than a hard
   cap of 30. Stage/kind and confidence adjustments are reduced to one tenth
   in the language-profile path. Component evidence has a bounded contribution.
   Explicit ID, scope, source and declarative applicability remain independent
   of lexical admission. Lifecycle and protected disclosure rules are unchanged.
5. An explicitly protected term has a frequency-weight floor before project
   multipliers; it is not automatically an applicable knowledge record. This
   separates domain-term importance from an unconditional admission rule.

`retrievalDiagnostics.lexicalAnalysis` now distinguishes lexical primary,
related and rejected counts from final structurally augmented candidate counts.
Bounded selected/rejected examples carry source-form pairs, token-span ordinals,
channels and weights. These are heuristic observations, not semantic truth or
an assertion that a rejected record is inapplicable. Full details are not part
of normal compact CLI output; saved projection diagnostics retain bounded
metadata. Rule version 2 changes the effective profile fingerprint without
changing canonical knowledge revisions.

A linkage opportunity identifies at most one delivered record without a known
supported link, even when some other records are linked. The agent may connect
its canonical record to an implementation source **only after actually
establishing the relationship**. It is not a request to classify the repository.
The low-discrimination Guidance names observed query terms. Tune locally only
if there is demonstrated noise; do not make a frequent domain word a stop word
solely because it is frequent. Compare the same `context prepare --task ...
--stage planning --budget 1400 --json` inputs in an isolated project copy or
other non-destructive evaluation; keep the corpus and structural applicability
fixed. Prefer a small explicit phrase equivalence to broad weight changes.

The new regression corpus (`tests/fixtures/selective_retrieval_corpora.json`)
contains independent synthetic content and CNC geometry examples. It does not
contain the full private Gipric corpus or reproduce its 13 historical queries.
On the fixed 12-query synthetic comparison, profile-based retrieval delivered
13/13 required records with both rule versions; irrelevant deliveries fell
from 12 to 1 (optional deliveries 2 to 1). Legacy delivered 12/13 and zero
irrelevant records. These are bounded fixture results, not a guarantee of real
corpus recall, and the complete Gipric replay remains an acceptance task.
