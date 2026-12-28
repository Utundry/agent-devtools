# Progressive workflow instructions
<!-- knowledge: {"id":"D-INSTRUCTION-CORE","kind":"decision","subject":"workflow.instructions","status":"active","anchors":["agent_devtools/onboarding.py","agent_devtools/instructions.py"]} -->

The managed AGENTS.md block keeps mandatory gates and a map of conditional rules. Expand the relevant rule before its action even when no cue appeared. Begin selects short cues from alignment, task wording, scope, known changes and profile. It cannot observe every future edit. Project guidance is advisory and cannot disable mandatory or conditional rules. A displayed cue does not prove that the agent read or followed it.

## Reference stability
<!-- knowledge: {"id":"D-INSTRUCTION-EXPAND","kind":"constraint","subject":"workflow.instructions","status":"active","anchors":["agent_devtools/work/context_projection.py","agent_devtools/cli.py"]} -->

Use `workflow show --json` to discover the catalog and `context expand instruction:docs` to read the current built-in documentation rule. The instruction namespace resolves only bundled rules, independently of project configuration. A revisionRef pins the SHA-256 of the statement. A stale digest fails and requires review of the current rule. Historical bodies are not archived.

## Routing and revision feedback
<!-- knowledge: {"id":"D-CUE-ROUTING","kind":"decision","subject":"workflow.instructions.routing","status":"active","anchors":["agent_devtools/instructions.py","agent_devtools/cues.py","agent_devtools/work/knowledge.py"]} -->

Begin, check run and work complete use the task wording, available changed paths and language profile. A matching alias is a routing hint only. Use `cue scan --goal "проверь миграцию" --path db/migrations/next.php` on scope changes. Explicit paths cover planned changes before Git can see them. There is no editor watcher. Built-in triggers include database.schema.change, deployment, release, verification, docs, config and knowledge. Supply a custom event with `cue scan --trigger orders.changed`.

In a registered Markdown source place the cue on an existing active rule. For example

```markdown
## Schema updates
<!-- knowledge: {"id":"D-SQL","kind":"constraint","subject":"database.schema","status":"active","cue":{"when":["database.schema.change"],"level":"conditional"}} -->

Use the native migration runner and verify the journal on the previous schema.
```

Project cues can be conditional or advisory. They never authorize actions or replace built-ins. Expand the knowledge reference before acting. Automatic routing shows up to five project rules per scan, with conditional rules first. Once a revision has been expanded in this task, subsequent scans omit it. Use `cue scan --repeat` to restore context. Run another scan after expanding a batch to see remaining rules.

The local task report separates offered and expanded revisions from agent-reported outcomes. Use `cue feedback instruction:database used`, `irrelevant` or `late`, then `cue report`. Supply the full revision reference when multiple versions exist. A delivery count cannot establish usefulness.

## Consent for improvements
<!-- knowledge: {"id":"D-CUE-CONSENT","kind":"constraint","subject":"projects.opportunities","status":"active","anchors":["agent_devtools/cues.py","agent_devtools/projects.py"]} -->

Inspect declared, uniquely resolved development checkouts on entry. When moving to an unregistered project, run `cue scan --project gipric.v2 ../gipric_v2` with its agreed stable ID and actual local path. No directory search or installation takes place. Production and ambiguous registered links require explicit selection. An unavailable checkout is not evidence of a missing runtime.

Automatic observations are read-only. Suggest items describe improvements. Confirm items require actual user agreement before acting. Manual items require explicit selection. Group independent optional questions, continue unrelated work and never treat silence as consent. For a missing runtime, offer install with setup, install only, defer, decline or suppress. Explain that setup may change project configuration, tests and knowledge sources. After consent expand `instruction:project-initialize` and use the approved installer.

Within a task, cue history remembers displayed suggestions and confirmation requests by project ID, action and reason. A changed version pair or a new task makes the recommendation eligible again. Use `cue scan --repeat` to redisplay eligible recommendations. Explicit decisions still apply. Hidden recommendations leave project observations available in JSON and never imply consent. Manual checkout selection remains visible.

Record the response under the project ID with `cue decide gipric.v2 project.devtools.initialize accepted --choice configure --user-confirmed`. The install-only choice is `install`. Record `applied` after verification. Other decisions include `declined`, `suppressed`, `obsolete` and `deferred --reconsider YYYY-MM-DD` (UTC). A deferral without a date stays quiet until explicitly revised. The private opportunities-v1.json in the registry home follows the ID across local moves. It does not sync across machines. Decision records are attestations only. They neither execute actions nor authorize future changes.

## Architecture hints during routing
<!-- knowledge: {"id":"D-CUE-ARCHITECTURE","kind":"decision","subject":"workflow.instructions.discovery","status":"active","anchors":["agent_devtools/discovery.py","agent_devtools/cues.py","tests/test_efficiency17.py"]} -->

For storage, configuration, migration and release tasks, cue scan routes applicable active rules first. The architectureReview instruction asks the working agent to inspect the implementation and cite actual usage before choosing a mechanism. Each architecture entry includes a focused instruction and up to three leads from semantic mappings and the existing index. References can be stale or irrelevant. The agent checks them against local sources and investigates directly if the index is missing. A directory name cannot establish a migration contract. Routing creates no new index and grants no additional access.
