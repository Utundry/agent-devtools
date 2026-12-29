from __future__ import annotations

from pathlib import Path
from typing import Any

AGENTS_REL = Path("AGENTS.md")
AGENTS_BEGIN = "<!-- >>> Agent DevTools workflow >>>"
AGENTS_END = "<!-- <<< Agent DevTools workflow <<< -->"


def managed_block() -> str:
    return AGENTS_BEGIN + "\n" + """## Agent DevTools workflow

For substantial work use the agent CLI. Restore it via approved bootstrap if missing.
- Use English for tool requests and cognition. Use the user's language for replies and user-facing docs. Keep original requirements, quotes, IDs and stored knowledge in their source language. You own semantic search tuning (config).
- Canonical routine: `begin` -> project-native work -> `work complete`. Use `begin --goal` once. Continue completed work with `--continue-last`. Do not rerun `begin` for ordinary user follow-ups. Do not run `workflow show` or `capabilities --json` as a routine preamble.
- After a transport/chat/SSE interruption or lost turn run `begin` without `--goal`. Follow project state and its next action. Do not reconstruct progress from conversation memory. Preserve evidence and blockers.
- Consult durable knowledge before changing behavior. Pass IDs via `begin --scope`. Expand excerpts before relying on them. Track .agent-knowledge, marked Markdown and config. Runtime, cache and .agent-work are disposable.
- Task Gap Resolution Gate: ordinary goals proceed without a user turn. If `begin` reports alignment ready, do not run `work align` routinely. If ambiguity risks expensive rework or changed results, log it, offer concrete options and clarify before coding. `work align --user-approved` is valid only after a recorded gap requires clarification.
- Preserve work. Never reset without permission. Managed-state write path: use its canonical CLI/API for active task state, journal, durable knowledge JSON, verification evidence, handoffs, projections and update/release state. Validated direct writes are reserved for explicit migration/repair paths. Never create `.agent-knowledge` records manually when checkpoint/remember/promotion can perform the transition.
- Normal surface: auto checks. The checkpoint is the routine authority for durable classification. Allow zero promotions. Do not use `task update` for normal findings/decisions/assumptions. Use cognition. Do not use `work enter` instead of `begin`. Do not use `work finish` for routine completion. Do not start routine work with `work enter`. Reserve it for debugging or integrating the lifecycle primitive. Do not call `knowledge promote` directly in routine work. Do not explore advanced primitives.
- On scope change use `cue scan` (checkout: `--project ID PATH`). Ask before confirm actions. Batch questions, continue independent work. Silence is not consent.
- Before each action read `context expand instruction:NAME [...]` once per revision, even without cues. Project guidance is advisory. Never waive safety, alignment, verification or release gates, change profiles to pass or remove user locks without approval.
  - database: schema edits. alignment: gaps. docs: before editing canonical documentation, mark reusable rules and preserve IDs. cognition: semantic capture, prefer `cognition batch` for multiple events. knowledge: stale facts or promotion.
  - failure: record each observed external-tool failure once via `cognition tool-failure`. Do not loop. Stop after two equivalent unresolved failures. Preserve progress. Resolve mandatory blockers. Expected misses and test assertions are results.
  - verification: before interim `check run --profile affected`, evidence or read-only closeout. Do not repeat current checks. Research uses `python devtools/agent/agent.py verify research`. release: before packaging, publishing, deployment or handoff. config: search misses or config edits. tips: optional recommendations.
  - completion: before closeout perform a Knowledge Review, verify technical and user-visible outcomes, resolve blockers. Use `complete KNOWLEDGE ACCEPTANCE "evidence"` or `--knowledge-review`, `--acceptance-review`, `--review-note`. If untested give reproducible numbered steps and expected results. Mark user acceptance pending, delegation is not evidence of PASS.
""" + AGENTS_END


def action(root: Path) -> str:
    path = root / AGENTS_REL
    if not path.exists():
        return "create"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return "update-managed-block"
    block = managed_block()
    if block in text:
        return "unchanged"
    if AGENTS_BEGIN in text or AGENTS_END in text:
        return "update-managed-block"
    return "append"


def ensure(root: Path) -> str:
    path = root / AGENTS_REL
    planned = action(root)
    if planned == "unchanged":
        return planned
    try:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
    except (OSError, UnicodeDecodeError):
        text = ""
    block = managed_block()
    start = text.find(AGENTS_BEGIN)
    end = text.find(AGENTS_END)
    if start >= 0 and end >= start:
        end += len(AGENTS_END)
        prefix = text[:start].rstrip("\n")
        suffix = text[end:].lstrip("\n")
        updated = "\n\n".join(part for part in (prefix, block, suffix) if part) + "\n"
    else:
        prefix = text.rstrip("\n")
        updated = ((prefix + "\n\n") if prefix else "") + block + "\n"
    path.write_text(updated, encoding="utf-8")
    return planned


def status(root: Path) -> dict[str, Any]:
    return {
        "format": "agent-devtools-agent-onboarding",
        "formatVersion": 1,
        "path": AGENTS_REL.as_posix(),
        "action": action(root),
        "managedBlock": True,
    }
