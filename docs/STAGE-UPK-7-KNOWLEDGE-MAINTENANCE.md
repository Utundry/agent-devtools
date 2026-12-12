# UPK-7C — Knowledge Maintenance (first candidate)

Affected Knowledge is advisory. `begin` captures bounded observations of explicit
project-relative `anchors` (including one hop of `sourceRefs`) and already-dirty
Git paths in the existing local guidance state. `work complete` review previews
and reports compare those observations, declared changed paths and new dirty
paths when HEAD matches. The existing applicability map supplies direct component
and bounded dependency relationships. Neither modification nor unchanged hashes
establish semantic truth, authorship, acceptance or successful verification.

Only Markdown heading fragments are resolved at section granularity; other
fragments use a file-granularity observation. Missing/ambiguous Markdown anchors
are unavailable, not unchanged. The scan is limited to 128 distinct files, 2 MiB
per file and 16 MiB total, and up to 4096 active records / 32 anchors per record.
Exclusions, path traversal and symlinks are rejected. Coverage is explicit. No
Git history inference is made after HEAD changes. A task started before this
runtime may have no observation baseline; this is reported, not reconstructed.

A completed review can report observed revision changes separately from the
agent's attestation. No individual review commands are mandatory. Canonical
content and lifecycle are never changed by diagnostics.

## Exact interactive knowledge references

Context projections now add an optional `shortRef` (e.g. `~K13ab45cd67ef`) and
full `revisionRef`. The short name is derived from task identity and exact
reference. It is not a permanent ID; it cannot resolve in another task. The
existing context usage SQLite holds a bounded mapping (512 per task, 8192 total),
never recycling an assigned name. If the mapping is lost or exhausted, use
full references. Old aliases retain their exact meaning but do not imply content
retention. `context expand`, the knowledge side of `cognition checkpoint
--represented-by`, and `verify ... --criterion` accept these references; writes
store full references and still require an eligible current revision.

## Compact representations

Existing authored `compactKnowledge` is preferred. Optional
`compactKnowledge.statementSha256` is the SHA-256 of the UTF-8 normalized
`statement` (the extracted Markdown body for Markdown knowledge). An unbound
legacy summary is labeled as an unbound cue; it is not rewritten or migrated.
A mismatched bound summary falls back to the statement/excerpt and reports stale
compact status. A cue is not a replacement for reading critical full constraints.

## Recovery and delivery

The normal begin receipt adds scope-based `pendingRelevance` with direct,
related, disjoint, unknown and unevaluated counts. Related entries include exact
archived references and relevant acceptance/blocker states. Full protected
recovery and dispositions are untouched. A concise completion summary omits
zero promotions; the structured fields are unchanged. Existing Guidance adds
`knowledge.affected` with on-change delivery and project overrides.

## Remaining scope

This candidate does not provide typed E/V/F/T aliases, individual durable
review-confirmation attestations, evidence-freshness aggregation per knowledge,
full historical Git change reconstruction, general code symbol anchoring,
complete KQF catalogue or guidance at every check/verify boundary. Recovery
classification uses declared scope only and examines at most 512 pending rows;
the existing pending history read still enumerates the archive. No claim is made
that the real Gipric agent workflow or all KM-AC criteria have been qualified.
