# CS8.1–CS8.3 — Protected residency, retained revisions, restore conditions

Target release: 0.16.60. Base: 0.16.59 (`f06e7e3d60577b1dc7525ea6661022ce92b50fa7`).

## Boundary and invariants

This opt-in experiment separates validity, protection, applicability, placement and recoverability. Protection is not a permanent residency assignment. The normal retrieval, context prepare, begin, checkpoint and completion contracts remain unchanged. The host still controls its actual model input. A successful preview does not mean a host accepted or replaced anything.

Canonical knowledge remains in `.agent-knowledge`. A retained record is historical recovery evidence, never a new active knowledge record. Retention does not infer applicability from masks. The agent must explicitly attest that the record's declared scopes cover applicability, and all later checks may override that attestation in favor of residency. No automatic exclusion by score, budget, age or disjoint mask alone.

## Explicit operations

1. `agent context unit knowledge:ID` — obtain the exact revision reference.
2. `agent context retain 'knowledge:ID@SHA256' --reason 'Reviewed scope coverage; applicable only to ...'` — preserve that exact active scoped decision or requirement and record the reason. Up to 32 references per atomic batch, 256 KiB per record and 2 MiB of record bodies per batch. Duplicate identical revision is idempotent and preserves the original attestation. No changes to canonical knowledge or placement.
3. `agent context sanitize --preview --residency` — opt in to calculating protected residency over the existing sanitation projection. The new `protectedReserve` lists deferred protected references and scopes; `restoreWhen` defines the common conditions for reconsideration. The resident and deferred protected counts are separately reported; reserve references count against the protected budget.
4. `agent context rehydrate 'knowledge:ID@SHA256'` — recover exact retained or live content. The old revision is labelled historical when live content is absent or different. Unversioned lookup never substitutes archived content. A corrupted live knowledge store still fails closed, rather than being silently replaced by history.

The `retain` reason is an explicit human/agent attestation, not a proof of semantic correctness. The existing journal now includes `context_retained_knowledge` with immutable identity/digest/body/reason/captured time, unique `(knowledge_id,digest)`. SHA-256 validates the body, not the authenticity of the author. There is no automatic pruning. Local retention is not a backup or protection from deletion of the workspace.

## Placement and restoration

Only active decisions and requirements with explicit nonempty scope data and an exact retained snapshot can be placed in the reserve in this pilot. No placement is persisted as permanent truth. Every opt-in preview recomputes applicability from the same canonical record set used by retrieval. Reconsideration uses:

- exact live revision, effective lifecycle and status;
- hierarchical scope overlap, including pending archived task scopes;
- complete transitive CheckPolicy impact closure in both directions, for current scopes and observed changed paths;
- all pre-budget retrieval matches and possibly-related candidates, not only selected items;
- current/pending source task, explicit source/evidence references and dependencies.

Unknown/global applicability, unknown changed paths, missing mapping, ambiguous applicability, changed revision or a new relevant match keep knowledge resident. Questions, assumptions, current-task data and pending task envelopes retain their original protection. Retained but relevant knowledge returns in full from the live store; old snapshots are not reactivated. Missing receipt leaves the record resident; corrupt matching receipt blocks preview. The pilot refuses to mix `--residency` with legacy `--defer` (the latter does not guarantee retention). Without explicit `--residency`, all previously protected knowledge remains resident, exactly as in 0.16.59. Disabling the mode is the conservative recovery path; individual approval revocation and scalable policy management are future work.

The restoration obligation is a derived constraint on placement, not a new task/obligation ledger or autonomous watcher. A changed scope/path is observable only when the next preview is built. No protection is asserted for unobserved actions in a closed chat. Future host integration must re-evaluate before dispatch and must not keep using an obsolete preview. The `begin --recover-context` legacy route still uses the original full protected preview.

## History transfer

The existing logical `semantic-history.json` transfer gains version 2 with `retained` rows only when there are retained snapshots. Without them, the wire representation remains version 1. New runtimes read both; old runtimes reject history version 2. Outer handoff remains v2. Retained rows participate in the same bounded prefix-compatible transaction, preserve sequence numbers and reject divergent history. Existing 8 MiB / 50,000 row total transfer limits include retained content. Legacy v1 import never erases a retained suffix. Journal and filesystem still lack cross-resource crash atomicity. Handoff content is not encrypted.

## Verification and limits

Local tests use recovered exact source files (journal/state/history transfer/context units/sanitation) and the exact first 215 lines of canonical knowledge.py (load/validate/effective lifecycle functions), with a policy fixture for residency unit tests. No full checkout or live host. The canonical suite includes two additional integration tests for real CheckPolicy/CLI and actual handoff. No claim of actual model-token savings, automatic host replacement, comprehensive semantic applicability, or complete CS8.4–CS8.7. Preserve ordinary workflow and keep the new mode experimental until real comparative validation.
