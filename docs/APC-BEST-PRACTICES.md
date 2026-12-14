# Adaptive Project Configuration (APC), 0.17.9

The local catalogue in `agent_devtools/core/best_practices.py` describes
recommended ways of using the current runtime. It is not a second source of
effective settings, an optimizer, or a verification gate. Catalogue revision and
each stable BP ID's revision are independent of the runtime version. A materially
changed recommendation/applicability/validation contract increments its revision.
No network, external dependency, or additional database is required.

## Normal work

`begin` -> native work -> `work complete` remains sufficient. Relevant observed
opportunities appear through existing Guidance; structured begin/complete output
includes `configurationReview`. Unknown means insufficient observations, not a
failed practice. Configured means observed configuration, not semantic optimality.

Agents may make small, reversible project-owned configuration changes during
ordinary work without seeking permission for every setting. Do not alter unrelated
settings, guess user preferences from the OS, bypass authorization or weaken checks.
Read the actual canonical knowledge before relying on a truncated cue. Avoid
repository-wide classification just to silence advice.

Optional `agent config review --json` exposes all ten catalogue entries, observed
status, concrete config path, action, verification recipe, and lock status. It
uses current configuration plus the last available local diagnostics; it is not a
fresh semantic audit of all files. Some practices are procedural and remain
`unknown` until the agent evaluates the actual work. The catalogue is advisory.

## Compare a language profile without adopting it

Create a small candidate file, containing the languageProfile object itself:

```json
{"primary":"ru","languages":["ru","en"]}
```

```sh
python devtools/agent/agent.py config compare --language-profile PROFILE.json --query 'same task goal' --json
python devtools/agent/agent.py config compare --legacy --query 'same task goal' --json
```

Use the same stage, scope, paths and budget for both variants (optional `--stage`,
`--scope`, `--path`, `--budget`). The current task goal is the default query.
Comparison is a read-only projection of the same observed canonical corpus,
lifecycle, task and policy. It rejects detected input changes during comparison,
reports added/removed IDs, actual delivered contents and candidate lock conflicts.
It does not publish or replace the active projection, allocate short references,
checkpoint the journal, or edit project configuration. Normal CLI telemetry may
still record the invocation. An invalid existing language profile is reported
with its actual legacy fallback; a malformed candidate is rejected.

Inspect important **textual constraints**, not just selected IDs or token counts.
Check a different representative query if tuning terminology. If the candidate
is useful and respects locks, merge only the intended change into `agent-tools.json`
using native editing tools. No automatic application. See `MALA-LANGUAGE-PROFILE.md`
for the exact optional profile fields. For impact/reuse changes use existing check
plans and actual verification coverage; compare is not a general policy optimizer.

## Reviewed practice decisions

Optional durable project attestation for a reviewed recommendation:

```sh
python devtools/agent/agent.py config review --json
python devtools/agent/agent.py config decide BP-LANGUAGE-001 --revision 1 \
  --observation CURRENT_OBSERVATION_FINGERPRINT --disposition exception \
  --reason 'Comparison showed no benefit on representative queries'
```

The `practiceDecisions` map in `agent-tools.json` holds one current disposition
per practice: `adopted`, `exception` or `deferred`. A stale observation/revision is
rejected when recording it. A matching attested exception or defer suppresses the
corresponding advice, not a verification gate. Changes to relevant configuration,
observed conditions or the practice revision can reopen review. This is a decision
attestation, not evidence that the project is optimal. A rejected candidate can
simply be left unadopted; no obligation to record a disposition for every practice.

## Explicit locks

```sh
python devtools/agent/agent.py config lock /languageProfile/primary --reason 'Established project language'
python devtools/agent/agent.py config lock /languageProfile --reason 'Keep legacy until qualification'
```

A lock pins the current value **or its absence**, not a recommendation. `null`
and absence differ. Use non-root JSON pointers to object keys (`~0` and `~1`
escapes); pin arrays as a whole, not their indices. The optional `--file` accepts
the configured project-relative check-policy filename. A lock on a parent covers
its descendants; a child lock leaves siblings editable. Locks carry a value
fingerprint, authority and reason in `configurationLocks` in project config.
Avoid locking secret values or including secrets in reasons. A user lock requires
explicit user approval and `--authority user --user-approved` (an attestation,
not an authentication system). The tool cannot decide user approval itself.

A conflicting lock is reported and prevents use of the conflicting settings by
managed workflows. Restore the pinned value, or deliberately review/remove a
project lock with documented engineering reasons; user locks require user approval
before removal. Repinning does not silently replace an existing lock. `config review`
remains accessible to diagnose conflicts. Ordinary runtime refresh retains project
metadata; forced presets/specialization preserve decisions and language profile
and reject replacements conflicting with existing locks. Practice revision changes
never automatically unpin a value. Direct edits of both values and lock metadata
can bypass this cooperative integrity contract; it is **not** an OS permission
boundary, tamper-proof storage or a way of enforcing user identity.

## Constraint-aware retrieval

A complete technical identifier is a lexical priority, not an inferred scope or
an override of lifecycle and declared applicability. Finite budgets still apply.
Use `compactKnowledge` on the existing canonical record or marked Markdown section:
`summary`, `constraints`, `exceptions`, `statementSha256` (SHA-256 of exact UTF-8
statement). Author meaningful conditions; do not generate legal/semantic rules
from token matches. Declared qualifiers are protected in selection/disclosure and
reported when stale or not delivered. Unreviewed mechanical cues are explicitly
not assertions of completeness. Read the canonical record when required. An ID
being present in a projection is not proof its conditions were read or followed.

The latest projection's bounded `retrievalDiagnostics.candidateOutcomes` and
`context why` distinguish admission, deduplication, budget and related-selection
outcomes. These are diagnostic facts, not relevance judgements. Older retained
projection snapshots are bounded and are not a historical content archive.
