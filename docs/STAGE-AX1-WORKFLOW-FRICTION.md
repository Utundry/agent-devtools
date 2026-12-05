# AX1 — Agent Experience audit and workflow friction reduction

Candidate: 0.16.66. Baseline: published 0.16.65, commit
`2ae5431fe6c5975ecb0400b6992e53e6ab20d1b6`.

## Evidence and limits

Two agent dogfood reports (GPT-6.1 and Nemotron 3.5 120B) describe useful
lifecycle orientation, semantic capture and completion gates, alongside
extra commands, CLI discovery and apparent repeated verification. These
are qualitative observations, not matched A/B/C runs. In the Gipric case,
the existing application tests discovered the missing cURL dependency;
DevTools organized execution and retained its evidence. No command trace,
verification report or environment fingerprint for the reported duplicate
run was supplied. No claim is made about actual LLM token/time savings.

## Audit findings

1. `work/completion.py::complete_work` already uses
   `check/freshness.py::validated_check_report` before starting a normal
   development check. Explicit `--no-cache`/`--resume` can request execution.
   Reuse requires a successful report, exact report SHA-256, current task,
   engine/config binding, required suite/group coverage, input/execution
   fingerprints and required/captured outputs. An unverified or stale
   baseline still requires checks. A missing Git baseline forces full
   selection, but does not itself invalidate a correctly bound full PASS.
   Existing `test_routine_completion.py` contains a no-Git repeat-completion
   regression test. AX1 adds a separate native `check run` -> completion
   scenario with physical subprocess counters, plus source-change control.
2. A raw project test or `verify run` record is not a native check report.
   The current explicit adaptive `work complete --verify` path has a separate
   executed-command relevance mechanism; AX1 does not broaden its reuse or
   change its behavior. Importing arbitrary exit codes as complete coverage
   would be unsafe. Possible causes of the reported repeat include running
   raw tests first, task/config/input/environment drift, or requested
   execution; the specific cause remains unverified. No freshness/coverage
   rule is weakened and no second check cache is introduced.
3. The managed workflow previously said both "checkpoint when needed" and
   "after verification run checkpoint then complete". The latter creates an
   unnecessary invocation after semantic requirements are already covered.
   Completion itself still enforces semantic closeout. The CLI already
   supported positional typed text and explicit completion-review options;
   the issue is discoverability, not absence of those capabilities.
4. Capture and required promotion were separate invocations even after the
   agent had reviewed all required candidates. The new optional flag combines
   them, using the existing canonical promotion operation.

## Changes

- `cognition batch --stdin --promote-required` (or `--from-file`) captures
  the same typed JSON array and then runs the existing required-candidate
  checkpoint/remember operation. Example array:

  ```json
  [{"kind":"decision","subject":"geometry/identity","text":"Keep stable IDs"},
   {"kind":"finding","text":"An existing test exposes the boundary case"}]
  ```

  The flag is an explicit attestation that **all required candidates of the
  current task**, including earlier unrepresented events, have been reviewed.
  It is not a blanket authorization to resolve contradictions or promote
  advisory/session-only events. Default batch behavior is unchanged.
- Both checkpoint promotion and combined batch share one helper. A zero-
  required checkpoint no longer scans the same journal/knowledge again.
- Capture and promotion are not a cross-store transaction. After successful
  batch capture, the optional promotion response carries `captureCommitted`
  and `promotion.status` (`ok`, `pending`, `blocked`), acknowledged promoted
  record IDs, and a recovery command for a nonzero outcome. A promotion
  failure may leave some records promoted. Inspect `cognition checkpoint`
  before retrying promotion; **do not replay a committed batch**. This receipt
  does not imply atomicity or idempotency of the original capture stage if
  capture itself failed, nor crash recovery for a response lost in transit.
  Existing single-writer project workflow remains the concurrency assumption.
- Invalid cognition syntax gets a typed example, with no silent classification
  of untyped prose. Review-required diagnostics list only missing fields;
  previous explicit choices and other options should be retained, and review
  flags must precede any `--` command argv separator. No tests are launched
  merely because review options are missing. Review states remain explicit
  attestations, never inferred PASS values.
- Managed AGENTS guidance and capability contracts describe the preferred
  native check path, optional checkpoint and combined operation. CLI/workflow
  contract versions become 43/25. No new runtime module, service, dependency,
  persistence store, mandatory stage or LLM call.

## Expected friction reduction (mechanical, not measured LLM performance)

If all required candidates are already reviewed, capture plus explicit
promotion needs one CLI invocation instead of `batch` followed by
`checkpoint --promote-required` (or three calls when a separate read-only
review was previously performed). A read-only review remains available when
needed; the flag does not do the intellectual review for the agent.

For configured development suites use `agent check run --profile affected`
when interim verification is needed, or let `work complete` verify. Do not
run identical raw tests just to repeat them in native checks. A valid bound
check is reused by normal completion; stale coverage still requires work.
The candidate does not change the existing reuse algorithm.

## Qualification

- Baseline file excerpts obtained through GitHub connector. All 13 original
  modified-hunk regions independently matched their published FNV-1a 64-bit
  checksums; this checks transcription, not whole-repository identity.
- Local isolated modified-branch checks: 6/6 PASS. The local harness compiled
  the real patched parser and promotion functions, and the changed batch and
  missing-review branches, with external dependencies mocked. This is not a
  full import of the CLI or runtime. Five integration tests are included for
  execution on the canonical complete checkout: actual durable promotion,
  partial promotion and recovery, native no-Git subprocess counting and
  stale-source control, root parser hint, managed contract/capability checks.
- Full checkout could not be downloaded in this environment (Git DNS/archive
  access unavailable). Do not treat these local checks as full-suite PASS.
  Run the ordinary release validation, including:

  ```sh
  python3 -m unittest discover -s tests -p test_stage_ax1_friction.py -v
  ```

## Next: longitudinal dogfood / CS9.4C-D

Use existing passive CLI overhead telemetry and check reports. For subsequent
real tasks record the command sequence, failed invocations and help requests,
verification action/reason, actual suite execution/cache status, source/task
binding, and whether the same knowledge was reread/researched after recovery.
Distinguish source/config/declared-environment change from needless rerun.
Redact secrets, tool output and unrelated user data before sharing a trace.
Compare matched runs with the same task/model/host/acceptance criteria;
retain actual provider usage separately from estimated tokens and JSON bytes.
Quality and preservation of requirements are mandatory before evaluating
savings. Do not add a mandatory telemetry or AX reporting command.
