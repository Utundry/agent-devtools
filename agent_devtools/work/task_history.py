"""Immutable task-boundary envelopes in the existing semantic journal database.

This is not a second current-task store. No history is pruned automatically.
The archived payload is the validated task envelope, not the original JSON bytes.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from .journal import journal_path
from .projection_delta import fingerprint

_ID = re.compile(r"[A-Za-z0-9._-]{1,128}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_TABLE = "task_boundary_snapshots"


class TaskHistoryError(RuntimeError):
    pass


def valid_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_ID.fullmatch(value)) and value not in {".", ".."}


def valid_digest(value: Any) -> bool:
    return isinstance(value, str) and bool(_DIGEST.fullmatch(value))


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _schema(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS task_boundary_snapshots (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id TEXT NOT NULL, digest TEXT NOT NULL, body TEXT NOT NULL,
        reason TEXT NOT NULL, captured_at_utc TEXT NOT NULL,
        UNIQUE(task_id, digest))""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_task_boundary_task_seq "
                 "ON task_boundary_snapshots(task_id, seq)")


def _exists(conn: sqlite3.Connection) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (_TABLE,)).fetchone())


def _decode(task_id: str, digest: str, body: str) -> dict[str, Any]:
    from .state import validate_task_state, TaskStateError
    try:
        state = json.loads(body)
        if not isinstance(state, dict) or state.get("taskId") != task_id or fingerprint(state) != digest:
            raise ValueError("task identity or digest mismatch")
        validate_task_state(state)
        return state
    except (ValueError, TypeError, TaskStateError) as exc:
        raise TaskHistoryError(f"invalid archived task {task_id}@{digest}: {exc}") from exc


def archive_in_transaction(conn: sqlite3.Connection, state: dict[str, Any], *, reason: str) -> str:
    """Use the caller's write transaction; never commit independently."""
    from .state import validate_task_state, utc_now
    if reason not in {"replace", "clear"}:
        raise ValueError("unsupported task boundary reason")
    state = validate_task_state(state)
    task_id = state.get("taskId")
    if not valid_id(task_id):
        raise ValueError("task has no valid stable ID; preserve it explicitly before replacement")
    body, digest = _json(state), fingerprint(state)
    _schema(conn)
    row = conn.execute("SELECT body FROM task_boundary_snapshots WHERE task_id=? AND digest=?",
                       (task_id, digest)).fetchone()
    if row is not None:
        _decode(task_id, digest, row[0])
        if row[0] != body:
            raise ValueError("conflicting archive content")
    else:
        conn.execute("INSERT INTO task_boundary_snapshots "
                     "(task_id,digest,body,reason,captured_at_utc) VALUES (?,?,?,?,?)",
                     (task_id, digest, body, reason, utc_now()))
    return f"task:{task_id}@{digest}"


def archive_task(root: Path, state: dict[str, Any], *, reason: str) -> str:
    """Commit before replacement; retries with identical content are idempotent."""
    from .state import TaskStateError
    try:
        path = journal_path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=5)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            return archive_in_transaction(conn, state, reason=reason)
    except (OSError, sqlite3.Error, ValueError, TypeError, TaskStateError) as exc:
        raise TaskHistoryError(f"cannot preserve outgoing task: {exc}") from exc


def read_archived_task(root: Path, task_id: str, digest: str | None = None) -> dict[str, Any] | None:
    if not valid_id(task_id) or (digest is not None and not valid_digest(digest)):
        raise TaskHistoryError("invalid archived task reference")
    try:
        path = journal_path(root)
        if path.exists() and not path.is_file():
            raise TaskHistoryError("semantic journal path is not a file")
        if not path.is_file():
            return None
        # Open read-only, avoiding accidental creation/migration on inspection.
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            if not _exists(conn):
                return None
            sql = "SELECT digest,body FROM task_boundary_snapshots WHERE task_id=?"
            args = (task_id,) if digest is None else (task_id, digest)
            if digest is not None:
                sql += " AND digest=?"
            row = conn.execute(sql + " ORDER BY seq DESC LIMIT 1", args).fetchone()
        return _decode(task_id, row[0], row[1]) if row else None
    except (OSError, sqlite3.Error) as exc:
        raise TaskHistoryError(f"cannot read task history: {exc}") from exc


def list_history(root: Path, *, limit: int = 20, before: int | None = None) -> dict[str, Any]:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise TaskHistoryError("history limit must be 1..100")
    if before is not None and (type(before) is not int or before < 1):
        raise TaskHistoryError("history cursor must be a positive sequence number")
    result: dict[str, Any] = {"format": "agent-devtools-task-history", "formatVersion": 1,
                             "snapshots": [], "more": False, "nextBefore": None}
    try:
        path = journal_path(root)
        if path.exists() and not path.is_file():
            raise TaskHistoryError("semantic journal path is not a file")
        if not path.is_file():
            return result
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            if not _exists(conn):
                return result
            sql = "SELECT seq,task_id,digest,body,reason,captured_at_utc FROM task_boundary_snapshots"
            args = (limit + 1,)
            if before is not None:
                sql += " WHERE seq < ?"
                args = (before, limit + 1)
            rows = conn.execute(sql + " ORDER BY seq DESC LIMIT ?", args).fetchall()
        result["more"] = len(rows) > limit
        if result["more"]:
            result["nextBefore"] = rows[limit - 1][0]
        for seq, ident, digest, body, reason, captured in rows[:limit]:
            item = {"reference": f"task:{ident}@{digest}", "taskId": ident,
                    "reason": reason, "capturedAtUtc": captured, "seq": seq}
            try:
                state = _decode(ident, digest, body)
                item.update(goal=state["goal"], taskStatus=state["status"], recovery="verified")
            except TaskHistoryError:
                item["recovery"] = "unavailable"
            result["snapshots"].append(item)
        return result
    except (sqlite3.Error, OSError) as exc:
        raise TaskHistoryError(f"cannot list task history: {exc}") from exc


def pending_boundaries(root: Path, *, current_task_id: str) -> list[dict[str, Any]]:
    """Last retained envelope of each non-current task with unresolved work.

    Explicit disposition events apply only to the exact latest boundary.
    Completed tasks with explicitly pending closeout reviews are included. A damaged
    latest envelope is an error, never evidence that a task has no obligations.
    """
    result: list[dict[str, Any]] = []
    try:
        path = journal_path(root)
        if path.exists() and not path.is_file():
            raise TaskHistoryError("semantic journal path is not a file")
        if not path.is_file():
            return result
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            from .boundary_obligations import dispositions, has_pending, TERMINAL
            conn.execute("BEGIN")
            resolved = dispositions(conn)
            if not _exists(conn):
                return result
            rows = conn.execute(
                "SELECT s.task_id,s.digest,s.body FROM task_boundary_snapshots s "
                "JOIN (SELECT task_id,MAX(seq) AS latest FROM task_boundary_snapshots "
                "WHERE task_id<>? GROUP BY task_id) b ON s.seq=b.latest ORDER BY s.seq DESC",
                (current_task_id,),
            )
            for ident, digest, body in rows:
                if not valid_id(ident) or not valid_digest(digest):
                    raise TaskHistoryError("invalid archived task reference")
                state = _decode(ident, digest, body)
                reference = f"task:{ident}@{digest}"
                disposition = resolved.get(reference)
                if disposition is not None and disposition["status"] in TERMINAL:
                    continue
                if not has_pending(state) and disposition is None:
                    continue
                keys = ("goal", "scope", "constraints", "definitionOfDone", "requirements", "decisions",
                        "assumptions", "openQuestions", "blockers", "evidence", "verification",
                        "nextStep", "taskAlignment", "completionReview")
                result.append({"reference": f"task:{ident}@{digest}", "taskId": ident,
                               "archivedStatus": state.get("status"),
                               "basis": "last-retained-boundary-not-current-truth",
                               **{k: state[k] for k in keys if k in state}})
                if disposition is not None:
                    result[-1]["obligationDisposition"] = disposition
        return result
    except (sqlite3.Error, OSError) as exc:
        raise TaskHistoryError(f"cannot inspect pending task boundaries: {exc}") from exc
