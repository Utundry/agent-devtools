# Read-only development tasks
<!-- knowledge: {"id":"D-CHECK-NO-CHANGE","kind":"constraint","subject":"verification.no-change","status":"active","anchors":["agent_devtools/work/state.py","agent_devtools/work/completion.py"]} -->

For consultation or inspection only, add --no-change to work complete with the usual review flags. Development completion still checks alignment, blockers, semantic closeout and knowledge. No suite runs and no test PASS is recorded. Do not use this flag for a requested test, certification, deployment or any task requiring execution evidence.

The task must start and finish at the same clean Git HEAD with no recorded changed files. Nonignored untracked files count. Git-ignored inputs and external systems are outside this comparison. Missing baselines, a failed latest check, unsuccessful current verification or explicit verification options prevent this route. Retry ordinary work complete for verification.

## Cross-task report reuse
<!-- knowledge: {"id":"D-CHECK-CROSS-TASK","kind":"constraint","subject":"verification.cross-task","status":"active","anchors":["agent_devtools/check/config.py","agent_devtools/check/runner.py","agent_devtools/check/freshness.py"]} -->

Default reuseAcrossTasksSeconds is zero. For deterministic local suites with complete input declarations, set cache to false and reuseAcrossTasksSeconds to a positive integer in each applicable check.commands entry. This avoids an independent stage cache hit after expiry. Chunked suites are unsupported. Leave external, stateful and time-sensitive checks disabled for reuse and disable their stage cache.

Ordinary development completion considers only the latest native affected report from the default configuration. Each covered suite must opt in, have a physical PASS with stable nonempty inputs and remain within its own lifetime measured from suite start. Reuse never extends the lifetime. The full report must pass integrity, engine, configuration, coverage, execution environment, declared input and output checks. A clean or unknown change set needs full suite coverage. Failure falls back to the usual check plan. Explicit --no-cache and --resume bypass this shortcut. Existing same-task and stage cache rules remain independent.

Use work report --json to inspect completionVerification. Its action, reason, source and executedSuites distinguish actual suite runs during closeout from a previous report or cache hit.
