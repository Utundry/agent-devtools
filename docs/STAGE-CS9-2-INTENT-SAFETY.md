# CS9.2 — Observed intent transitions and applicability revocation

Candidate: `0.16.64`. Base: published `0.16.63`, commit `f2fd7e314c0641df62d36bc31f889158930ed001`.

## Contract and non-goals

An LLM interprets the user's intent. DevTools never claims to understand a change of topic or enforce arbitrary tool calls. The existing task lifecycle (`begin`, explicit replacement, scope expansion, and completion) remains authoritative. CS9.2 adds prospective scope/path input to the already-existing retrieval and residency calculation, without marking a file changed or silently replacing the task. This is a read-only projection of an intended activity, not a second task state or an authorization to act. Register durable changes of objective/scope through the existing work commands.

No new runtime module, service, database, external dependency, mandatory routine command or completion gate is introduced. Existing `prepare`, `sanitize`, `retain`, and host calls without the new options preserve their conservative behavior (layered manifest hints are more complete, and revoked attestations are honored). The default browser-chat workflow cannot physically replace model context. Do not equate projection preparation with delivery.

## 1. Prospective scope/path input

Before touching a new component, an agent can explicitly ask for its applicable protected knowledge:

```sh
agent context sanitize --layered --scope release --path release/pack.py
```

Both flags are repeatable. They use the existing `prepare_context(scope=..., paths=...)` union with the actual current task scope/changed files. The target need not exist yet. They do not update task.json, write a target file, or assert that it was changed. Unknown classifications and paths restore conservatively rather than granting deferral. All existing pre-budget matches, transitive dependency checks, pending boundaries and exact-retention constraints remain in force. For a full change of task, use the normal task lifecycle before preparing the next projection.

The shared target validator accepts up to 64 strings per kind, each at most 512 characters; path targets are project-relative, not globs, absolute paths or traversals. Targets are deduplicated and sorted. This validation is a projection-input contract, NOT a filesystem security/sandbox policy. The generated `reserveSummary.manifestCommand` includes additional query scopes/paths and non-default budgets (shell-quoted); a changed manifest still fails exact fingerprint validation. A custom programmatic retrieval query/stage must also be reproduced by that caller.

## 2. Applicability revocation

```sh
agent context revoke-applicability 'knowledge:ID@SHA256' \
  --reason 'This decision also constrains another subsystem.'
```

The operation requires an existing exact retained decision/requirement revision and a valid current task for event provenance. It appends `applicability-revocation` to the canonical semantic journal, in a write transaction. Metadata includes format/version, exact reference, reason and explicit-agent provenance. An identical retry is a no-op; a different reason cannot rewrite the original withdrawal. The generic cognition/journal append operation cannot mint this event. The retained body and the current knowledge record are not rewritten. Revocation is sticky for this exact digest: `retain` rejects a silent reattestation, including in a batch. To establish a corrected scope attestation, author a corrected knowledge revision, then retain it explicitly. There is intentionally no same-digest reattestation operation in this slice.

The next layered projection restores the revoked *current* revision to pinned L0, labels the attestation revoked and exposes the reason and event reference. The old declared scope is not silently treated as authoritative. A historical retained revision remains historical; revocation does not resurrect superseded/deleted knowledge. Exact unit resolution/rehydration still retrieves its original content and now reports revocation metadata. Bare identity resolution still describes current authority, not exact retention.

Revocations use the same SQLite database and ordinary event transfer. Handoff validation rejects malformed metadata, duplicate withdrawals or missing retained anchors, including when the transfer manifest itself is otherwise valid. Existing history v1/v2 archives remain readable; a previous runtime which does not recognize this new event kind must reject an archive containing it. Revocation does not delete or prune history. Corruption blocks the opt-in projection rather than permitting an unsafe deferral.

## 3. Managed host pre-action boundary

```python
plan = host.prepare(keep_from=20,
                    action_scopes=["release"],
                    action_paths=["release/pack.py"])
receipt = host.replace(plan, approval={
    "planFingerprint": plan["planFingerprint"],
    "scopeCurrent": True,
    "historyRetained": True,
    "reason": "Reviewed the new target and omitted dialogue",
}, transport=model_transport)
check = host.assert_action_context(action_scopes=["release"],
                                   action_paths=["release/pack.py"])
# The integrating host can dispatch the intended action after this check.
```

The explicit prospective targets are included in the hash-bound plan and in `contextData.actionIntent`, labelled as intended, not completed, changes. Replacement re-evaluates the same prospective scope and paths. The optional pre-dispatch check requires the exact same normalized target set, current session generation, active request fingerprint, task digest, working-set digest and an acknowledged delivery (`simulated` or `host-attested`). A local-only replacement or uncertain delivery cannot pass. It rebuilds the projection at this explicit boundary, rejects a stale binding, and reports `fresh-local-input`, not action permission or provider-context verification. The host must handle `simulated` as test-only and must serialize mutations and dispatch; this is neither a filesystem lock nor a defense against concurrent out-of-band writes. New dialogue events invalidate the binding. Unchanged ordinary tasks do not call this API automatically. As in 0.16.62, the reference host accepts alternating text only and prepares a pending user turn; typed tool-call/result groups and mid-tool-session handling remain CS9.3.

## Qualification

Eight new tests exercise prospective paths before any file edit, scope/unknown target conservatism, task and transcript freshness, invalid targets, unacknowledged delivery, sticky revocation, exact historical recovery, changed plans, real workspace snapshot Handoff and malformed history. The tests use the published CS9.1 fixture workspace helper. A separate full-runtime CLI integration test exercises the real parser, prospective manifest request and revocation. No new self-host source classification is required because all changed production modules are existing classified paths.

Local run on a reconstructed partial source checkout: 8/8 new and 83/83 prior CS tests passed (91/91 selected). Existing CS9.1 130-turn regression passed 1,709 checks. Actual SQLite, retention, sanitation, host, Handoff and Workspace Snapshot modules were used; the outer retrieval/policy and some helper modules are local fixtures. Six modified work module preimages match published Git blobs, and three CLI hunk preimages match the pinned published source. The additional full-runtime CLI test and one prior unavailable CLI test were not run locally; full canonical release checks remain required. No actual model calls, token savings, or semantic quality measurements are claimed. No remote writes were made.

## Remaining work

CS9.3: minimal typed tool-call/result groups and in-flight operation protection. CS9.4: real matched A/B/C evaluation with independent quality checks, usage and operational cost. CS9.5: optimize only measured costs; revocation projection currently scans relevant event rows and exact retained anchors, and optional freshness checks perform a fresh projection. This is not a claim of constant-time context management.
