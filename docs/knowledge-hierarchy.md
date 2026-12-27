# Markdown knowledge hierarchy
<!-- knowledge: {"id":"D-UPK-HIERARCHY","kind":"decision","subject":"knowledge.markdown","status":"active","anchors":["agent_devtools/work/knowledge_markdown.py"]} -->

Place a knowledge marker immediately below a heading. Each marked heading needs its own statement. The nearest marked ancestor is its parent, even across unmarked headings. Source locators expose ancestorIds from the root to the parent. Use the displayed knowledge references to expand ancestors separately. Scope and status are explicit for each record.

## Statement boundaries
<!-- knowledge: {"id":"D-UPK-BOUNDARY","kind":"constraint","subject":"knowledge.markdown.boundaries","status":"active","anchors":["agent_devtools/work/knowledge_inventory.py"]} -->

A statement includes ordinary subsections and skips marked child subtrees. Editing child text preserves the parent revision. Physical line ranges and the source file digest still describe the document.

## Standalone constraints
<!-- knowledge: {"id":"D-UPK-CONSTRAINT","kind":"decision","subject":"knowledge.constraint","status":"active","anchors":["agent_devtools/work/knowledge.py","agent_devtools/work/semantic_closeout.py"]} -->

Use kind constraint for a limit that must be respected independently. Supported statuses are active and superseded. A subject-bearing cognition constraint requires durable representation at closeout. Use compactKnowledge.constraints for qualifications attached to another statement.

## Knowledge visibility during begin
<!-- knowledge: {"id":"D-UPK-BEGIN-VIEW","kind":"constraint","subject":"knowledge.inventory","status":"active","anchors":["agent_devtools/work/knowledge_inventory.py","agent_devtools/work/cli.py"]} -->

For configured Markdown projects, consumers within one begin call share the first read-only JSON and Markdown inventory for each resolved project root. Registration audits always read fresh sources. The view expires on return or exception. A subsequent command reads changes made during the previous call. Never reuse this view across commands or for writes.
