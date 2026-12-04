# CS9.1 — Longitudinal Context Runtime Qualification

Baseline: 0.16.62, `1339ae619fedb5691456a2170beaef09980c1f15`.
Candidate: 0.16.63. Qualification and one correctness fix, not a new workflow stage.

## Objective and test protocol

The host adapter must preserve a complete independent text transcript while replacing only its local active input with an exact freshly validated layered working set. Tests distinguish mechanical semantic coverage from actual model understanding. The test oracle supplies scope transitions, attestations and fixture completion evidence; there is no LLM inference or provider traffic. No benchmark or new CLI action is mandatory in normal work.

Run from the canonical repository:

```sh
python3 scripts/qualify_context_runtime.py --turns 130 > cs9-1-report.json
python3 scripts/qualify_context_runtime.py --turns 130 --reserve-records 100 > cs9-1-scale-report.json
python3 -m unittest discover -s tests -p test_stage_cs9_1_longitudinal.py -v
```

The script creates disposable research workspaces, uses the installed runtime and simulated stateless transport, leaves the current project and work root untouched, and writes JSON to stdout only. It reports installed version, scenario, counts, timing distributions and byte volumes. No pass threshold depends on machine performance. `--turns` accepts 20..1000; `--reserve-records` adds 0..256 unrelated retained decisions. Message padding is configurable. The normal qualification suite runs 80 turns (return after more than 50) and a 20-turn/64-reserve fixture. The standalone 130-turn run is a longer observation.

### Labeled scenario

| Phase | Expected information |
| --- | --- |
| Release packaging | Global invariant, release rule and its authored exception |
| Typography, with archived release blocker | Archived release obligations and release rule remain protected |
| Delegated release review | Delegation does not discharge obligations |
| Explicit review discharge | Archived obligations no longer resident, exact scoped rule in reserve |
| Typography + authorization | Scope explicitly expanded before execution; auth rule and unpromoted subject-bearing requirement resident |
| Return to packaging | Prior docs/auth obligations survive; release rule and exception restored |
| Edit canonical release rule | Old plan rejected, new rule resident, old exact retained revision recovered as historical |
| Handoff and new adapter session | Current task and logical history equal; three exact unit references survive; foreign plan rejected; transcript retained by caller |

Every successful turn checks instructions, global invariant, latest user message, exact local replacement, simulated request fingerprint/byte count, bounded text suffix and compact L2 receipt. The plan is revalidated by the actual adapter before delivery. No inference is made from the fixture's scripted approvals. Record age, model usage and semantic quality are not inferred from byte savings. Fault tests additionally check corrupted retained data, protected-budget overflow, incompatible histories and filesystem restore conflict. The latter tests do not promise atomic recovery after arbitrary crashes or mid-write failures.

## CS9.1 finding: silent canonical knowledge omission on workspace handoff

The full workspace snapshot intentionally excludes names such as `credentials.json`, `.env`, keys and project `preserve.exclude` matches. In the initial 130-turn run, the synthetic (non-secret) canonical rule `.agent-knowledge/decisions/credentials.json` vanished after successful handoff, even though its retained historical content survived in SQLite. An archived revision is not a substitute for current canonical authority. The initial run stopped at turn 114 with `authorization-rule-restored` failing. Two independent regression tests on the original guard reproduce successful creation despite missing canonical knowledge (default exclusion and explicit configured exclusion).

Correction: when creating a handoff containing `snapshot.json`, `guard_preservation(..., require_knowledge=True)` verifies all JSON paths under the canonical `.agent-knowledge` tree appear as `artifacts/...` members. If not, handoff creation fails with a bounded path diagnostic before publishing/replacing the output. The normal secret filters and explicit preservation exclusions are **not** bypassed. A previous bundle remains untouched. For the harmless fixture, rename the file (stable knowledge ID is unchanged); never rename actual secrets to evade exclusions. Ordinary workspace snapshot behavior and development checkpoint behavior are unchanged. Existing old handoffs cannot retroactively prove completeness; restore cannot recover missing source files from a digest. This guard checks membership, not concurrent filesystem atomicity, arbitrary linked artifacts, or confidentiality of semantic journal content.

## Local results (partial source, not full certification)

The local environment could not clone GitHub (DNS). Source modules for host adapter, task state/history, journal, residency, sanitation, boundary obligations, context units, logical history transfer, handoff and workspace snapshot were obtained from the pinned baseline/previous patch replay; their relevant original Git blobs were checked. Real workspace snapshot, archive manifest validation, SQLite and logical merge were exercised. **Canonical outer retrieval/CheckPolicy and closeout facade, resume briefing and profile/verification/preserve routing were substituted by a deterministic research fixture.** The full repository test runs the real components without these substitutions. No local fixture file is part of this patch.

Both 130-turn local runs passed 1,709 labeled check executions and rejected three stale/foreign plans. This is a count of assertions, not independent test cases. Selected local test suite: 83/83 PASS (8 new, 75 previous). One existing CLI test was excluded because the complete CLI module was unavailable. The two regression tests above failed on the original guard and pass with the correction. Full canonical qualification remains pending release pipeline.

| Local synthetic measurement | 3 retained scoped rules | 103 retained scoped rules |
| --- | ---: | ---: |
| Turns / transcript messages | 130 / 260 | 130 / 260 |
| Full transcript + same working set bytes (sum) | 9,006,988 | 9,007,248 |
| Managed candidate bytes (sum) | 612,335 | 612,595 |
| Final full input bytes | 135,964 | 135,966 |
| Final managed input bytes | 5,760 | 5,762 |
| Prepare median (ms, 133 samples) | 3.205 | 9.670 |
| Replace median (ms, 130 samples) | 3.535 | 9.911 |
| Prepare + replace total (ms) | 907.857 | 2,697.020 |
| Semantic history logical export bytes | 6,342 | 63,440 |

Byte reduction: approximately 93.2% in the fixture. The denominator is **the same layered working set plus full text transcript**, not an actual no-DevTools or provider-cached baseline. Timing measurements are local single-run wall-clock observations; fixture retrieval is simpler than production retrieval, and no model/tool latency is included. Additional reserve records barely change the serialized input but increase local work roughly threefold in this case. This is a useful distinction between context-volume scalability and compute/storage scalability. No token, cost, semantic recall, or speed advantage for actual LLM work is certified.

## Next steps / gaps not treated as passing capability

- CS9.2: observe material intent/scope change before edits or tool execution, and allow revoking erroneous applicability attestations without altering retained revisions. Current explicit `scopeCurrent` is a host attestation, not a semantic classifier. Tests supply correct scope; unknown user intent is not proven safe.
- CS9.3: provider-neutral atomic tool-call/result groups, pending operations and retained tool result references. Reference adapter remains text-only.
- CS9.4: real A/B/C on same model, host and acceptance corpus. A=no DevTools, B=same runtime normal workflow, C=same runtime with managed replacement. All actual input/output/cached tokens, model requests, time, tool and maintenance costs, acceptance failures and recovered constraints should be reported. No provider API run in CS9.1.
- CS9.5: optimize only measured costs; in particular full transcript hashing/serialization at every replacement and repeated corpus scans. Bounded active input alone does not imply bounded computation. Existing limits on logical history transfer and lack of full developer checkpoint end-to-end certification remain.
