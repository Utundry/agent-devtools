# CE1–CE2 — Context economy accounting

Baseline: 0.16.53, `730a7bd063b5517a260d1c27ae7f18d4f801feeb`.

## CE1: distinguish semantic repetition and technical equality

Four SHA-256 fingerprints of compact, sorted UTF-8 JSON:

- `taskState`: the visible task projection, not the timestamp of the task file or all private task state.
- `knowledgeContent`: ordered primary and related channels, including identity and visible semantic fields, excluding score, reason and the mechanically derived expansion reference. Changes of visible text under the same ID, channel membership, ordering, mode, confidence and semantic references remain detectable. Changes outside the visible projection are intentionally not measured here.
- `operational`: the actual operational projection, including the next safe action and required work.
- `canonicalProjection`: the entire canonical projection body before its volatile efficiency receipt and runtime warnings. This differs deliberately from the existing machine-delta exact wire fingerprint, which still hashes the entire supplied JSON including telemetry. No delta contract change.

The preceding projection of the same task is the comparison baseline. An old-runtime or unmeasured gap is not treated as identical. A repeat is a measurement of output repetition, not proof of model memory or use. The old `repeatedProjection` field for new records now means canonical body equality. Historical `repeatProjections` totals may mix the legacy and new definitions: use `contextAccounting.repeatCounts` for comparisons under the new methodology.

## CE2: passive volume accounting

`work report --json` exposes `contextEfficiency.contextAccounting`, with coverage, repeat counts, latest fingerprints and aggregate volumes for the current task. The four nonoverlapping character/byte categories are `task`, `knowledge`, `operational`, `retrievalMetadata`. Knowledge is the sum of compact semantic row JSON, and retrieval metadata is the residual (query, paths, scores, reasons, framing, counts and other fields). The sum of those four byte/character categories exactly equals `total` for the canonical body. Estimated tokens are ceiling(codepoints/4); rounding per category means the estimates need not add exactly. This is a rough heuristic, especially for Russian, not a tokenizer. The canonical compact body is not necessarily the actual CLI output.

`cli-overhead.jsonl` continues to capture the existing per-command metrics, adding stdout/stderr character counts, UTF-8 byte counts and a combined approximate output token count. This counts Python text stream writes reaching the outer CLI wrapper. Direct file-descriptor writes, binary writes, inherited subprocess streams, or platform-side truncation are not measured; no claim of actual wire or model token usage is made. `actualModelTokens: null` means unknown. Do not add CLI and projection volumes: the former may include the latter. No extra routine command and no new output in ordinary `context prepare` text.

The additive `context_projection_accounting` table lives in the existing disposable `.agent-work/context-usage.sqlite3`. No new store, external dependency, knowledge migration, selection change, or required workflow step. Legacy rows remain intact and are counted as unmeasured by the new methodology. Status reads do not create or alter the table. The metrics transaction is atomic with existing projection telemetry; failure remains nonblocking for retrieval. Neither telemetry nor masks can certify correctness or invalidate evidence.

## Acceptance and limitations

- Isolated tests cover independent fingerprints, changed content under stable ID, ranking metadata, channel/order, UTF-8 accounting, empty content, read-only legacy database, repeat gap and task separation, corrupted rows and transactional rollback.
- Integration tests exercise actual context preparation, task update, changed knowledge, empty status, CLI stream output. Run full suite and bootstrap qualification on the actual checkout.
- The full repository could not be cloned in the preparation environment (DNS failure). The integration patch is based on exact source hunks from the published commit. Synthetic tests and partial replay are not a full release qualification.
- CE3–CE5 (agent view, explicit baseline IDs/agent delta, author summary) remain separate to preserve the established retrieval and presentation contract during measurement. CE7–CE8 still require real LLM/dogfood measurements.
