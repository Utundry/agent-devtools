# Progressive workflow instructions
<!-- knowledge: {"id":"D-INSTRUCTION-CORE","kind":"decision","subject":"workflow.instructions","status":"active","anchors":["agent_devtools/onboarding.py","agent_devtools/instructions.py"]} -->

The managed AGENTS.md block keeps mandatory gates and a map of conditional rules. Expand the relevant rule before its action even when no cue appeared. Begin selects short cues from alignment, task wording, scope, known changes and profile. It cannot observe every future edit. Project guidance is advisory and cannot disable mandatory or conditional rules. A displayed cue does not prove that the agent read or followed it.

## Reference stability
<!-- knowledge: {"id":"D-INSTRUCTION-EXPAND","kind":"constraint","subject":"workflow.instructions","status":"active","anchors":["agent_devtools/work/context_projection.py","agent_devtools/cli.py"]} -->

Use `workflow show --json` to discover the catalog and `context expand instruction:docs` to read the current built-in documentation rule. The instruction namespace resolves only bundled rules, independently of project configuration. A revisionRef pins the SHA-256 of the statement. A stale digest fails and requires review of the current rule. Historical bodies are not archived.
