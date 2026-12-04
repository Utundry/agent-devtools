# R0 — Unified relevance audit (candidate)

Baseline: `0.16.49`, main `dd7ce52189af61d4d8f81e818a1b2bf5f89f7e73` (2026-10-19). Audit of selected files retrieved at this exact commit. No runtime release, no full repository checkout, no full suite execution.

## Findings

- `agent_devtools/check/policy.py:110–198`: `CheckPolicy` already compiles feature names to Python integer masks, classifies paths, propagates directed impact to a fixed point, and expands GLOBAL/UNKNOWN conservatively. Do not duplicate this registry or change test-selection semantics merely to optimize knowledge retrieval.
- `agent-check.policy.json`: six non-reserved features (core, check, release, context, docs, tests). Existing source rules do not explicitly cover `agent_devtools/work/**`; verify actual coverage in a checkout before relying on classification. Broad impact areas are not necessarily semantic component boundaries.
- `agent_devtools/context/affected.py:73–101`: C3 already uses check policy for source-file exclusion, using sets of feature names, preserving changed and dependency-related paths, and excluding no files on fallback_full. Documentation remains eligible. Review mixed reserved/ordinary classifications before modifying this path.
- `agent_devtools/work/context_projection.py:245–370,726–865`: knowledge projection is a different pipeline: hierarchical subject/scope, lexical overlap and source-task checks, anchors/paths, same-task matching, stage weights, deduplication and budget. It scans eligible records and scores them individually. `possiblyRelated` is bounded separately (3 cues, 240 estimated tokens). Do not remove these fallback signals with a mask-only gate.
- `agent_devtools/work/knowledge.py:269`: durable promotion already inherits task scope if no explicit scope is provided. Do not add a competing mandatory classification operation. Inheritance does not prove a record's complete applicability.
- `tests/test_stage_r9_1_context_efficiency.py` and `work/context_projection.py`: passive repeat-projection detection, estimated token counts and a conservative later subject-bearing cognition reference signal already exist. Reuse this telemetry; the signal is not proof of actual model use.
- `docs/STAGE-C3-CONTEXT-RELEVANCE.md`: C3 already provides stable semantic identities, structural selectors, bounded dependency preference, hard approximate budgets and explainable selection. No new graph DB or embedding infrastructure.

## Real knowledge compatibility probe

Recursive tree contains 60 JSON files in `.agent-knowledge/`. Systematic sample: every fifth file in returned tree order, 12 records; 6 empty scope arrays, 6 nonempty, 2 with nonempty anchors. None of the sampled scope strings is an exact match to the six feature IDs. Examples include `release-tooling/declarative-update-executor` (subject with empty scope), `agent-devtools/release-tooling`, `context-lifecycle`, and a free-form comma-separated scope. This is a sample, not a population-wide coverage measurement. Existing subject/scope must remain canonical and searchable. Do not silently cast unrecognized scope to NONE or GLOBAL.

## Design decision for R1 (candidate, not implemented)

1. Reuse the existing feature-mask representation and path classification. Keep human-readable semantic IDs authoritative. Never persist bare numeric masks across registry changes; bind derived indexes to registry fingerprint.
2. Add optional explicit mapping from semantic scope prefixes to existing feature IDs only where justified. Unmapped, missing, ambiguous or incompletely classified records remain UNKNOWN for hard exclusion; explicit GLOBAL is distinct. Inherited scope and path anchors are hints, not proof of exhaustive applicability. Do not automatically create a registry entry per subject or use fuzzy substring mapping as a hard gate.
3. Start in shadow mode: retain current projection exactly, compute classification and hypothetical mask outcomes, report coverage, disjoint candidates and would-drop IDs. No additional routine CLI step. Compare both selections against labeled tasks, required invariants and explicit cross-domain cases. The legacy projection is a useful parity baseline, not a ground-truth relevance oracle.
4. Keep distinct policy semantics: full transitive `affects` for mandatory checks; direct/limited, direction-aware preferences for knowledge; no skipping evidence validation or open obligations because masks do not intersect.
5. After evidence of value, enable soft ranking or safe prefiltering of explicitly and exhaustively scoped records only. Preserve same-task, explicit IDs, global invariants, anchors, unclassified knowledge and on-demand full search. Prefer no hard filter if false negatives cannot be controlled.

## Measurement and acceptance

Run `python scripts/benchmark_relevance.py` for an isolated set/mask intersection microbenchmark. It uses standard library only, seeded synthetic records, two features per record, three per query, and asserts parity. Measures precomputed intersections, not index construction, I/O, classification, complete retrieval or LLM tokens.

R1 acceptance: baseline and shadow projection identities/order/budget unchanged; unknown/mixed/global handling explicit; no false-negative required knowledge in labeled fixtures; no changes to check-selection outputs; >64-bit parity; missing policy safe fallback; mapping version/cache invalidation; self-host classification coverage. Measure actual end-to-end projection duration, candidate/selected counts, estimated output, recall, and classification overhead; don't infer token savings from a microbenchmark.

No production logic has changed in R0. Next stage requires a full checkout and baseline test run. This patch is a documentation/benchmark candidate, not a certified release.
