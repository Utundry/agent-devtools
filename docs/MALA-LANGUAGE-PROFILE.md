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
