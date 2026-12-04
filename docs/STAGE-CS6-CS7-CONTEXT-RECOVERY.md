# CS6–CS7: selective recovery and lifecycle integration

Baseline: 0.16.58, `ec9974241da9c5d3ae46812def070794b25c4dbb`.
Candidate: 0.16.59. Stdlib only. No new database or mandatory workflow stage.

## Exact recovery

`agent context rehydrate <ref@sha256> [<ref@sha256> ...] [--max-bytes N]`
resolves existing CS1 task, event and knowledge references. At most 16 distinct
references; default compact UTF-8 JSON result limit 256 KiB (1 KiB–2 MiB).
No semantic selection, substitution of a changed revision, clipping or partial
success: unavailable references or an oversized result return blocked with
individual statuses and no recovered content. Use `context unit` to obtain a
current exact reference. The budget measures the successful JSON packet, not
actual model tokens, subprocess output, or cumulative chat context.

`agent begin --recover-context` is an explicit recovery boundary, including
when combined with `--handoff PATH`. It reuses CS3–CS5's protected preview
instead of executing a second canonical prepare. A blocked preview returns 2
with diagnostics; the work item may already have been entered/restored. It
cannot be combined with `--no-context`. It does not imply a host reset. A legacy
handoff without semantic history blocks the combined explicit recovery request.
Ordinary `begin` still uses the canonical projection and provides a compact
warning only for pending archived tasks or unavailable history. It reads the
existing pending-boundary projection, not a second obligation ledger.

`begin --json`, `cognition checkpoint --json` and `work complete --json` add a
current task revision receipt. A receipt is not a permanent archive, verification
attestation, or claim about LLM memory. Normal checkpoint and completion gates
and routine text remain intact. CS2 archives outgoing task boundaries on normal
replacement or clear. No automatic knowledge deferral or history deletion.

## Portable semantic history

Handoff v2 includes `semantic-history.json` in the SHA-256 manifest with a
validated count receipt in `handoff.json`. v1 remains readable with explicit
`not-included-legacy` status. v1 readers reject v2 rather than silently ignoring
the new data. No changes to the inner checkpoint/snapshot formats.

Export reads both existing journal tables in one read transaction (including
committed WAL content). Only known columns are serialized; no raw SQLite,
executable SQL, runtime cache or third-party dependency is transported. The
payload contains recorded observations, task snapshots and potentially sensitive
project notes; treat it as a private project artifact. It is not a redacted chat
transcript. Caps: 8 MiB compact JSON and 50,000 rows total; fail explicitly if
exceeded, never silently omit rows. This cap is additional to the existing
preservation size budget. Future selective transfer for very large histories
requires an explicit completeness/lineage contract.

Import validates IDs, metadata, ordering, unique identities, snapshot digests
and the manifest before applying files. Existing event SHA-256 references include
sequence numbers; preserve them rather than renumbering. Each known table must be
prefix-compatible with the target (an empty table is a valid prefix); insert
only missing suffix rows, preserve a longer compatible target. Divergence fails
closed even with `--force`. Forced v2 restore also stages the outgoing task
snapshot using the existing archival contract. No automatic merge of independent
histories. Journal DB and sidecars are forbidden in the inner preservation
payload/deletions, with resolved path checks. The inner restore still verifies
its own archive independently. Preflight/staged journal additions occur in one
SQLite transaction around the existing restore; they roll back when the restore
raises. This is NOT a crash-atomic transaction across SQLite and filesystem:
partial filesystem restore or commit failure requires inspection before retry.
Run with a quiescent workspace; no guarantee against concurrent external file
writers. No new verification PASS, evidence or durable knowledge is inferred
from imported journal entries. Existing preservation/base requirements for
source files and `.agent-knowledge` still apply. Legacy v1 restore retains its
previous behavior. Separate checkpoint/preserve artifacts still do not carry
this additional history; use handoff v2 for cross-machine transfer.

## Verification

- 11 new recovery tests against real SQLite and exact published dependencies.
- 25 regression tests CS1–CS5 (13+12) passed locally.
- Three new handoff integration scenarios exercised actual outer handoff and
  archive safety with simulated inner preservation and brief; not full-system
  certification. Four integration tests included for the full release suite.
- Policy explicitly classifies both new work modules under existing features.
- Full checkout was unavailable (DNS); exact Git blob identity verified for
  handoff.py, task_history.py and policy, and 12 edited hunk regions verified
  against pinned connector source. Full release suite required at publication.

## Next

CS8 must define a host-owned replacement contract and actual delivery/acknowledgment
boundary. CS9 must measure real long-dialogue quality and token usage. Browser
ChatGPT history cannot be altered by this Python runtime; no physical chat-context
sanitation or end-to-end economy has been demonstrated here.
