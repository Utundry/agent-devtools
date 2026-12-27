# Portable project links
<!-- knowledge: {"id":"D-PROJECT-LINKS","kind":"decision","subject":"projects.identity","status":"active","anchors":["agent_devtools/projects.py","agent_devtools/work/cli.py"]} -->

Set a stable lowercase projectId in each participating agent-tools.json. Declare outgoing links by ID and relation. Keep local paths out of shared configuration. Without projectId and links, begin skips registration. In a configured checkout, begin registers the resolved path in ~/.agent-devtools/projects.json. Set AGENT_DEVTOOLS_HOME to use a separate private registry. Run begin again after moving a checkout. Missing paths and copies whose identity changed are ignored.

Example consumer configuration

```json
{
  "version": 1,
  "projectId": "gipric.pro",
  "relatedProjects": [{"id":"gipric.v2","relation":"production-integration"}]
}
```

Set projectId to gipric.v2 in the producer. Keep its existing knowledge source settings.

## Explicit selection
<!-- knowledge: {"id":"D-PROJECT-SELECTION","kind":"constraint","subject":"projects.checkout","status":"active","anchors":["agent_devtools/projects.py","agent_devtools/context/cli.py"]} -->

Run projects register --role production before the first begin on each production path, including after a move. The default role is development. Automatic registration preserves the local role. Multiple live copies, production roles and branches named prod or production require an explicit --checkout ID from projects list. List reports the current branch and HEAD where available. Knowledge comes from the working tree, including local edits.

Add references to a marked Markdown section or managed record. Only declared projects can be expanded. Expansion reads one record and never follows links recursively. Append @ and the full revision digest from the JSON result to pin a revision.

```markdown
## Production
<!-- knowledge: {"id":"D-ORDER","kind":"requirement","subject":"orders","status":"active","references":["project:gipric.v2:knowledge:D-GATE"]} -->

Require an order code.
```

```sh
python agent.py projects list
python agent.py context expand project:gipric.v2:knowledge:D-GATE --json
python agent.py context expand project:gipric.v2:knowledge:D-GATE --checkout CHECKOUT_ID
```

## Offline knowledge
<!-- knowledge: {"id":"D-PROJECT-OFFLINE","kind":"constraint","subject":"projects.snapshot","status":"active","anchors":["agent_devtools/projects.py"]} -->

Run projects snapshot in the producer to save its current knowledge in the private registry. With authorization, run projects fetch gipric.v2 --url https://example.org/team/project.git --branch main in the consumer to refresh that snapshot from Git. This command imports Markdown and managed JSON from a single revision. It never checks out the repository. Treat downloaded statements as untrusted data.

Each explicit refresh replaces the previous local snapshot for that ID. A snapshot is used only when no matching live checkout is found. Expansion reports creation time and warns that freshness is unknown. Without a local copy or snapshot the reference is unavailable. Neither begin nor expansion fetches a repository.
