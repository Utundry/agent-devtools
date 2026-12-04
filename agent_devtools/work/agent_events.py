"""Provider-neutral typed history for the opt-in reference host.

A tool batch is one assistant call event followed by exactly one terminal result
per call ID. The host retains the complete transcript; summaries are projections,
not events in that transcript. No tool execution, persistence or provider mapping.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
import math
from typing import Any, Iterable

from .projection_delta import fingerprint
from .task_history import valid_digest, valid_id

GROUP_FORMAT = "agent-devtools-tool-group"
MAX_CALLS = 32
MAX_SUMMARIES = 32
DEFAULT_RECOVERY_BYTES = 256 * 1024
MAX_RECOVERY_BYTES = 8 * 1024 * 1024


class AgentEventError(ValueError):
    pass


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _json_value(value: Any, depth: int = 0) -> None:
    # Reject Python-only structures, ambiguous dictionary keys and nonfinite
    # numbers before canonical hashing. A depth bound also rejects cycles.
    if depth > 64:
        raise AgentEventError("tool arguments exceed JSON nesting limit")
    if type(value) is dict:
        for key, child in value.items():
            if type(key) is not str:
                raise AgentEventError("tool argument keys must be strings")
            key.encode("utf-8")
            _json_value(child, depth + 1)
    elif type(value) is list:
        for child in value:
            _json_value(child, depth + 1)
    elif type(value) is str:
        value.encode("utf-8")
    elif value is None or type(value) in {int, bool}:
        pass
    elif type(value) is float and math.isfinite(value):
        pass
    else:
        raise AgentEventError("tool arguments must be finite JSON data")


def normalize_event(value: Any) -> dict[str, Any]:
    """Validate and detach an incoming neutral event, never accept a summary as history."""
    try:
        if not isinstance(value, dict):
            raise AgentEventError("typed event must be an object")
        role = value.get("role")
        if role in ("user", "assistant") and set(value) == {"role", "content"}:
            if not isinstance(value["content"], str) or not value["content"].strip():
                raise AgentEventError("text event must be nonempty")
        elif role == "assistant" and set(value) == {"role", "toolCalls"}:
            calls = value["toolCalls"]
            if not isinstance(calls, list) or not 1 <= len(calls) <= MAX_CALLS:
                raise AgentEventError("tool batch must contain 1..32 calls")
            ids = set()
            for call in calls:
                if (not isinstance(call, dict) or set(call) != {"id", "name", "arguments"}
                        or not valid_id(call.get("id")) or not valid_id(call.get("name"))
                        or not isinstance(call.get("arguments"), dict) or call["id"] in ids):
                    raise AgentEventError("invalid or duplicate tool call identity/arguments")
                _json_value(call["arguments"])
                ids.add(call["id"])
        elif role == "tool" and set(value) == {"role", "callId", "status", "content"}:
            if (not valid_id(value.get("callId")) or value.get("status") not in ("ok", "error", "cancelled")
                    or not isinstance(value.get("content"), str)):
                raise AgentEventError("tool result requires a call ID, text and confirmed terminal status")
        else:
            raise AgentEventError("unsupported typed history event")
        _json_bytes(value)
        return deepcopy(value)
    except (UnicodeError, TypeError, OverflowError, RecursionError, ValueError) as exc:
        raise AgentEventError(str(exc)) from exc


@dataclass(frozen=True)
class ToolGroup:
    start: int
    end: int  # exclusive; set only for a complete group
    ident: str


@dataclass(frozen=True)
class TranscriptState:
    next_kind: str
    groups: tuple[ToolGroup, ...]
    pending: tuple[str, ...]


def scan_history(events: list[dict[str, Any]]) -> TranscriptState:
    """Check sequencing of normalized events; tolerate a pending group at EOF.

    Call IDs are unique for the whole transcript, not merely the current turn.
    Parallel calls may complete in any order; each has exactly one result.
    """
    next_kind = "user"
    seen: set[str] = set()
    pending: set[str] = set()
    groups = []
    start = 0
    ident = ""
    for i, row in enumerate(events):
        role = row["role"]
        if role == "user" and next_kind == "user":
            next_kind = "assistant"
        elif role == "assistant" and next_kind == "assistant":
            if "toolCalls" not in row:
                next_kind = "user"
            else:
                ids = {call["id"] for call in row["toolCalls"]}
                if ids & seen:
                    raise AgentEventError("tool call IDs cannot be reused in a transcript")
                seen.update(ids)
                pending = ids
                start = i
                ident = row["toolCalls"][0]["id"]
                next_kind = "tool"
        elif role == "tool" and next_kind == "tool" and row["callId"] in pending:
            pending.remove(row["callId"])
            if not pending:
                groups.append(ToolGroup(start, i + 1, ident))
                next_kind = "assistant"
        else:
            raise AgentEventError("out-of-order event, unmatched or duplicate result, or pending tool operation")
    return TranscriptState(next_kind, tuple(groups), tuple(sorted(pending)))


def group_content(events: list[dict[str, Any]], group: ToolGroup) -> dict[str, Any]:
    return {"format": GROUP_FORMAT, "formatVersion": 1,
            "events": events[group.start:group.end]}


def group_reference(events: list[dict[str, Any]], group: ToolGroup) -> str:
    return f"tool-group:{group.ident}@{fingerprint(group_content(events, group))}"


def parse_group_reference(ref: Any) -> tuple[str, str]:
    if not isinstance(ref, str) or not ref.startswith("tool-group:") or len(ref) > 210:
        raise AgentEventError("require an exact tool-group:<first-call-id>@SHA256 reference")
    ident, sep, digest = ref[11:].partition("@")
    if not sep or not valid_id(ident) or not valid_digest(digest):
        raise AgentEventError("require an exact tool-group:<first-call-id>@SHA256 reference")
    return ident, digest


def describe_groups(events: list[dict[str, Any]]) -> dict[str, Any]:
    state = scan_history(events)
    return {"groups": [{"reference": group_reference(events, g), "start": g.start, "end": g.end,
                        "bytes": len(_json_bytes(group_content(events, g))), "recovery": "host-transcript"}
                       for g in state.groups], "pendingCallIds": list(state.pending)}


def _recovery_payload(events: list[dict[str, Any]], group: ToolGroup, reference: str) -> dict[str, Any]:
    return {"status": "ok", "reference": reference, "recovery": "host-transcript",
            "content": group_content(events, group)}


def recover_group(events: list[dict[str, Any]], reference: str, *, max_bytes: int = DEFAULT_RECOVERY_BYTES) -> dict[str, Any]:
    ident, _ = parse_group_reference(reference)
    if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_RECOVERY_BYTES:
        raise AgentEventError("invalid tool-group recovery byte budget (1..8388608)")
    for group in scan_history(events).groups:
        if group.ident == ident:
            if group_reference(events, group) != reference:
                raise AgentEventError("tool-group revision mismatch")
            payload = _recovery_payload(events, group, reference)
            if len(_json_bytes(payload)) > max_bytes:
                raise AgentEventError("tool-group recovery exceeds byte budget; no truncation")
            return deepcopy(payload)
    raise AgentEventError("complete tool group unavailable in this transcript")


def normalize_summaries(values: Iterable[dict[str, Any]]) -> list[dict[str, str]]:
    if isinstance(values, (dict, str, bytes)):
        raise AgentEventError("tool summaries must be a sequence")
    rows = {}
    try:
        for i, value in enumerate(values):
            if (i >= MAX_SUMMARIES or not isinstance(value, dict) or set(value) != {"reference", "summary"}
                    or not isinstance(value.get("summary"), str) or not value["summary"].strip()
                    or len(value["summary"]) > 4096):
                raise AgentEventError("provide at most 32 nonempty authored summaries (4096 characters each)")
            ident, _ = parse_group_reference(value["reference"])
            if ident in rows:
                raise AgentEventError("duplicate tool-group summary")
            value["summary"].encode("utf-8")
            rows[ident] = dict(value)
    except (TypeError, UnicodeError) as exc:
        raise AgentEventError("invalid tool summaries") from exc
    return [rows[k] for k in sorted(rows)]


def project_events(events: list[dict[str, Any]], *, keep_from: int,
                   summaries: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Only complete batches may become a data-only summary in the active suffix."""
    state = scan_history(events)
    if state.pending:
        raise AgentEventError("pending tool operation; resolve every result before context replacement")
    if state.next_kind != "assistant":
        raise AgentEventError("prepare requires a pending user turn or completed tool batch awaiting assistant")
    if type(keep_from) is not int or not 0 <= keep_from < len(events) or events[keep_from]["role"] != "user":
        raise AgentEventError("retain a suffix beginning at a user event, including the latest user request")
    requested = {parse_group_reference(row["reference"])[0]: row for row in summaries}
    substitutions = {}
    for group in state.groups:
        row = requested.pop(group.ident, None)
        if row is None:
            continue
        if group.start < keep_from or group_reference(events, group) != row["reference"]:
            raise AgentEventError("tool summary refers to an excluded group or a different revision")
        # Do not advertise a recoverable summary if the exact group cannot fit
        # even the maximum supported recovery response. No hidden chunking.
        if len(_json_bytes(_recovery_payload(events, group, row["reference"]))) > MAX_RECOVERY_BYTES:
            raise AgentEventError("tool group exceeds exact recovery limit; retain or use a host-owned source")
        substitutions[group.start] = (group.end, {"role": "tool-group-summary", "reference": row["reference"],
                                                  "content": row["summary"]})
    if requested:
        raise AgentEventError("summary refers to an unavailable complete tool group")
    projected = []
    index = keep_from
    while index < len(events):
        replacement = substitutions.get(index)
        if replacement is not None:
            index, summary = replacement
            projected.append(summary)
        else:
            projected.append(events[index])
            index += 1
    return projected
