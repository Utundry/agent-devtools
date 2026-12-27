from __future__ import annotations

from pathlib import Path
from typing import Any

from .journal import SemanticJournalError, append_events, events_for_task, possible_stale_cognition
from .knowledge import effective_lifecycle_statuses, effective_statuses, KnowledgeError
from .knowledge_inventory import project_records
from .state import TaskStateError, load_task_state, utc_now
from .projection_delta import fingerprint
from .context_units import parse_reference

_KNOWLEDGE_KIND = {
    "decision": "decision",
    "finding": "finding",
    "assumption": "assumption",
    "requirement": "requirement",
    "constraint": "constraint",
    "question": "open_question",
    "evidence": "evidence",
}
_REQUIRED_DURABLE_KINDS = {"decision", "requirement", "constraint"}
_ADVISORY_DURABLE_KINDS = {"finding", "assumption", "question"}


def _represented(
    event: dict[str, Any],
    records: list[dict[str, Any]],
    statuses: dict[str, str],
    lifecycle: dict[str, str],
) -> bool:
    target_kind = _KNOWLEDGE_KIND.get(str(event.get("kind") or ""))
    subject = str(event.get("subject") or "").strip()
    if not target_kind or not subject:
        return False
    for record in records:
        if record.get("kind") != target_kind:
            continue
        if str(record.get("subject") or "") != subject:
            continue
        if str(record.get("statement") or "") != str(event.get("text") or ""):
            continue
        record_id = str(record.get("id") or "")
        # Supersession retires the content, not its durable representation.
        # Follow only explicit same-kind/subject relations to an accepted
        # active successor; never resurrect a represented historical event.
        if lifecycle.get(record_id) == "superseded":
            pending = [record_id]
            visited: set[str] = set()
            while pending:
                previous = pending.pop()
                if previous in visited:
                    continue
                visited.add(previous)
                for successor in records:
                    if previous not in successor.get("supersedes", []):
                        continue
                    if successor.get("kind") != target_kind or successor.get("subject") != subject:
                        continue
                    successor_id = str(successor.get("id") or "")
                    successor_lifecycle = lifecycle.get(successor_id, "active")
                    successor_status = statuses.get(successor_id, str(successor.get("status") or ""))
                    if successor_lifecycle == "active" and successor_status in {"active", "open", "confirmed"}:
                        return True
                    # Explicitly rejected/historical records are not a bridge.
                    if successor_lifecycle == "superseded" and successor_status in {
                        "active", "open", "confirmed", "superseded"
                    }:
                        pending.append(successor_id)
        if lifecycle.get(record_id, "active") != "active":
            continue
        if statuses.get(record_id, str(record.get("status") or "")) in {
            "active", "open", "confirmed"
        }:
            return True
    return False



def _representation_target(event, record, statuses, lifecycle) -> bool:
    return bool(event and record and event.get("subject")
                and _KNOWLEDGE_KIND.get(event.get("kind")) == record["kind"]
                and event["subject"] == record["subject"]
                and lifecycle.get(record["id"]) == "active"
                and statuses.get(record["id"]) in {"active", "open", "confirmed"})


def _representation_state(events, records, statuses, lifecycle):
    by_event = {e["id"]: e for e in events}
    by_record = {r["id"]: r for r in records}
    valid, stale = {}, []
    for link in events:
        if link["kind"] != "knowledge-representation":
            continue
        meta = link.get("metadata") or {}
        event_id = meta.get("eventId") if isinstance(meta, dict) else None
        event_id = event_id if isinstance(event_id, str) else None
        event = by_event.get(event_id)
        ref = meta.get("knowledgeRef") if isinstance(meta, dict) else None
        try:
            kind, ids, digest = parse_reference(ref)
            record = by_record.get(ids[0]) if kind == "knowledge" else None
            if (not _representation_target(event, record, statuses, lifecycle)
                    or not digest or fingerprint(record) != digest
                    or meta.get("eventDigest") != fingerprint(event)
                    or event["seq"] >= link["seq"]
                    or meta.get("provenance") != "agent-attestation"):
                raise ValueError("representation revision or applicability changed")
        except (ValueError, TypeError, KeyError) as exc:
            stale.append({"eventId": event_id, "linkId": link["id"], "knowledgeRef": ref,
                          "code": "STALE_REPRESENTATION", "message": str(exc)})
            continue
        valid[event_id] = ref
    return valid, [item for item in stale if item["eventId"] not in valid]


def attest_representations(root: Path, pairs: list[str]) -> list[dict[str, Any]]:
    """Optional checkpoint attestation, bound to immutable journal event and knowledge revision."""
    state = load_task_state(root)
    if not state or state.get("status") != "active":
        raise TaskStateError("representation attestation requires an active task")
    if not 1 <= len(pairs) <= 32:
        raise TaskStateError("provide 1..32 representation pairs")
    task_id = state["taskId"]
    events = events_for_task(root, task_id)
    records = project_records(root)
    statuses, lifecycle = effective_statuses(records), effective_lifecycle_statuses(records)
    existing, _ = _representation_state(events, records, statuses, lifecycle)
    by_event = {e["id"]: e for e in events}
    by_record = {r["id"]: r for r in records}
    planned = []
    for pair in pairs:
        event_id, sep, ref = pair.partition("=")
        event = by_event.get(event_id)
        try:
            if not sep:
                raise ValueError("expected EVENT_ID=knowledge:<id>@<digest>")
            from .short_refs import resolve
            ref = resolve(root, ref)
            kind, ids, digest = parse_reference(ref)
            record = by_record.get(ids[0]) if kind == "knowledge" else None
            if (not _representation_target(event, record, statuses, lifecycle)
                    or not digest or digest != fingerprint(record)):
                raise ValueError("require current exact active knowledge with matching event kind and subject")
        except (ValueError, TypeError) as exc:
            raise TaskStateError(f"invalid representation {pair}: {exc}") from exc
        if existing.get(event_id) == ref:
            continue
        planned.append({"kind": "knowledge-representation", "text": "Agent attests durable representation",
                        "subject": event["subject"], "metadata": {"eventId": event_id,
                        "eventDigest": fingerprint(event), "knowledgeRef": ref,
                        "provenance": "agent-attestation"}})
        existing[event_id] = ref
    return append_events(root, task_id=task_id, events=planned, created_at_utc=utc_now())


def semantic_checkpoint(root: Path) -> dict[str, Any]:
    state = load_task_state(root)
    if state is None:
        raise TaskStateError("no task state exists; use work start first")
    task_id = str(state.get("taskId") or "")
    try:
        events = events_for_task(root, task_id)
    except SemanticJournalError as exc:
        raise TaskStateError(str(exc)) from exc
    try:
        records = project_records(root)
    except KnowledgeError as exc:
        raise TaskStateError(str(exc)) from exc
    statuses = effective_statuses(records)
    lifecycle = effective_lifecycle_statuses(records)
    representations, stale_representations = _representation_state(events, records, statuses, lifecycle)
    stale_ids = {row["eventId"] for row in stale_representations if isinstance(row["eventId"], str)}
    by_kind: dict[str, int] = {}
    required: list[dict[str, Any]] = []
    advisory: list[dict[str, Any]] = []
    session_only: list[dict[str, Any]] = []
    for event in events:
        kind = str(event.get("kind") or "")
        by_kind[kind] = by_kind.get(kind, 0) + 1
        subject = str(event.get("subject") or "").strip()
        if kind not in _KNOWLEDGE_KIND:
            continue
        if not subject or kind not in (_REQUIRED_DURABLE_KINDS | _ADVISORY_DURABLE_KINDS):
            session_only.append({
                "eventId": event.get("id"),
                "kind": kind,
                "subject": subject or None,
                "text": event.get("text"),
            })
            continue
        if event["id"] in representations or _represented(event, records, statuses, lifecycle):
            continue
        candidate = {
            "eventId": event.get("id"),
            "kind": kind,
            "subject": subject,
            "text": event.get("text"),
        }
        if event["id"] in stale_ids:
            candidate["representationReview"] = "stale attestation; re-attest current revision or resolve the event explicitly"
        if kind in _REQUIRED_DURABLE_KINDS:
            required.append(candidate)
        else:
            advisory.append(candidate)
    return {
        "format": "agent-devtools-semantic-checkpoint",
        **({"knowledgeDiagnostics": [{"code": "CAPTURE_GAP", "required": len(required), "advisory": len(advisory),
             "basis": "known subject-bearing journal events without durable representation"}]} if required else {}),
        "formatVersion": 1,
        **({"representations": representations, "representationDiagnostics": stale_representations}
           if representations or stale_representations else {}),
        "taskId": task_id,
        "events": len(events),
        "byKind": dict(sorted(by_kind.items())),
        "requiredPromotions": required,
        "advisoryCandidates": advisory,
        "sessionOnlyEvents": session_only,
        "possibleStaleCognition": possible_stale_cognition(events),
        "clean": not required,
        "policy": {
            "required": "subject-bearing decisions, requirements and constraints must have durable representation",
            "advisory": "subject-bearing findings, assumptions and questions are review candidates only",
            "subjectless": "session-local cognition does not create promotion bureaucracy",
            "stale": "same/refined subject with different task-local assumption/question text is a review warning only; never auto-delete or supersede",
        },
    }


def require_semantic_closeout(root: Path) -> dict[str, Any]:
    report = semantic_checkpoint(root)
    if report["requiredPromotions"]:
        missing = ", ".join(
            f"{item['kind']}:{item['subject']}" for item in report["requiredPromotions"][:5]
        )
        raise TaskStateError(
            "cannot complete work before semantic closeout; durable representation is missing for " + missing
        )
    return report
