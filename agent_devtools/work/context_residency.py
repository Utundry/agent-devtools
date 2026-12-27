"""Explicit scope attestations and immutable retained knowledge in the journal.

Placement is derived per opt-in projection. Retention is not current authority,
semantic understanding, a host delivery acknowledgement or a backup guarantee.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable

from .journal import _connect, journal_path
from .projection_delta import fingerprint
from .task_history import valid_id, valid_digest

TABLE = "context_retained_knowledge"
COLUMNS = ("seq", "knowledge_id", "digest", "body", "reason", "captured_at_utc")
MAX_ITEM_BYTES = 256 * 1024
MAX_BATCH_BYTES = 2 * 1024 * 1024
MAX_BATCH = 32
KINDS = {"decision", "requirement", "constraint"}
RESTORE_WHEN = ["scope-overlap", "affected-component", "unknown-applicability",
                "retrieval-matched", "current-or-pending-task-source", "explicit-dependency",
                "revision-changed", "scope-attestation-revoked"]
REVOCATION_KIND = "applicability-revocation"
REVOCATION_FORMAT = "agent-devtools-applicability-revocation"


class ResidencyError(RuntimeError):
    pass


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _scope_parts(scope: str) -> tuple[str, ...]:
    return tuple(scope.strip().replace("\\", "/").lower().strip("/").split("/"))


def _scoped(values: Any) -> bool:
    return (isinstance(values, list) and bool(values)
            and all(isinstance(s, str) and s.strip() and s.strip().lower() not in {"global", "project", "unknown", "*"}
                    and all(p not in {"", ".", "..", "*"} for p in _scope_parts(s)) for s in values))


def schema(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS context_retained_knowledge (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, knowledge_id TEXT NOT NULL,
        digest TEXT NOT NULL, body TEXT NOT NULL, reason TEXT NOT NULL,
        captured_at_utc TEXT NOT NULL, UNIQUE(knowledge_id, digest))""")


def _exists(conn: sqlite3.Connection) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone())


def decode_row(ident: str, digest: str, body: str, reason: str, stamp: str) -> dict[str, Any]:
    from .knowledge import validate_record
    try:
        if (not valid_id(ident) or not valid_digest(digest) or not isinstance(reason, str)
                or not reason.strip() or len(reason) > 1024 or not isinstance(stamp, str) or not stamp
                or not isinstance(body, str) or len(body.encode("utf-8")) > MAX_ITEM_BYTES):
            raise ValueError("invalid retained knowledge metadata")
        value = json.loads(body)
        if (not isinstance(value, dict) or value.get("id") != ident or fingerprint(value) != digest
                or validate_record(value) != value or value.get("kind") not in KINDS
                or value.get("status") != "active" or not _scoped(value.get("scope"))):
            raise ValueError("invalid retained knowledge revision or scope")
        return {"record": value, "reference": f"knowledge:{ident}@{digest}", "scope": value["scope"],
                "reason": reason, "capturedAtUtc": stamp, "recoverability": "retained"}
    except (ValueError, TypeError, RuntimeError, OverflowError) as exc:
        raise ResidencyError(f"invalid retained revision {ident}@{digest}: {exc}") from exc


def _revocation_reference(reference: Any) -> tuple[str, str]:
    from .context_units import parse_reference
    try:
        kind, ids, digest = parse_reference(reference)
        if kind != "knowledge" or digest is None:
            raise ValueError("exact knowledge revision required")
        return ids[0], digest
    except (ValueError, TypeError) as exc:
        raise ResidencyError(f"invalid revocation reference: {exc}") from exc


def _project_revocations(events: Iterable[Any], anchor: Any) -> dict[str, dict[str, Any]]:
    """Sticky, exact-revision withdrawal. Historical retained content is untouched."""
    result = {}
    for seq, event_id, task_id, kind, text, subject, raw, stamp in events:
        if kind != REVOCATION_KIND:
            continue
        try:
            value = json.loads(raw)
            ident, digest = _revocation_reference(subject)
            if (not valid_id(event_id) or not valid_id(task_id) or not isinstance(stamp, str) or not stamp
                    or not isinstance(value, dict) or set(value) != {"format", "formatVersion", "reference", "reason", "provenance"}
                    or value["format"] != REVOCATION_FORMAT or type(value["formatVersion"]) is not int
                    or value["formatVersion"] != 1 or value["reference"] != subject
                    or value["provenance"] != "explicit-agent-attestation"
                    or not isinstance(text, str) or not text.strip() or len(text) > 1024 or value["reason"] != text
                    or not anchor(ident, digest)):
                raise ResidencyError("invalid or unanchored applicability revocation")
            if subject in result:
                raise ResidencyError("duplicate applicability revocation")
            result[subject] = {"reason": text, "eventReference": f"event:{task_id}:{event_id}", "recordedAtUtc": stamp}
        except (ValueError, TypeError, RuntimeError) as exc:
            raise ResidencyError(f"invalid applicability event {event_id}: {exc}") from exc
    return result


def validate_history_revocations(events: list[list[Any]], retained: list[list[Any]]) -> None:
    anchors = {(row[1], row[2]) for row in retained}
    _project_revocations(events, lambda ident, digest: (ident, digest) in anchors)


def _revocations(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='semantic_events'").fetchone():
        return {}
    events = conn.execute("SELECT seq,id,task_id,kind,text,subject,metadata_json,created_at_utc "
                          "FROM semantic_events WHERE kind=? ORDER BY seq", (REVOCATION_KIND,))
    exists = _exists(conn)
    return _project_revocations(events, lambda ident, digest: exists and conn.execute(
        f"SELECT 1 FROM {TABLE} WHERE knowledge_id=? AND digest=?", (ident, digest)).fetchone())


def revoke_applicability(root: Path, reference: str, *, reason: str) -> dict[str, Any]:
    """Revoke a retained revision's scope attestation, even if it is historical.

    No implicit reattestation: a corrected knowledge revision requires its own
    explicit retain. Exact retries are idempotent and preserve the first reason.
    """
    from .state import load_task_state, utc_now
    from uuid import uuid4
    ident, digest = _revocation_reference(reference)
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 1024:
        raise ResidencyError("revocation requires a nonempty reason (max 1024 characters)")
    reason = reason.strip()
    try:
        state = load_task_state(root)
        task_id = (state or {}).get("taskId")
        if not valid_id(task_id):
            raise ResidencyError("revocation requires a current task for provenance")
        if not journal_path(root).is_file():
            raise ResidencyError("retained revision not found")
        with closing(_connect(root)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if not _exists(conn):
                raise ResidencyError("retained revision not found")
            row = conn.execute(f"SELECT knowledge_id,digest,body,reason,captured_at_utc FROM {TABLE} "
                               "WHERE knowledge_id=? AND digest=?", (ident, digest)).fetchone()
            if row is None:
                raise ResidencyError("retained revision not found")
            decode_row(*row)
            old = _revocations(conn).get(reference)
            if old:
                if old["reason"] != reason:
                    raise ResidencyError("revision already revoked with a different reason; original event retained")
                return {"status": "ok", "added": False, "reference": reference, "revocation": old,
                        "recoverability": "retained", "changesHostContext": False}
            if load_task_state(root) != state:
                raise ResidencyError("current task changed during revocation; retry")
            stamp, event_id = utc_now(), uuid4().hex
            metadata = {"format": REVOCATION_FORMAT, "formatVersion": 1, "reference": reference,
                        "reason": reason, "provenance": "explicit-agent-attestation"}
            conn.execute("INSERT INTO semantic_events(id,task_id,kind,text,subject,metadata_json,created_at_utc) "
                         "VALUES(?,?,?,?,?,?,?)", (event_id, task_id, REVOCATION_KIND, reason, reference, _json(metadata), stamp))
            return {"status": "ok", "added": True, "reference": reference,
                    "revocation": {"reason": reason, "eventReference": f"event:{task_id}:{event_id}", "recordedAtUtc": stamp},
                    "recoverability": "retained", "changesHostContext": False}
    except (OSError, sqlite3.Error, ValueError, TypeError, RuntimeError) as exc:
        raise ResidencyError(f"cannot revoke applicability: {exc}") from exc


def lookup_retained(root: Path, refs: Iterable[tuple[str, str]]) -> dict[str, dict[str, Any]]:
    """Only load requested exact revisions, never the entire retained corpus."""
    result = {}
    try:
        path = journal_path(root)
        if path.exists() and not path.is_file():
            raise ResidencyError("semantic journal path is not a file")
        if not path.is_file():
            return result
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            conn.execute("BEGIN")
            revoked = _revocations(conn)
            if not _exists(conn):
                return result
            for ident, digest in dict.fromkeys(refs):
                row = conn.execute(f"SELECT knowledge_id,digest,body,reason,captured_at_utc FROM {TABLE} "
                                   "WHERE knowledge_id=? AND digest=?", (ident, digest)).fetchone()
                if row is not None:
                    value = decode_row(*row)
                    if value["reference"] in revoked:
                        value["revocation"] = revoked[value["reference"]]
                    result[value["reference"]] = value
        return result
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        raise ResidencyError(f"cannot read retained knowledge: {exc}") from exc


def retain_knowledge(root: Path, references: Iterable[str], *, reason: str) -> dict[str, Any]:
    """An explicit agent attestation that the declared scopes cover applicability.

    This permits later *consideration* for deferral. It never sets placement.
    Validate the whole batch before writing; an identical retry is a no-op.
    """
    from .context_units import parse_reference
    from .knowledge import effective_statuses, effective_lifecycle_statuses
    from .knowledge_inventory import project_records
    from .state import utc_now
    refs = list(dict.fromkeys(references))
    if not 1 <= len(refs) <= MAX_BATCH or not isinstance(reason, str) or not reason.strip() or len(reason) > 1024:
        raise ResidencyError("provide 1..32 exact knowledge references and a nonempty scope-attestation reason (max 1024 characters)")
    reason = reason.strip()
    try:
        records = project_records(root)
        index = {r["id"]: r for r in records}
        statuses, lifecycle = effective_statuses(records), effective_lifecycle_statuses(records)
        planned = []
        size = 0
        stamp = utc_now()
        for ref in refs:
            kind, ids, digest = parse_reference(ref)
            record = index.get(ids[0]) if kind == "knowledge" else None
            if (not record or digest is None or fingerprint(record) != digest
                    or record.get("kind") not in KINDS or statuses.get(ids[0]) != "active"
                    or lifecycle.get(ids[0]) != "active" or not _scoped(record.get("scope"))):
                raise ResidencyError(f"retention rejected: {ref}; require exact active decision/requirement/constraint with explicit scoped applicability")
            body = _json(record)
            size += len(body.encode("utf-8"))
            if size > MAX_BATCH_BYTES:
                raise ResidencyError("retained batch exceeds byte budget; no truncation")
            row = (ids[0], digest, body, reason, stamp)
            decode_row(*row)
            planned.append(row)
        path = journal_path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        added = 0
        with closing(sqlite3.connect(path, timeout=5)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            schema(conn)
            revoked = _revocations(conn)
            for row in planned:
                if f"knowledge:{row[0]}@{row[1]}" in revoked:
                    raise ResidencyError("scope attestation revoked; retain a corrected knowledge revision instead")
                old = conn.execute(f"SELECT knowledge_id,digest,body,reason,captured_at_utc FROM {TABLE} "
                                   "WHERE knowledge_id=? AND digest=?", row[:2]).fetchone()
                if old is not None:
                    decode_row(*old)
                    if old[2] != row[2]:
                        raise ResidencyError("conflicting retained revision")
                else:
                    conn.execute(f"INSERT INTO {TABLE} (knowledge_id,digest,body,reason,captured_at_utc) VALUES (?,?,?,?,?)", row)
                    added += 1
        return {"status": "ok", "references": refs, "added": added, "recoverability": "retained",
                "placement": "not-assigned", "scopeAttestation": "explicit-agent", "changesHostContext": False}
    except (OSError, sqlite3.Error, ValueError, TypeError, RuntimeError) as exc:
        raise ResidencyError(f"cannot retain knowledge: {exc}") from exc


def _overlap(left: list[str], right: list[str]) -> bool:
    for a in map(_scope_parts, left):
        for b in map(_scope_parts, right):
            n = min(len(a), len(b))
            if a[:n] == b[:n]:
                return True
    return False


def _disjoint(mapping: Any, scopes: list[str], paths: list[str], record: dict[str, Any]) -> bool:
    """Conservative symmetric component/dependency and hierarchical check.

    Unknown path/scope, missing policy, malformed mapping => resident.
    """
    try:
        if not _scoped(scopes) or not _scoped(record.get("scope")) or _overlap(scopes, record["scope"]):
            return False
        task, other = mapping.classify(scopes), mapping.record(record)
        if task.state != "SCOPED" or other.state != "SCOPED":
            return False
        # Unlike ranking preferences, safety uses the full transitive impact closure.
        policy = mapping.policy
        task_mask = task.mask
        if paths:
            path_mask, _ = policy.classify(paths)
            if not path_mask or path_mask & (policy.global_bit | policy.unknown_bit):
                return False
            task_mask |= path_mask
        return not (policy.expand(task_mask)[0] & other.mask or policy.expand(other.mask)[0] & task_mask)
    except (AttributeError, ValueError, TypeError, KeyError, RuntimeError):
        return False


def plan_residency(root: Path, *, protected: dict[str, dict[str, Any]], active: dict[str, dict[str, Any]],
                   baseline: dict[str, Any], state: dict[str, Any], pending_tasks: list[dict[str, Any]],
                   linked: set[str], mapping: Any, matched_ids: set[str]) -> dict[str, Any]:
    """No writes. Re-evaluate the exact revision and observable applicability on each opt-in preview."""
    refs = [(ident, fingerprint(active[ident])) for ident in protected if active[ident]["kind"] in KINDS]
    saved = lookup_retained(root, refs)
    selected = {row["id"] for key in ("knowledge", "possiblyRelated") for row in baseline.get(key, [])}
    task_ids = {state.get("taskId"), *(t.get("taskId") for t in pending_tasks)}
    scopes = list(baseline.get("scope", []))
    # Pending obligations remain protected; an unknown pending scope is conservative.
    unknown_pending = False
    for task in pending_tasks:
        if not _scoped(task.get("scope")):
            unknown_pending = True
        else:
            scopes.extend(task["scope"])
    reserve = []
    revoked_attestations = {}
    restored = 0
    for ident, digest in refs:
        record = active[ident]
        ref = f"knowledge:{ident}@{digest}"
        retained = saved.get(ref)
        if retained is None:
            continue
        if retained.get("revocation"):
            revoked_attestations[ident] = retained["revocation"]
            restored += 1
            continue
        session = record.get("sourceSession") or {}
        eligible = (not unknown_pending and ident not in selected and ident not in matched_ids and ident not in linked
                    and session.get("taskId") not in task_ids - {None, ""}
                    and not record.get("sourceRefs") and not record.get("evidenceRefs")
                    and _disjoint(mapping, scopes, baseline.get("paths", []), record))
        if eligible:
            reserve.append({"reference": ref, "scope": retained["scope"], "protection": "protected",
                            "placement": "deferred", "recoverability": "retained"})
        else:
            restored += 1
    return {"reserve": reserve, "restoreWhen": RESTORE_WHEN, "retainedResident": restored,
            "revokedAttestations": revoked_attestations,
            "basis": "explicit-scope-attestation-and-current-observed-applicability"}


def layer_working_set(candidate: dict[str, Any], *, active: dict[str, dict[str, Any]],
                      state: dict[str, Any], pending_tasks: list[dict[str, Any]],
                      linked: set[str], mapping: Any) -> dict[str, Any]:
    """Partition an already validated preview. L2's full manifest is host-side.

    This cannot authorize additional deferrals: use only the reserve produced
    by plan_residency. Both L0 and L1 retain their complete protected rows.
    """
    from .knowledge_compact import qualifiers
    task_ids = {state.get("taskId"), *(row.get("taskId") for row in pending_tasks)} - {None, ""}
    pinned, working = [], []
    for row in candidate["protectedKnowledge"]:
        record = active[row["id"]]
        scoped = False
        try:
            scoped = _scoped(record.get("scope")) and mapping.record(record).state == "SCOPED"
        except (AttributeError, ValueError, TypeError, KeyError, RuntimeError):
            pass
        if (row.get("scopeAttestation") == "revoked" or not scoped or record["kind"] not in KINDS or row["id"] in linked
                or (record.get("sourceSession") or {}).get("taskId") in task_ids
                or record.get("sourceRefs") or record.get("evidenceRefs") or qualifiers(record)):
            pinned.append(row)
        else:
            working.append(row)
    candidate["pinnedKnowledge"] = pinned
    candidate["protectedKnowledge"] = working
    entries = sorted(candidate.pop("protectedReserve"), key=lambda row: row["reference"])
    manifest = {"format": "agent-devtools-protected-reserve-manifest", "formatVersion": 1,
                "taskId": candidate["taskId"], "restoreWhen": list(candidate["restoreWhen"]), "entries": entries}
    digest = fingerprint(manifest)
    candidate["reserveSummary"] = {"count": len(entries), "fingerprint": digest,
                                   "recovery": "retained-local-exact-revisions",
                                   "manifestCommand": f"agent context sanitize --reserve-manifest {digest}"}
    candidate["levels"] = {
        "L0": ["task", "operational", "pendingTaskBoundaries", "pinnedKnowledge"],
        "L1": ["protectedKnowledge", "knowledge", "possiblyRelated"],
        "L2": ["reserveSummary", "restoreWhen"],
        "L3": {"access": "on-demand", "commands": ["agent context task-history", "agent context unit", "agent context rehydrate"]},
    }
    candidate["format"] = "agent-devtools-layered-working-set-preview"
    return manifest
