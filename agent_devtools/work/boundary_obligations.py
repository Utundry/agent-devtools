"""Append-only attestations for whole archived task envelopes, not a task manager.

A disposition changes the pending projection of one exact boundary. It neither
rewrites the task snapshot nor proves that the underlying work was performed.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Iterable

from .journal import _connect
from .task_history import TaskHistoryError, _decode, _exists, valid_digest, valid_id

KIND = "boundary-disposition"
FORMAT = "agent-devtools-boundary-disposition"
STATES = {"open", "blocked", "delegated", "fulfilled", "cancelled", "superseded"}
TERMINAL = {"fulfilled", "cancelled", "superseded"}


class BoundaryObligationError(TaskHistoryError):
    pass


def _reference(value: Any) -> tuple[str, str]:
    if not isinstance(value, str) or not value.startswith("task:"):
        raise BoundaryObligationError("expected exact task:<id>@SHA256 reference")
    ident, sep, digest = value[5:].partition("@")
    if not sep or not valid_id(ident) or not valid_digest(digest):
        raise BoundaryObligationError("expected exact task:<id>@SHA256 reference")
    return ident, digest


def _nonempty(value: Any, limit: int) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def has_pending(state: dict[str, Any]) -> bool:
    review = state.get("completionReview") or {}
    if not isinstance(review, dict):
        raise BoundaryObligationError("invalid archived completion review")
    return bool(state.get("status") == "active" or state.get("blockers")
                or any(review.get(k) == "pending" for k in ("knowledgeReview", "acceptanceReview")))


def validate_disposition(task_id: str, subject: str, text: str, value: Any) -> dict[str, Any]:
    """Strict metadata schema shared by local reads and handoff preflight."""
    keys = {"format", "formatVersion", "reference", "status", "reason", "evidence", "delegate",
            "successor", "userApproved", "provenance"}
    if (not isinstance(value, dict) or set(value) != keys or value["format"] != FORMAT
            or type(value["formatVersion"]) is not int or value["formatVersion"] != 1
            or value["provenance"] != "explicit-agent-attestation"):
        raise BoundaryObligationError("invalid boundary disposition metadata")
    ident, _ = _reference(value["reference"])
    status = value["status"]
    if (ident != task_id or subject != value["reference"] or not isinstance(status, str) or status not in STATES
            or not _nonempty(value["reason"], 1024) or text != value["reason"]
            or type(value["userApproved"]) is not bool):
        raise BoundaryObligationError("invalid boundary disposition identity, status or reason")
    evidence = value["evidence"]
    if (not isinstance(evidence, list) or len(evidence) > 16
            or not all(_nonempty(item, 512) for item in evidence) or len(set(evidence)) != len(evidence)):
        raise BoundaryObligationError("invalid boundary disposition evidence")
    if status == "fulfilled" and not evidence:
        raise BoundaryObligationError("fulfilled requires explicit evidence reference or description")
    if status == "cancelled" and not value["userApproved"]:
        raise BoundaryObligationError("cancelled requires an explicit user-approval attestation")
    if status == "delegated":
        if not _nonempty(value["delegate"], 512):
            raise BoundaryObligationError("delegated requires a named recipient or task")
    elif value["delegate"] is not None:
        raise BoundaryObligationError("delegate is valid only for delegated")
    if status == "superseded":
        target, _ = _reference(value["successor"])
        if target == ident:
            raise BoundaryObligationError("supersession requires a different archived task")
    elif value["successor"] is not None:
        raise BoundaryObligationError("successor is valid only for superseded")
    return value


def _project(events: Iterable[Any], snapshot: Callable[[str, str], Any]) -> dict[str, dict[str, Any]]:
    latest = {}
    anchors: dict[tuple[str, str], int] = {}

    def anchor(ref: str) -> int:
        ident, digest = _reference(ref)
        key = (ident, digest)
        if key not in anchors:
            row = snapshot(ident, digest)
            if row is None:
                raise BoundaryObligationError("disposition source or successor snapshot missing")
            seq, body = row
            if not has_pending(_decode(ident, digest, body)):
                raise BoundaryObligationError("disposition anchor has no archived unresolved work")
            anchors[key] = seq
        return anchors[key]
    for row in events:
        seq, event_id, task_id, kind, text, subject, raw, stamp = row
        if kind != KIND:
            continue
        try:
            if not valid_id(event_id) or not _nonempty(stamp, 128):
                raise BoundaryObligationError("invalid disposition event identity")
            value = validate_disposition(task_id, subject, text, json.loads(raw))
            source = anchor(value["reference"])
            if value["successor"] is not None:
                target = anchor(value["successor"])
                # Monotonically newer successors prevent cycles, including on import.
                if target <= source:
                    raise BoundaryObligationError("supersession requires a newer retained successor")
        except (ValueError, TypeError) as exc:
            raise BoundaryObligationError(f"invalid disposition event {event_id}: {exc}") from exc
        latest[subject] = {**value, "eventId": event_id, "eventReference": f"event:{task_id}:{event_id}",
                           "recordedAtUtc": stamp, "seq": seq}
    return latest


def validate_history_dispositions(events: list[list[Any]], snapshots: list[list[Any]]) -> None:
    if any(row[3] == KIND for row in events):
        anchors = {(r[1], r[2]): (r[0], r[3]) for r in snapshots}
        _project(events, lambda ident, digest: anchors.get((ident, digest)))


def dispositions(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Read inside caller's snapshot/transaction; no schema writes on reads."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='semantic_events'").fetchone():
        return {}
    rows = conn.execute("SELECT seq,id,task_id,kind,text,subject,metadata_json,created_at_utc "
                        "FROM semantic_events WHERE kind=? ORDER BY seq", (KIND,)).fetchall()
    if not rows:
        return {}
    if not _exists(conn):
        raise BoundaryObligationError("disposition history has no task snapshots")
    def snapshot(ident: str, digest: str):
        return conn.execute("SELECT seq,body FROM task_boundary_snapshots WHERE task_id=? AND digest=?",
                            (ident, digest)).fetchone()
    return _project(rows, snapshot)


def record_disposition(root: Path, reference: str, *, status: str, reason: str,
                       evidence: Iterable[str] = (), delegate: str | None = None,
                       successor: str | None = None, user_approved: bool = False) -> dict[str, Any]:
    """Apply to latest non-current boundary only. Exact retries are idempotent.

    Fulfilled/cancelled/superseded attest discharge of ALL obligations in that
    envelope. Delegation and blocking never discharge an obligation.
    """
    from .state import load_task_state, utc_now
    ident, digest = _reference(reference)
    if not isinstance(reason, str):
        raise BoundaryObligationError("reason is required")
    reason = reason.strip()
    metadata = {"format": FORMAT, "formatVersion": 1, "reference": reference, "status": status,
                "reason": reason, "evidence": list(evidence), "delegate": delegate,
                "successor": successor, "userApproved": user_approved,
                "provenance": "explicit-agent-attestation"}
    validate_disposition(ident, reference, reason, metadata)
    try:
        current = load_task_state(root)
        current_id = (current or {}).get("taskId")
        if ident == current_id:
            raise BoundaryObligationError("current task uses the normal completion workflow")
        # Avoid creating a journal just for a nonexistent reference.
        from .journal import journal_path
        if not journal_path(root).is_file():
            raise BoundaryObligationError("archived boundary not found")
        with closing(_connect(root)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if not _exists(conn):
                raise BoundaryObligationError("archived boundary not found")
            def latest(task_id: str):
                return conn.execute("SELECT seq,digest,body FROM task_boundary_snapshots "
                                    "WHERE task_id=? ORDER BY seq DESC LIMIT 1", (task_id,)).fetchone()
            row = latest(ident)
            if row is None or row[1] != digest:
                raise BoundaryObligationError("not the latest archived task revision")
            state = _decode(ident, digest, row[2])
            projected = dispositions(conn)
            old = projected.get(reference)
            if not has_pending(state) and old is None:
                raise BoundaryObligationError("archived task has no unresolved boundary work")
            if old is not None and all(old[key] == value for key, value in metadata.items()):
                return {"status": "ok", "added": False, "disposition": old}
            if successor is not None:
                target_id, target_digest = _reference(successor)
                target = latest(target_id)
                target_disposition = projected.get(successor)
                if (target_id == current_id or target is None or target[1] != target_digest or target[0] <= row[0]
                        or not has_pending(_decode(target_id, target_digest, target[2]))
                        or (target_disposition and target_disposition["status"] in TERMINAL)):
                    raise BoundaryObligationError("successor must be a newer unresolved archived boundary; delegate to a current task instead")
            if load_task_state(root) != current:
                raise BoundaryObligationError("current task changed during disposition; retry")
            event_id, stamp = uuid.uuid4().hex, utc_now()
            cursor = conn.execute("INSERT INTO semantic_events(id,task_id,kind,text,subject,metadata_json,created_at_utc) "
                                  "VALUES(?,?,?,?,?,?,?)", (event_id, ident, KIND, reason, reference,
                                  json.dumps(metadata, ensure_ascii=False, sort_keys=True, allow_nan=False), stamp))
            return {"status": "ok", "added": True, "disposition": {**metadata, "eventId": event_id,
                    "eventReference": f"event:{ident}:{event_id}", "recordedAtUtc": stamp, "seq": cursor.lastrowid}}
    except (OSError, sqlite3.Error, ValueError, TypeError, RuntimeError) as exc:
        raise BoundaryObligationError(f"cannot record boundary disposition: {exc}") from exc


def list_obligations(root: Path, *, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    from .state import load_task_state
    from .task_history import pending_boundaries
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise BoundaryObligationError("obligation limit must be 1..100 and offset nonnegative")
    try:
        current = load_task_state(root) or {}
        pending = pending_boundaries(root, current_task_id=current.get("taskId", ""))
        rows = [{"reference": row["reference"], "goal": row["goal"],
                 "status": (row.get("obligationDisposition") or {}).get("status", "open"),
                 "dispositionEvent": (row.get("obligationDisposition") or {}).get("eventReference")}
                for row in pending[offset:offset + limit]]
        return {"status": "ok", "basis": "current-projection-of-archived-boundaries",
                "count": len(pending), "items": rows,
                "nextOffset": offset + limit if offset + limit < len(pending) else None}
    except (OSError, ValueError, RuntimeError) as exc:
        raise BoundaryObligationError(f"cannot list obligations: {exc}") from exc
