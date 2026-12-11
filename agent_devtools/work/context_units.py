"""Typed, revision-bound references to existing semantic sources.

No new text corpus, no automatic placement or relevance decision, no host reset.
A successful resolution proves availability now, not future retention.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .projection_delta import fingerprint
from .task_history import TaskHistoryError, read_archived_task, valid_digest, valid_id


def parse_reference(reference: str) -> tuple[str, list[str], str | None]:
    if not isinstance(reference, str) or len(reference) > 400:
        raise ValueError("invalid context unit reference")
    base, sep, digest = reference.partition("@")
    kind, *ids = base.split(":")
    if kind not in {"task", "event", "knowledge"} or len(ids) != (2 if kind == "event" else 1):
        raise ValueError("expected task:<id>, event:<taskId>:<id> or knowledge:<id>")
    if not all(valid_id(ident) for ident in ids) or (sep and not valid_digest(digest)):
        raise ValueError("invalid context unit ID or revision digest")
    return kind, ids, digest if sep else None


def _resolve(root: Path, kind: str, ids: list[str], expected: str | None) -> tuple[Any, dict[str, Any]]:
    if kind == "task":
        from .state import TaskStateError, load_task_state
        state_error = None
        try:
            state = load_task_state(root)
        except (TaskStateError, OSError, ValueError, TypeError) as exc:
            state_error = exc
            state = None
        if state is not None and state.get("taskId") == ids[0] and (expected is None or fingerprint(state) == expected):
            return state, {"source": "current-task", "scope": state.get("scope", []),
                           "validity": state.get("status"), "scopeOrigin": "task"}
        archived = read_archived_task(root, ids[0], expected)
        if archived is not None:
            return archived, {"source": "task-history", "scope": archived.get("scope", []),
                              "validity": "historical-envelope", "scopeOrigin": "task"}
        if state is not None and state.get("taskId") == ids[0]:
            return state, {"source": "current-task", "scope": state.get("scope", []),
                           "validity": state.get("status"), "scopeOrigin": "task"}
        if expected is not None:
            latest = read_archived_task(root, ids[0])
            if latest is not None:
                return latest, {"source": "task-history", "scope": latest.get("scope", []),
                                "validity": "historical-envelope", "scopeOrigin": "task"}
        if state_error is not None:
            raise TaskHistoryError(f"current task unavailable: {state_error}") from state_error
        return None, {}
    if kind == "event":
        from .journal import events_for_task, journal_path
        path = journal_path(root)
        if path.exists() and not path.is_file():
            raise TaskHistoryError("semantic journal path is not a file")
        matches = [row for row in events_for_task(root, ids[0]) if row.get("id") == ids[1]]
        if len(matches) > 1:
            raise TaskHistoryError("ambiguous event identity")
        if not matches:
            return None, {}
        row = matches[0]
        metadata = row.get("metadata")
        if not isinstance(metadata, dict) or metadata.get("invalidMetadata") is True:
            raise TaskHistoryError("semantic event metadata is unavailable")
        scope = metadata.get("taskScope") if isinstance(metadata, dict) else None
        return row, {"source": "semantic-journal", "scope": scope if isinstance(scope, list) else [],
                     "scopeOrigin": "event-task" if isinstance(scope, list) else "unknown",
                     "validity": "recorded-event-not-current-truth", "kind": row.get("kind")}
    from .knowledge import load_records, effective_statuses, effective_lifecycle_statuses
    from .knowledge_inventory import require_project_inventory
    inv = require_project_inventory(root)
    records = list(inv.records) if inv is not None else load_records(root)
    matches = [row for row in records if row.get("id") == ids[0]]
    if len(matches) > 1:
        raise TaskHistoryError("ambiguous knowledge identity")
    if not matches:
        return None, {}
    row = matches[0]
    provenance = row.get("scopeProvenance") or {}
    return row, {"source": "durable-knowledge",
                 **({"sourceLocator": inv.sources[ids[0]]} if inv is not None else {}), "scope": row.get("scope", []),
                 "scopeOrigin": provenance.get("origin", "unknown"), "kind": row.get("kind"),
                 "validity": effective_lifecycle_statuses(records).get(ids[0]),
                 "semanticStatus": effective_statuses(records).get(ids[0])}


def resolve_unit(root: Path, reference: str, *, include_content: bool = False) -> dict[str, Any]:
    kind, ids, expected = parse_reference(reference)
    base = ":".join([kind, *ids])
    result: dict[str, Any] = {"format": "agent-devtools-context-unit", "formatVersion": 1,
                              "id": base, "sourceKind": kind, "requestedDigest": expected,
                              "placement": None, "protection": "unassessed"}
    try:
        current_error = None
        try:
            payload, info = _resolve(root, kind, ids, expected)
        except (OSError, RuntimeError, ValueError, TypeError) as exc:
            if kind != "knowledge" or expected is None:
                raise
            # A damaged current inventory is not authority for current truth,
            # but must not prevent recovery of a previously retained exact body.
            payload, info, current_error = None, {}, str(exc)
        retained = None
        if kind == "knowledge" and expected is not None:
            from .context_residency import lookup_retained
            retained = lookup_retained(root, [(ids[0], expected)]).get(reference)
            if retained is not None and (payload is None or fingerprint(payload) != expected):
                # A historical snapshot is evidence of old content, not current applicability.
                payload = retained["record"]
                info = {"source": "retained-knowledge", "scope": retained["scope"],
                        "validity": "historical-retained-revision", "scopeOrigin": "retained-revision",
                        "kind": payload["kind"]}
        if payload is None:
            if current_error is not None:
                return {**result, "status": "unavailable", "recovery": "unavailable", "error": current_error}
            return {**result, "status": "missing", "recovery": "unavailable"}
        digest = fingerprint(payload)
        if expected is not None and expected != digest:
            # Never silently substitute the current revision for historical content.
            return {**result, "status": "revision-mismatch", "recovery": "unavailable",
                    "currentReference": f"{base}@{digest}"}
        result.update(info, status="ok", recovery="retained" if retained else "verified", digest=digest,
                      reference=f"{base}@{digest}")
        if current_error is not None:
            result["currentSourceDiagnostic"] = current_error
        if retained and retained.get("revocation"):
            result["scopeAttestation"] = "revoked"
            result["applicabilityRevocation"] = retained["revocation"]
        if include_content:
            result["content"] = payload
        return result
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        return {**result, "status": "unavailable", "recovery": "unavailable", "error": str(exc)}
