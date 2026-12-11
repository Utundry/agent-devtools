# UPK-5/6: portable knowledge and initial contextual guidance

This increment extends the existing work lifecycle. No new required command,
service, network access, Git requirement, or knowledge store is introduced.

## Portable knowledge and verification

A project with `knowledgeSources.markdown` enabled produces a v2 release
knowledge snapshot. It contains normalized historical records and source
locators; its semantic fingerprint is separate from the source-inventory
fingerprint. The snapshot is documentary evidence of normalized content, not a
new canonical source or proof that a physical source is still available.
JSON-only projects retain v1 snapshots and their original fingerprints.

Hybrid handoff closes over the policy file, marked Markdown/JSON sources and
literal declared Markdown sources even when unmarked. Development checkpoints
include those files even when unchanged in Git. Capture and inspection verify
source bytes and the restore metadata; missing, excluded or changed sources
are errors. Existing preservation limits and conflict checks still apply.
Development checkpoints containing a verification log use format v2; readers
support old v1 checkpoints, while old runtimes reject v2 rather than silently
losing the log. Verification state is preflighted for conflicts. The journal
and its explicitly retained exact revisions use the existing logical history
transfer. Retained historical content remains recoverable even when the current
inventory is invalid; the current-source diagnostic remains visible. An
unretained past revision is unavailable, not substituted with current content.

An optional `--criterion knowledge:<id>@<digest>` (repeatable) on `verify record`
and `verify run` explicitly associates evidence with current requirement
revisions. For example:

```sh
python devtools/agent/agent.py verify record --label 'Browser acceptance' \
  --status pass --criterion 'knowledge:R-1@<actual digest>' \
  --summary 'Observed the stated scenario in the browser'
```

This is an attestation; a `verify run` command is executed evidence, but its
mapping to a requirement is still explicitly supplied by the agent. The
verification status/history report `criterionFreshness` separately from
`sourceFreshness`, including changes observed between the start and end of an
executed command. Neither status infers semantic sufficiency. Existing
technical gates and configured suite input freshness are unchanged. No general
external-report importer is added in this increment.

## Contextual guidance and local tuning

The bundled Python catalog is available on installation and runtime refresh.
The initial catalog includes entry-time existing Git changes, observed branch
changes, and an `updated` knowledge-review declaration without an observed
change in normalized hybrid knowledge revisions. Git is optional; no Git
mutation is performed. A missing baseline (legacy entry, no-context, recovery)
is `not-observed`, never a negative judgment. A revision difference is not
proof of complete or correct document coverage.

Default rules are soft, bounded hints. A project may directly edit the
project-owned `agent-tools.json` to tune them, for example:

```json
{
  "guidance": {
    "overrides": {
      "git.existing-changes": {"minChangedFiles": 3, "repeat": "once-per-task"}
    },
    "rules": {
      "project.geometry-units": {
        "stage": "begin",
        "scopeAny": ["geometry"],
        "knowledgeId": "R-1",
        "priority": 60,
        "repeat": "on-change"
      }
    }
  }
}
```

The supported built-in override fields are `enabled`, `priority` (0..100),
`repeat` (`once-per-task` or `on-change`), and `minChangedFiles` for the
existing-changes rule. Project rules use a `project.` ID, a supported stage
(`begin` or `complete`), an explicit matching scope set, and a canonical
knowledge ID. A retired rule is followed only through an explicit supersession
chain to a unique active successor; missing or ambiguous sources produce a
diagnostic. A cue is a navigation aid, not a protected requirement or gate.
No code or commands are evaluated from the configuration. Unrecognized or
invalid overrides are diagnosed; they cannot disable verification, safety,
alignment, release or other authoritative gates. Critical obligations remain
in the managed instruction and canonical contracts.

The runtime stores bounded deduplication state and emitted-hint counts under
`.agent-work/guidance-v1.json`; this is disposable and is not a second source of
knowledge or an assessment of an agent. `work report --json` exposes counts and
the last observed review comparison. No evaluation of each hint is required.
Optional qualitative feedback can be captured with existing cognition when
meaningful; no structured feedback registry or automatic tuning is introduced.
Runtime upgrades preserve the project configuration rather than copying the
catalog into each workspace.

This is the first limited catalog and stage surface, not the complete Guidance
roadmap. Profile-specific overlays, task-local tuning, additional check/release
boundary rules, structured optional usefulness feedback, and practical
longitudinal qualification remain future work. KQF diagnostics distinguish
known capture gaps, budget limits, unavailable applicability configuration and
unknown classification. They do not assign blame or prove absence of all
undocumented knowledge.
