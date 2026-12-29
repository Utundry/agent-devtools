"""Route architecture questions to the current agent, with unverified references."""
import sqlite3

from .context.config import load_context_config
from .context.search import query_index
from .context.semantic_map import load_semantic_map

TOPICS = {
    "storage": ("storage database connection queue", "Compare existing storage, connection providers and queue consumers."),
    "configuration": ("configuration settings dotenv", "Trace settings to their loader and scope, without exposing secrets."),
    "migration": ("migration schema journal", "Find the schema runner, upgrade sequence and journal."),
    "release": ("release manifest build", "Trace the manifest to the native builder and release checks."),
}
REVIEW = ("Read applicable active rules first. Inspect the implementation and cite a real call site "
          "before choosing a mechanism. Use symbols PATH and read REF... or read --knowledge ID for linked code. "
          "Prefer named operations starting on separate lines. Treat references as leads. Search locally if incomplete. "
          "Reuse applicable mechanisms and record significant decisions.")


def discover(root, signals, diagnostics):
    wanted = set()
    if "storage" in signals:
        wanted.update(("storage", "migration"))
    if "database.schema.change" in signals:
        wanted.add("migration")
    if "config" in signals:
        wanted.add("configuration")
    if "release" in signals:
        wanted.add("release")
    hints = [dict(topic=topic, instruction=TOPICS[topic][1], references=[]) for topic in sorted(wanted)]
    if not hints:
        return []
    try:
        config = load_context_config(root)
        mapping = load_semantic_map(root, config.semantic_map)
        for hint in hints:
            query = TOPICS[hint["topic"]][0]
            refs = hint["references"]
            seen = set()
            for item in mapping.mappings:
                if item.file not in seen and any(word in item.semantic_id.lower() for word in query.split()):
                    seen.add(item.file)
                    refs.append("semantic:" + item.semantic_id)
                    if len(refs) == 2:
                        break
            if config.database.is_file():
                for hit in query_index(config, query, limit=12):
                    if not hit.path or hit.path in seen:
                        continue
                    path = root / hit.path
                    if path.resolve().is_relative_to(root.resolve()) and path.is_file():
                        seen.add(hit.path)
                        refs.append(f"{hit.path}:{hit.start_line}")
                        if len(refs) >= 3:
                            break
    except (sqlite3.Error, RuntimeError, ValueError, OSError):
        diagnostics.append("Architecture references incomplete. Inspect project sources directly.")
    return hints
