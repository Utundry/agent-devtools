"""Opt-in, provider-neutral host context replacement (CS8.6–CS8.7).

The host owns the transcript, trusted instructions and model transport. This
reference adapter manages a *local* complete request, not the context window of
an opaque provider conversation. No API credentials, network or new store.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any, Callable, Iterable
from uuid import uuid4

from .projection_delta import fingerprint
from .state import load_task_state
from .task_history import valid_id
from . import agent_events

PLAN_FORMAT = "agent-devtools-host-context-plan"
INPUT_FORMAT = "agent-devtools-stateless-model-input"
RECEIPT_FORMAT = "agent-devtools-host-context-receipt"
DEFAULT_REQUEST_BYTES = 256 * 1024
MAX_REQUEST_BYTES = 2 * 1024 * 1024


class HostContextError(RuntimeError):
    pass


def _bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _message(value: Any, expected_role: str) -> dict[str, str]:
    if (not isinstance(value, dict) or set(value) != {"role", "content"}
            or value.get("role") != expected_role or not isinstance(value.get("content"), str)
            or not value["content"].strip()):
        raise HostContextError("reference host supports alternating nonempty text user/assistant messages only")
    try:
        value["content"].encode("utf-8")
    except UnicodeError as exc:
        raise HostContextError("invalid transcript text encoding") from exc
    return dict(value)


def _action_intent(scopes: Iterable[str], paths: Iterable[str]) -> dict[str, list[str]]:
    """Explicit prospective targets, not a classifier of the user's language."""
    def normalize(values: Iterable[str], *, paths: bool) -> list[str]:
        if isinstance(values, (str, bytes, dict)):
            raise HostContextError("action targets must be sequences of strings")
        result = []
        try:
            for i, raw in enumerate(values):
                if i >= 64 or not isinstance(raw, str) or not raw.strip() or len(raw) > 512:
                    raise HostContextError("provide at most 64 nonempty action targets per kind (512 characters each)")
                value = raw.strip().replace("\\", "/")
                if (paths and (value.startswith("/") or ":" in value or any(c in value for c in "*?["))
                        or any(part in {"", ".", ".."} for part in value.split("/"))
                        or any(ord(c) < 32 or ord(c) == 127 for c in value)):
                    raise HostContextError("invalid prospective scope or project-relative path")
                value.encode("utf-8")
                if value not in result:
                    result.append(value)
        except (TypeError, UnicodeError) as exc:
            raise HostContextError("invalid prospective action targets") from exc
        return sorted(result)
    return {"scopes": normalize(scopes, paths=False), "paths": normalize(paths, paths=True)}


def _project(root: Path, *, budget: int, protected_budget: int,
             action_intent: dict[str, list[str]] | None = None) -> tuple[dict[str, Any], str]:
    """Use the canonical layered producer, never accept an arbitrary user-supplied preview."""
    from .context_projection import prepare_context
    try:
        before = load_task_state(root)
        if not before or not valid_id(before.get("taskId")):
            raise HostContextError("a valid current task is required")
        digest = fingerprint(before)
        prospective = ({"scope": action_intent["scopes"], "paths": action_intent["paths"]}
                       if action_intent else {})
        report = prepare_context(root, budget=budget, sanitation={
            "include_preview": True, "residency_root": root, "layered": True,
            "protected_budget": protected_budget,
        }, **prospective)
        after = load_task_state(root)
        if fingerprint(after) != digest:
            raise HostContextError("task changed while preparing working set")
        if not isinstance(report, dict):
            raise HostContextError("invalid layered projection response")
        preview = report.get("preview")
        if (report.get("status") != "ok" or report.get("changesHostContext") is not False
                or report.get("counts", {}).get("unaccountedLosses") != 0
                or report.get("protected", {}).get("overflow") is not False
                or not isinstance(preview, dict)
                or preview.get("format") != "agent-devtools-layered-working-set-preview"
                or preview.get("formatVersion") != 1 or preview.get("taskId") != before["taskId"]
                or "protectedReserve" in preview or "reserveManifest" in preview
                or not isinstance(preview.get("reserveSummary"), dict)):
            raise HostContextError("layered working set unavailable: " + "; ".join(map(str, report.get("errors", []))))
        preview = deepcopy(preview)
        if action_intent:
            preview["actionIntent"] = {**deepcopy(action_intent), "basis": "explicit-prospective-targets-not-completed-changes"}
        return preview, digest
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        raise HostContextError(f"cannot prepare host context: {exc}") from exc


def _make_input(instructions: str, working_set: dict[str, Any], messages: list[dict[str, Any]]) -> dict[str, Any]:
    # Distinct untrusted project data, not a new system/developer instruction.
    # The transport must map it as data, and must not attach old provider history.
    return {"format": INPUT_FORMAT, "formatVersion": 1,
            "instructions": instructions, "contextData": deepcopy(working_set),
            "messages": deepcopy(messages)}


def _acknowledgement(value: Any, digest: str) -> dict[str, Any]:
    """Validate host *attestations*, not provider internals or model understanding."""
    if (not isinstance(value, dict) or value.get("requestFingerprint") != digest
            or value.get("stateless") is not True
            or value.get("mode") not in {"simulated", "host-attested"}):
        raise HostContextError("transport did not acknowledge the exact stateless input")
    mode = value["mode"]
    provider_id = value.get("providerRequestId")
    usage = value.get("usage")
    if mode == "host-attested":
        if not isinstance(provider_id, str) or not provider_id.strip():
            raise HostContextError("host-attested delivery requires a provider request ID")
        if usage is not None and (not isinstance(usage, dict) or not usage
                                  or set(usage) - {"inputTokens", "outputTokens", "cachedInputTokens"}
                                  or any(type(n) is not int or n < 0 for n in usage.values())
                                  or ("cachedInputTokens" in usage and ("inputTokens" not in usage
                                      or usage["cachedInputTokens"] > usage["inputTokens"]))):
            raise HostContextError("invalid host-reported usage")
    elif provider_id is not None or usage is not None:
        raise HostContextError("simulation cannot report provider IDs or actual model usage")
    return {"status": mode, "requestFingerprint": digest,
            "providerRequestId": provider_id, "actualModelUsage": deepcopy(usage),
            "providerContextVerified": False}


class HostContextAdapter:
    """Single-writer reference host. Full history stays separate from active input.

    Text mode is unchanged. Explicit event_mode accepts atomic tool batches in
    a v2 neutral request; the integrating host must support that format.

    Call prepare on a pending user turn; approve the exact plan only after checking
    semantic coverage and registering any scope change. replace rechecks project
    and transcript before replacing its local input and optionally calling a
    stateless transport. No automatic retry on an uncertain delivery.
    """

    def __init__(self, root: Path, *, instructions: str, history: Iterable[dict[str, Any]] = (),
                 event_mode: bool = False):
        if not isinstance(instructions, str):
            raise HostContextError("trusted host instructions must be a string")
        try:
            instructions.encode("utf-8")
        except UnicodeError as exc:
            raise HostContextError("invalid host instructions encoding") from exc
        self._root = Path(root).resolve()
        self._instructions = instructions
        if type(event_mode) is not bool:
            raise HostContextError("event_mode must be boolean")
        self._event_mode = event_mode
        if event_mode:
            try:
                self._history = [agent_events.normalize_event(row) for row in history]
                agent_events.scan_history(self._history)
            except agent_events.AgentEventError as exc:
                raise HostContextError(str(exc)) from exc
        else:
            self._history = [_message(row, "user" if i % 2 == 0 else "assistant") for i, row in enumerate(history)]
        self._active: dict[str, Any] | None = None
        self._action_binding: dict[str, Any] | None = None
        self._session = uuid4().hex
        self._generation = 0
        self._busy = False

    @property
    def history(self) -> list[dict[str, Any]]:
        return deepcopy(self._history)

    @property
    def active_input(self) -> dict[str, Any] | None:
        return deepcopy(self._active)

    def append(self, role: str, content: str) -> None:
        if self._busy:
            raise HostContextError("replacement in progress")
        if self._event_mode:
            self._append_event({"role": role, "content": content})
        else:
            row = _message({"role": role, "content": content}, "user" if len(self._history) % 2 == 0 else "assistant")
            self._history.append(row)
            self._generation += 1

    def _require_event_mode(self) -> None:
        if not self._event_mode:
            raise HostContextError("typed tool events require event_mode=True")

    def _append_event(self, event: dict[str, Any]) -> None:
        self._require_event_mode()
        if self._busy:
            raise HostContextError("replacement in progress")
        try:
            row = agent_events.normalize_event(event)
            agent_events.scan_history([*self._history, row])
        except agent_events.AgentEventError as exc:
            raise HostContextError(str(exc)) from exc
        self._history.append(row)
        self._generation += 1

    def append_tool_calls(self, calls: list[dict[str, Any]]) -> None:
        """Record an assistant batch before dispatch. Does not execute a tool."""
        self._append_event({"role": "assistant", "toolCalls": calls})

    def append_tool_result(self, call_id: str, content: str, *, status: str = "ok") -> None:
        """Record one confirmed terminal result; an uncertain outcome stays pending."""
        self._append_event({"role": "tool", "callId": call_id, "status": status, "content": content})

    def tool_groups(self) -> dict[str, Any]:
        self._require_event_mode()
        return agent_events.describe_groups(self._history)

    def recover_tool_group(self, reference: str, *, max_bytes: int = agent_events.DEFAULT_RECOVERY_BYTES) -> dict[str, Any]:
        self._require_event_mode()
        try:
            return agent_events.recover_group(self._history, reference, max_bytes=max_bytes)
        except agent_events.AgentEventError as exc:
            raise HostContextError(str(exc)) from exc

    def prepare(self, *, keep_from: int = 0, budget: int = 1400,
                protected_budget: int = 4000, max_request_bytes: int = DEFAULT_REQUEST_BYTES,
                action_scopes: Iterable[str] = (), action_paths: Iterable[str] = (),
                tool_summaries: Iterable[dict[str, Any]] = ()) -> dict[str, Any]:
        if self._busy:
            raise HostContextError("replacement in progress")
        intent = _action_intent(action_scopes, action_paths)
        try:
            summaries = agent_events.normalize_summaries(tool_summaries)
        except agent_events.AgentEventError as exc:
            raise HostContextError(str(exc)) from exc
        extra = {"tool_summaries": summaries} if summaries else {}
        return self._prepare(keep_from=keep_from, budget=budget, protected_budget=protected_budget,
                             max_request_bytes=max_request_bytes,
                             action_intent=intent if intent["scopes"] or intent["paths"] else None, **extra)

    def _prepare(self, *, keep_from: int, budget: int, protected_budget: int, max_request_bytes: int,
                 action_intent: dict[str, list[str]] | None = None,
                 tool_summaries: list[dict[str, str]] | None = None) -> dict[str, Any]:
        if self._event_mode:
            try:
                summaries = agent_events.normalize_summaries(tool_summaries if tool_summaries is not None else ())
                if tool_summaries is not None and (not summaries or summaries != tool_summaries):
                    raise agent_events.AgentEventError("invalid canonical tool summaries")
                messages = agent_events.project_events(self._history, keep_from=keep_from, summaries=summaries)
            except agent_events.AgentEventError as exc:
                raise HostContextError(str(exc)) from exc
        else:
            if tool_summaries is not None:
                raise HostContextError("tool summaries require event_mode=True")
            if not self._history or self._history[-1]["role"] != "user":
                raise HostContextError("prepare requires a pending user turn")
            if type(keep_from) is not int or not 0 <= keep_from < len(self._history) or keep_from % 2:
                raise HostContextError("retain a suffix beginning at a user turn, including the latest user request")
            messages = self._history[keep_from:]
        if any(type(n) is not int or n < 128 for n in (budget, protected_budget)):
            raise HostContextError("projection budgets must be integers >= 128")
        if type(max_request_bytes) is not int or not 1024 <= max_request_bytes <= MAX_REQUEST_BYTES:
            raise HostContextError("request byte budget must be 1024..2097152")
        if action_intent is not None:
            if (not isinstance(action_intent, dict) or set(action_intent) != {"scopes", "paths"}
                    or _action_intent(action_intent["scopes"], action_intent["paths"]) != action_intent
                    or not (action_intent["scopes"] or action_intent["paths"])):
                raise HostContextError("invalid prospective action intent")
        prospective = {"action_intent": action_intent} if action_intent is not None else {}
        working_set, task_digest = _project(self._root, budget=budget, protected_budget=protected_budget, **prospective)
        request = _make_input(self._instructions, working_set, messages)
        if self._event_mode:
            # A v1 text transport must never silently receive typed tool events.
            request["formatVersion"] = 2
        size = len(_bytes(request))
        if size > max_request_bytes:
            raise HostContextError("new input exceeds byte budget; no truncation or replacement")
        full = {**request, "messages": self._history}
        full_size = len(_bytes(full))
        plan = {"format": PLAN_FORMAT, "formatVersion": 1, "status": "prepared",
                "sessionId": self._session, "generation": self._generation,
                "taskId": working_set["taskId"], "taskFingerprint": task_digest,
                "workingSetFingerprint": fingerprint(working_set),
                "historyFingerprint": fingerprint(self._history),
                "excludedPrefixFingerprint": fingerprint(self._history[:keep_from]),
                "excludedMessages": keep_from, "retainedMessages": len(self._history) - keep_from,
                "previousInputFingerprint": fingerprint(self._active) if self._active is not None else None,
                "requestFingerprint": fingerprint(request),
                "parameters": {"keep_from": keep_from, "budget": budget, "protected_budget": protected_budget,
                               "max_request_bytes": max_request_bytes, **prospective,
                               **({"tool_summaries": tool_summaries} if tool_summaries is not None else {})},
                "volumes": {"fullTranscriptInputBytes": full_size, "candidateInputBytes": size,
                            "utf8BytesSaved": full_size - size, "basis": "canonical-neutral-json-not-model-tokens"},
                "changesHostContext": False, "actualModelUsage": None, "request": request}
        if self._event_mode:
            summary_count = len(tool_summaries or [])
            plan["eventProjection"] = {"summarizedGroups": summary_count,
                                       "summarizedOriginalEvents": len(self._history) - keep_from - len(messages) + summary_count,
                                       "projectedEvents": len(messages),
                                       "recovery": "host-transcript"}
        return {**plan, "planFingerprint": fingerprint(plan)}

    def replace(self, plan: dict[str, Any], *, approval: dict[str, Any],
                transport: Callable[[dict[str, Any]], dict[str, Any]] | None = None) -> dict[str, Any]:
        """Commit a freshly revalidated local input; optional transport receives only it.

        Approval is an explicit host/agent attestation, not a semantic oracle.
        An exception before replacement leaves the old input untouched. Transport
        failure after replacement is uncertain, not a rollback or a retry signal.
        """
        if self._busy:
            raise HostContextError("replacement in progress")
        self._busy = True
        try:
            if (not isinstance(plan, dict) or plan.get("format") != PLAN_FORMAT
                    or type(plan.get("formatVersion")) is not int or plan["formatVersion"] != 1):
                raise HostContextError("invalid host context plan")
            try:
                if fingerprint({k: v for k, v in plan.items() if k != "planFingerprint"}) != plan.get("planFingerprint"):
                    raise HostContextError("host context plan fingerprint mismatch")
            except (ValueError, TypeError) as exc:
                raise HostContextError("invalid host context plan content") from exc
            if plan.get("sessionId") != self._session or plan.get("generation") != self._generation:
                raise HostContextError("stale or foreign host context plan; prepare again")
            params = plan.get("parameters")
            required = {"keep_from", "budget", "protected_budget", "max_request_bytes"}
            if not isinstance(params, dict) or not required <= set(params) <= required | {"action_intent", "tool_summaries"}:
                raise HostContextError("invalid plan parameters")
            reason = approval.get("reason") if isinstance(approval, dict) else None
            if (not isinstance(approval, dict) or approval.get("planFingerprint") != plan.get("planFingerprint")
                    or approval.get("scopeCurrent") is not True or approval.get("historyRetained") is not True
                    or not isinstance(reason, str) or not reason.strip() or len(reason) > 1024):
                raise HostContextError("exact plan approval, current scope and retained-history attestation required")
            fresh = self._prepare(**params)
            if fresh["planFingerprint"] != plan["planFingerprint"]:
                raise HostContextError("stale or modified host context plan; prepare again")
            if transport is not None and not callable(transport):
                raise HostContextError("transport must be callable")
            self._active = deepcopy(fresh["request"])
            self._generation += 1
            self._action_binding = None
            digest = fresh["requestFingerprint"]
            delivery = {"status": "not-attempted", "actualModelUsage": None, "providerContextVerified": False}
            if transport is not None:
                try:
                    sent = deepcopy(self._active)
                    ack = transport(sent)
                    if fingerprint(sent) != digest:
                        raise HostContextError("transport mutated the input envelope")
                    delivery = _acknowledgement(ack, digest)
                except Exception as exc:
                    # No raw transport error text: it can contain credentials or transcript.
                    delivery = {"status": "unknown", "errorType": type(exc).__name__,
                                "actualModelUsage": None, "providerContextVerified": False}
            if params.get("action_intent") is not None:
                self._action_binding = {"generation": self._generation, "taskFingerprint": fresh["taskFingerprint"],
                                        "workingSetFingerprint": fresh["workingSetFingerprint"],
                                        "requestFingerprint": digest, "parameters": deepcopy(params),
                                        "delivery": delivery["status"]}
            return {"format": RECEIPT_FORMAT, "formatVersion": 1, "status": "local-input-replaced",
                    "sessionId": self._session, "generation": self._generation,
                    "planFingerprint": fresh["planFingerprint"], "requestFingerprint": digest,
                    "workingSetFingerprint": fresh["workingSetFingerprint"],
                    "previousInputFingerprint": fresh["previousInputFingerprint"],
                    "replacementKind": ("initial" if fresh["previousInputFingerprint"] is None
                                        else "identical" if fresh["previousInputFingerprint"] == digest else "changed"),
                    "historyFingerprint": fresh["historyFingerprint"],
                    "excludedMessages": fresh["excludedMessages"], "retainedMessages": fresh["retainedMessages"],
                    "approval": {"scopeCurrent": True, "historyRetained": True, "reason": reason},
                    "volumes": fresh["volumes"], "delivery": delivery,
                    **({"eventProjection": fresh["eventProjection"]} if self._event_mode else {}),
                    "hostReplacementBasis": "reference-adapter-local-complete-input-not-provider-context"}
        finally:
            self._busy = False

    def assert_action_context(self, *, action_scopes: Iterable[str] = (),
                              action_paths: Iterable[str] = ()) -> dict[str, Any]:
        """Opt-in boundary check before dispatch in the reference managed host.

        Not a filesystem lock or an authorization to modify files. A caller must
        serialize project/host mutations and dispatch; opaque tools are not gated.
        Simulation is distinguished from host-attested delivery in the receipt.
        """
        if self._busy:
            raise HostContextError("replacement in progress")
        intent = _action_intent(action_scopes, action_paths)
        binding = self._action_binding
        if (binding is None or self._active is None or binding["generation"] != self._generation
                or binding["parameters"]["action_intent"] != intent
                or binding["requestFingerprint"] != fingerprint(self._active)):
            raise HostContextError("no matching current action context; prepare and deliver the prospective working set")
        if binding["delivery"] not in {"simulated", "host-attested"}:
            raise HostContextError("prospective context delivery is not acknowledged")
        params = binding["parameters"]
        working_set, digest = _project(self._root, budget=params["budget"], protected_budget=params["protected_budget"],
                                       action_intent=intent)
        if digest != binding["taskFingerprint"] or fingerprint(working_set) != binding["workingSetFingerprint"]:
            raise HostContextError("prospective action context is stale; prepare and deliver again before dispatch")
        return {"status": "fresh-local-input", "actionIntent": intent,
                "requestFingerprint": binding["requestFingerprint"], "deliveryStatus": binding["delivery"],
                "providerContextVerified": False, "basis": "observed-projection-freshness-not-action-authorization"}
