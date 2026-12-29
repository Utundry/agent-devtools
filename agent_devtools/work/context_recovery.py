"""Selective exact recovery and compact boundary receipts over existing stores."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from .context_units import parse_reference, resolve_unit
from .projection_delta import fingerprint
from .state import load_task_state
from .task_history import pending_boundaries, valid_id

MAX_REFERENCES = 16
DEFAULT_BYTES = 256 * 1024
MAX_BYTES = 2 * 1024 * 1024


def rehydrate(root: Path, references: Iterable[str], *, max_bytes: int = DEFAULT_BYTES) -> dict[str, Any]:
    """Explicit, all-or-nothing delivery of exact revisions; no implicit selection."""
    refs = list(dict.fromkeys(references))
    if not 1 <= len(refs) <= MAX_REFERENCES:
        raise ValueError(f"provide 1..{MAX_REFERENCES} distinct context references")
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_BYTES:
        raise ValueError(f"recovery max bytes must be 1024..{MAX_BYTES}")
    for ref in refs:
        if parse_reference(ref)[2] is None:
            raise ValueError("rehydration requires exact revision references; use context unit to resolve a current identity first")
    result = {"format": "agent-devtools-context-rehydration", "formatVersion": 1,
              "status": "blocked", "changesHostContext": False, "maxBytes": max_bytes}
    resolved = []
    statuses = []
    size = 0
    overflow = False
    for ref in refs:
        row = resolve_unit(root, ref, include_content=True)
        status = {"reference": ref, "status": row["status"]}
        if row.get("currentReference"):
            status["currentReference"] = row["currentReference"]
        statuses.append(status)
        if row["status"] == "ok" and not overflow:
            # Bound actual compact JSON UTF-8 bytes, not estimated model tokens.
            size += len(json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")) + 1
            if size > max_bytes:
                overflow = True
                resolved.clear()
            else:
                resolved.append(row)
    result["references"] = statuses
    if any(row["status"] != "ok" for row in statuses):
        result["reason"] = "one or more exact revisions unavailable; no content delivered"
        return result
    if not overflow:
        candidate = {**result, "status": "ok", "units": resolved}
        if len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")) <= max_bytes:
            return candidate
    result["reason"] = "recovered content exceeds byte budget; request fewer units or increase explicit budget; no truncation"
    return result


def boundary_receipt(root: Path, *, inspect_pending: bool = False) -> dict[str, Any]:
    """Read-only receipt, not a checkpoint or a claim that the host forgot data."""
    result: dict[str, Any] = {"status": "unavailable", "changesHostContext": False,
                             "recoveryCommand": "agent context sanitize --preview"}
    try:
        task = load_task_state(root)
        if task is None or not valid_id(task.get("taskId")):
            return {**result, "reason": "no valid current task"}
        result.update(status="available", taskReference=f"task:{task['taskId']}@{fingerprint(task)}",
                      referenceBasis="current-task-revision-not-a-retention-guarantee")
        if inspect_pending:
            pending = pending_boundaries(root, current_task_id=task["taskId"])
            result["pendingTaskBoundaries"] = len(pending)
            result["pendingRelevance"] = classify_pending(root, task, pending)
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        result.update(status="unavailable", reason=str(exc))
    return result


def classify_pending(root: Path, task: dict, pending: list[dict]) -> dict:
    """Advisory classification only. No disposition or protected-set mutation."""
    from .relevance_preference import prepare_relevance
    from .relevance_shadow import relation
    mapping = prepare_relevance(root).mapping
    counts = {'direct': 0, 'related': 0, 'unknown': 0, 'disjoint': 0}
    selected = []
    scopes = {s.strip().casefold() for s in task.get('scope', []) if s.strip() and s.casefold() not in {'unknown', 'project', 'global', '*'}}
    task_class = mapping.classify(task.get('scope', [])) if mapping else None
    for row in pending[:512]:
        other = {s.strip().casefold() for s in row.get('scope', []) if s.strip() and s.casefold() not in {'unknown', 'project', 'global', '*'}}
        match = 'unknown'
        if scopes & other:
            match = 'direct'
        elif mapping:
            record = mapping.classify(row.get('scope', []))
            value = relation(task_class, record)
            if value in {'direct', 'global'}:
                match = 'direct'
            elif value == 'disjoint':
                match = 'related' if mapping.expand(task_class) & record.mask else 'disjoint'
        counts[match] += 1
        if match in {'direct', 'related'}:
            review = row.get('completionReview') or {}
            selected.append({'reference': row['reference'], 'goal': str(row.get('goal', ''))[:240],
                             'relation': match, 'archivedStatus': row.get('archivedStatus'),
                             'acceptanceReview': review.get('acceptanceReview'),
                             'knowledgeReview': review.get('knowledgeReview'), 'blockerCount': len(row.get('blockers', []))})
    selected.sort(key=lambda r: (r['relation'] != 'direct', r['reference']))
    return {'counts': counts, 'notEvaluated': max(0, len(pending)-512), 'related': selected[:3],
            'relatedOmitted': max(0, len(selected)-3), 'basis': 'declared-scope-only-not-disposition'}


def continuation_brief(root: Path, reference: str) -> dict[str, Any]:
    """Bounded historical excerpts only. Never copy verification or acceptance state."""
    from .task_history import read_archived_task, TaskHistoryError

    result = {"reference": reference, "status": "unavailable"}
    try:
        kind, ids, digest = parse_reference(reference)
        if kind != "task" or not digest:
            return result
        previous = read_archived_task(root, ids[0], digest)
    except (ValueError, TaskHistoryError):
        return result
    if not previous or previous["status"] != "completed":
        return result

    def excerpt(value, limit):
        text = " ".join(str(value or "").split())
        return text if len(text) <= limit else text[:limit - 1] + "…"

    review = previous.get("completionReview")
    note = review.get("reviewNote") if isinstance(review, dict) else None
    return {**result, "status": "historical", "goal": excerpt(previous["goal"], 180),
            "reviewNote": excerpt(note or previous.get("summary"), 480),
            "decisions": [excerpt(item, 160) for item in previous["decisions"][-2:]]}
