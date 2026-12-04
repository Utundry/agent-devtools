# R1 — Unified scope mapping and shadow relevance

Base: 0.16.50, commit `41d879a94d51eb79d64b4c07572888cbe0175941`.

## Contract

The existing Agent Check policy remains the sole feature registry. An optional
`knowledgeRelevance` section in that policy declares human-readable scope
prefixes against existing feature IDs:

```json
{
  "knowledgeRelevance": {
    "version": 1,
    "scopeMap": {
      "documents": ["docs"],
      "documents/signed": ["docs", "contracts"]
    }
  }
}
```

This is a fragment of a check policy, not a second registry. Matching is casefolded,
slash-normalized, and segment-boundary based. The longest declared prefix wins;
exact existing feature IDs are also accepted. All supplied scopes are combined.
An absent record scope falls back to its subject. Empty, unrecognized, and mixed
recognized/unrecognized scopes are UNKNOWN; exact `project` or `global` is GLOBAL.
Missing mappings do not mean NONE. Mapping validation does not affect check selection.
Explicit feature matches are provisional hints, not proof of exhaustive applicability.
No fuzzy inference, dependency expansion, anchor or file-path inference is added
in R1. Legacy scope and subject remain canonical and no knowledge migration occurs.

## Passive shadow

After normal `prepare_context` finishes, an optional, best-effort comparison
classifies the same lifecycle/semantic-status-eligible records and writes the
latest diagnostic to `.agent-work/last-relevance-shadow.json` (or the configured
work root). It does not modify the primary/related selection, order, reasons,
budget, API output, or existing efficiency telemetry. No routine CLI invocation
is added; projects with no experiment configured produce no new file.

The sidecar contains the existing projection ID, registry/mapping fingerprint,
coverage counts, disjoint legacy candidates and selected IDs, UNKNOWN selected
IDs, extra direct/global matches, and elapsed compute time (excluding the final
sidecar write). Compare the projection ID with `last-context-projection.json`
before using the report; a missing ID or mismatch means do not treat it as current.
Malformed configuration is diagnostic-only; the previous report is replaced with
`unavailable` or `disabled` where possible. If a sidecar write fails, retrieval
continues and a stale report must not be interpreted as current. Report IDs are
not included in normal agent context. Latest-only diagnostics are not a durable
history or a new source of knowledge.

`disjointLegacySelectedIds` is a counterfactual, **not an authorization to drop
records**. A legacy candidate is not ground truth, a component match is not proof
of semantic relevance, and UNKNOWN/GLOBAL must never be treated as disjoint.
No hard exclusion, soft ranking, or change to verification is enabled in R1.
The self-host experiment supplies explicitly chosen initial aliases; it does not
force classification of the old knowledge base. Existing conservative UNKNOWN
fallback for work modules is retained, not replaced with narrower test selection.

## Qualification

- Unit tests cover exact/prefix/boundary semantics, mixed and missing scopes,
  explicit global, mapping validation, arbitrary-precision masks, fingerprint
  changes and counterfactual comparison without mutation.
- Integration tests exercise actual CheckPolicy and prepare_context before and
  after opt-in, invalid/removed mapping, and unchanged check plan. Run these on the
  complete checkout along with canonical release qualification.
- Dogfood: run ordinary work/knowledge projection on scoped tasks, inspect the
  sidecar only when needed, compare projection IDs and review disjoint selected
  records against labeled requirements. Collect representative duration and
  classification coverage; no token savings are claimed from a shadow experiment.

R2 may improve registry reuse and bit-index caching only after shadow results
justify it; R4 hard filtering requires independent recall evidence and explicit
complete applicability, preserving legacy fallback and mandatory obligations.
