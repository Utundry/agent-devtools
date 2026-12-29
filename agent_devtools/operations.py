"""Shared operation results and opt-in projections. Full CLI diagnostics stay available."""
from __future__ import annotations

import json


def configure_output(parser, name):
    parser.set_defaults(operation=name)
    formats = parser.add_mutually_exclusive_group()
    formats.add_argument("--json", action="store_true", dest="json_output")
    formats.add_argument("--compact", action="store_const", const="compact", dest="json_output",
                         help="compact agent JSON, omitting detailed diagnostics")


def _pick(data, fields):
    return {key: data[key] for key in fields.split() if key in data}


def _task(data):
    hidden = {"readOnlyBoundary", "format", "formatVersion", "startedAtUtc", "lastEnteredAtUtc", "updatedAtUtc"}
    return {key: value for key, value in data.items() if key not in hidden and value not in (None, [], "")}


def compact(name, payload):
    """Project successful results, retaining instructions, blockers and exact expansion handles."""
    if name == "context_expand" and payload.get("format") == "agent-devtools-instruction-batch":
        return {"items": [{"reference": item["reference"], **_pick(item["record"], "level statement")}
                          for item in payload["items"]], "skipped": payload["skipped"]}
    if name in ("cue_scan", "context_expand"):
        return payload
    result = _pick(payload, "status taskId nextAction instructionCues cueReview opportunities")
    if name == "task_begin":
        entry = payload["entry"]
        from .work.agent_context_view import render_item
        result.update(_pick(entry, "action alignmentReady handoff"))
        result["task"] = _task(entry["task"])
        context = payload.get("contextProjection") or {}
        result["context"] = _pick(context, "knowledgeDiagnostics runtimeWarnings omitted")
        for group in ("knowledge", "possiblyRelated", "entryCatalogue"):
            if context.get(group):
                result["context"][group] = [render_item(item, concise_source=True) for item in context[group]]
        result.update(_pick(payload, "recovery recoveredContext undeclaredProjects configurationReview guidance"))
        if not payload.get("knowledge", {}).get("ok", True):
            result["knowledge"] = payload["knowledge"]
    elif name == "task_status":
        result.update(_pick(payload, "profile profileError changedFiles recovery"))
        result["task"] = _task(payload.get("task") or {})
    elif name == "cognition_record":
        result.update(_pick(payload, "count byKind knowledgeWarnings promotion"))
    elif name == "check_run":
        result.update(_pick(payload, "runDirectory resumable currentStage diagnostics"))
        result["selection"] = _pick(payload.get("selection", {}), "profile fallbackFull fallbackReasons")
        result["checks"] = {
            key: _pick(row, "status exitCode diagnostics log declaredEvidenceTypes nestedReuse nestedFallback") |
            {"cache": (row.get("cache") or {}).get("status")}
            for key, row in payload.get("checks", {}).items()}
    elif name == "task_complete":
        result.update(_pick(payload, "verificationAction verificationPerformed verificationReason completionReview "
                                     "knowledgeReviewObservation retrievalReview configurationReview"))
        result.update(_pick(payload["task"], "taskId status blockers"))
        result["promotedCount"] = len(payload.get("semanticPromotions") or [])
        result["knowledgeValid"] = payload["knowledgeValidation"].get("ok")
        result["guidance"] = _pick(payload.get("guidance", {}), "hints diagnostics omitted")
        maintenance = payload.get("knowledgeMaintenance", {})
        result["maintenance"] = _pick(maintenance, "status candidateCount omitted reason")
        result["maintenance"]["examples"] = [c["knowledgeId"] for c in maintenance.get("candidates", [])[:4]]
    elif name == "task_report":
        result.update(_pick(payload, "goal summary blockers openQuestions completionReview retrievalReview evidenceReview"))
        result["verification"] = _pick(payload.get("completionVerification") or {}, "action reason")
    else:
        raise ValueError(f"Unknown operation {name}")
    return result


def emit(args, payload):
    """Native handlers return objects to adapters without parsing terminal output."""
    sink = getattr(args, "operation_sink", None)
    if args.json_output == "compact":
        payload = compact(args.operation, payload)
    if sink is not None:
        sink(payload)
    elif args.json_output == "compact":
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


def _object(required=(), **properties):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def _array(item, minimum=0):
    return {"type": "array", "items": item, "minItems": minimum, "maxItems": 100}


def _enum(*values):
    return {"type": "string", "enum": list(values)}


def catalog():
    from .work.cli import _COGNITION_BATCH_KINDS
    text = {"type": "string", "minLength": 1}
    flag = {"type": "boolean"}
    event = _object(("kind", "text"), kind=_enum(*sorted(_COGNITION_BATCH_KINDS)), text=text, subject=text)
    definitions = {
        "task_begin": ("Begin a local task or omit goal to resume. Follow returned instructions.",
                       _object(goal=text, scope=_array(text), alignmentPending=flag)),
        "task_status": ("Inspect current task and blockers.", _object()),
        "context_expand": ("Read a local knowledge or instruction reference.", _object(("reference",), reference=text)),
        "cue_scan": ("Refresh guidance and optionally inspect static test leads.",
                     _object(goal=text, paths=_array(text), scenarios=flag)),
        "cognition_record": ("Append typed events to the active task once.", _object(("events",), events=_array(event, 1))),
        "check_run": ("Execute configured affected checks. Runs project code.", _object()),
        "task_complete": ("Complete after review. May execute project checks. Use noChange only for unchanged research.",
                          _object(("knowledgeReview", "acceptanceReview", "reviewNote"),
                                  knowledgeReview=_enum("updated", "unchanged", "pending"),
                                  acceptanceReview=_enum("accepted", "pending", "not-applicable"),
                                  reviewNote=text, noChange=flag, usedKnowledge=_array(text))),
        "task_report": ("Summarize verification, acceptance and retrieval observations.", _object()),
    }
    return {name: {"name": name, "description": desc, "inputSchema": schema}
            for name, (desc, schema) in definitions.items()}


def _validate(value, schema, path="arguments"):
    kind = schema["type"]
    if kind == "object":
        if not isinstance(value, dict) or set(value) - schema["properties"].keys():
            raise ValueError(f"{path}: expected an object with declared properties only")
        for key in schema["required"]:
            if key not in value:
                raise ValueError(f"{path}.{key} is required")
        for key, item in value.items():
            _validate(item, schema["properties"][key], f"{path}.{key}")
    elif kind == "array":
        if not isinstance(value, list) or not schema["minItems"] <= len(value) <= schema["maxItems"]:
            raise ValueError(f"{path}: invalid array or length")
        for index, item in enumerate(value):
            _validate(item, schema["items"], f"{path}[{index}]")
    elif kind == "boolean":
        if not isinstance(value, bool):
            raise ValueError(f"{path}: expected boolean")
    elif kind == "string":
        if not isinstance(value, str) or not value.strip() or "\0" in value or ("enum" in schema and value not in schema["enum"]):
            raise ValueError(f"{path}: invalid string or choice")
        value.encode("utf-8")


def invoke(root, name, args, parser):
    """Use native argument defaults and gates. Never dispatch caller-supplied argv."""
    from contextlib import redirect_stderr, redirect_stdout
    from io import StringIO
    from .cli import dispatch
    from .project import discover_project_root

    tools = catalog()
    if not isinstance(name, str) or name not in tools:
        raise ValueError("Unknown tool")
    _validate(args, tools[name]["inputSchema"])
    if discover_project_root() != root:
        raise ValueError("Project root changed. Restart the adapter.")
    commands = {"task_begin": ["begin"], "task_status": ["work", "status"],
                "context_expand": ["context", "expand"], "cue_scan": ["cue", "scan"],
                "cognition_record": ["cognition", "batch", "--stdin"], "check_run": ["check", "run", "--profile=affected"],
                "task_complete": ["work", "complete"], "task_report": ["work", "report"]}
    argv = commands[name] + ["--compact"]
    if name == "context_expand":
        ref = args["reference"]
        if not ref.startswith(("knowledge:", "instruction:", "~K")):
            raise ValueError("Use a local knowledge or instruction reference")
        argv.append(ref)
    for key, option in (("goal", "goal"), ("knowledgeReview", "knowledge-review"),
                        ("acceptanceReview", "acceptance-review"), ("reviewNote", "review-note")):
        if key in args:
            argv.append(f"--{option}={args[key]}")
    for key, option in (("scope", "scope"), ("paths", "path"), ("usedKnowledge", "used-knowledge")):
        argv.extend(f"--{option}={v}" for v in args.get(key, []))
    for key, option in (("alignmentPending", "alignment-pending"), ("noChange", "no-change"), ("scenarios", "scenarios")):
        if args.get(key):
            argv.append("--" + option)
    results = []
    diagnostics = StringIO()
    with redirect_stdout(diagnostics), redirect_stderr(diagnostics):
        parsed = parser.parse_args(argv)
        if parsed.operation != name:
            raise RuntimeError("Operation routing mismatch")
        if "events" in args:
            parsed.batch_json = json.dumps(args["events"], ensure_ascii=False)
        parsed.operation_sink = results.append
        code = dispatch(parsed, argv, parser)
    if results:
        return code, results[0]
    return code or 2, {"status": "blocked", "diagnostic": diagnostics.getvalue().strip()[:4096]}
