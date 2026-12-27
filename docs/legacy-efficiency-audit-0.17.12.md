# Agent efficiency review against 0.17.12

This review covers entry, projection, instruction delivery and selected compatibility paths. It is not a repository-wide dead code proof.

| Class | Path or behavior | Disposition |
| --- | --- | --- |
| Core | work/cli.py, work/knowledge_inventory.py | Share one read-only inventory per begin. Retain independent validation and command boundaries. |
| Core | work/context_projection.py | Keep the baseline for preference fallback and diagnostics. Reuse related cues only for the identical candidate list. |
| Advanced | work enter, work finish, cognition checkpoint | Keep integration, no-execution and intermediate review paths. Correct finish help. |
| Compatibility | work/state.py, work/context_accounting.py, handoff_cli.py, context/cli.py --max-chars | Preserve older task, telemetry, handoff and CLI inputs. No evidence that removing readers benefits routine work. |
| Obsolete | Repeated inventory builds, identical related selection, duplicate onboarding guidance | Removed redundant work. No commands retired. |

## Local experiment

Use a fresh clone of da09df6 as working directory for each run. Invoke the baseline and candidate agent.py with begin --goal "Legacy and Agent Efficiency audit context projection" --json. Compare ordered expandRef values recursively. Alternate launch order over seven pairs, disable bytecode writes and use an empty Python pycache prefix for both. Exclude cloning. Measurements preceded the documentation update.

All seven references matched in each pair. Median whole-process time was 905 ms baseline and 744 ms candidate, ranges 701–1167 and 668–1011 ms. Two pairs were slower. This noisy single-machine sample is not a general speed guarantee.

Separate Python profiling and open-event sampling showed four read_inventory calls becoming one, four reads per knowledge JSON becoming one, and two related selections becoming one. The baseline related selections together cost about 0.3 ms. The generated managed block shrank from 15,020 to 12,721 characters excluding its trailing newline. Character counts do not measure model token consumption.

Future investigation should trace repeated agent-tools.json opens across independent consumers (22 baseline opens in one profiled invocation) before introducing any configuration cache. Check for writes and recovery boundaries first.
