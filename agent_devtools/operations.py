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
    result = _pick(payload, "status taskId nextAction instructionCues cueReview opportunities maidenFindings maidenUnread runtimeOffer userDecision")
    if name == "task_begin":
        entry = payload["entry"]
        from .work.agent_context_view import render_item
        result.update(_pick(entry, "action alignmentReady handoff"))
        result["task"] = _task(entry["task"])
        context = payload.get("contextProjection") or {}
        result["context"] = _pick(context, "knowledgeDiagnostics runtimeWarnings omitted")
        if embeddings := (context.get("retrievalDiagnostics") or {}).get("embeddings"):
            result["context"]["embeddings"] = _pick(embeddings, "status reason queryRoute cached records refresh")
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
        from .core.result_view import check_result
        view = check_result(payload)
        result.update(_pick(payload, "runDirectory resumable currentStage diagnostics message"))
        result["selection"] = _pick(payload.get("selection", {}), "profile fallbackFull fallbackReasons")
        result["checks"] = view["checks"]
    elif name == "task_complete":
        result.update(_pick(payload, "verificationAction verificationPerformed verificationReason completionReview "
                                     "knowledgeReviewObservation retrievalReview configurationReview"))
        result.update(_pick(payload["task"], "taskId status blockers"))
        decision = payload["task"].get("completionVerification") or {}
        result["verification"] = _pick(decision, "action reason sourceReport coveredSuites executedSuites reusedSuites")
        result["promotedCount"] = len(payload.get("semanticPromotions") or [])
        result["knowledgeValid"] = payload["knowledgeValidation"].get("ok")
        result["guidance"] = _pick(payload.get("guidance", {}), "hints diagnostics omitted")
        maintenance = payload.get("knowledgeMaintenance", {})
        result["maintenance"] = _pick(maintenance, "status candidateCount omitted reason")
        result["maintenance"]["examples"] = [c["knowledgeId"] for c in maintenance.get("candidates", [])[:4]]
    elif name == "task_report":
        result.update(_pick(payload, "goal summary blockers openQuestions decisions constraints requirements definitionOfDone evidence nextAction completionReview retrievalReview evidenceReview"))
        result["verification"] = _pick(payload.get("completionVerification") or {}, "action reason sourceReport coveredSuites executedSuites reusedSuites")
        verification = payload.get("verification") or {}
        result["verification"].update(_pick(verification, "running count"))
        if verification.get("latest"):
            result["verification"]["latest"] = _pick(verification["latest"], "status label completedAtUtc")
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


INSPECTION = frozenset({"context_expand", "context_query", "source_symbols", "source_read",
                        "maiden_status", "maiden_suggestions"})


def catalog(*, inspect=False):
    from .work.cli import _COGNITION_BATCH_KINDS
    text = {"type": "string", "minLength": 1}
    flag = {"type": "boolean"}
    event = _object(("kind", "text"), kind=_enum(*sorted(_COGNITION_BATCH_KINDS)), text=text, subject=text)
    definitions = {
        "context_query": ("Search the local index for code, documentation and knowledge. No remote inference.",
                          _object(("query",), query=text)),
        "source_symbols": ("List indexed symbols in one project-relative file.", _object(("path",), path=text)),
        "source_read": ("Read exact indexed source. Supply references or one knowledge ID, never both. 64 KiB total.",
                        _object(references={**_array(text, 1), "maxItems":64}, knowledge=text)),
        "maiden_status": ("Inspect local MAIDEN coverage, worker, diagnostics and recorded counters.", _object()),
        "maiden_suggestions": ("List open MAIDEN findings, or inspect one current M-ID. Model reasons are untrusted.",
                               _object(id=text)),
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
            for name, (desc, schema) in definitions.items() if not inspect or name in INSPECTION}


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


def invoke(root, name, args, parser, *, inspect=False):
    """Use native argument defaults and gates. Never dispatch caller-supplied argv."""
    from contextlib import redirect_stderr, redirect_stdout
    from io import StringIO
    from .cli import dispatch
    from .project import discover_project_root

    tools = catalog(inspect=inspect)
    if not isinstance(name, str) or name not in tools:
        raise ValueError("Unknown tool")
    _validate(args, tools[name]["inputSchema"])
    if discover_project_root() != root:
        raise ValueError("Project root changed. Restart the adapter.")
    if name in ("maiden_status", "maiden_suggestions"):
        from .core import maiden_findings, maiden_insights
        if name == "maiden_status":
            return 0, maiden_insights.snapshot(root)
        rows = maiden_findings.select(root, args.get("id"))
        return 0, {"items": [{k:v for k,v in row.items() if k not in ("key","reviewNote")} for row in rows]}
    if name == "source_read" and ("references" in args) == ("knowledge" in args):
        raise ValueError("Provide either references or knowledge")
    commands = {"task_begin": ["begin"], "task_status": ["work", "status"],
                "context_expand": ["context", "expand"], "cue_scan": ["cue", "scan"],
                "cognition_record": ["cognition", "batch", "--stdin"], "check_run": ["check", "run", "--profile=affected"],
                "task_complete": ["work", "complete"], "task_report": ["work", "report"]}
    # Keep user strings after the option terminator or bind them to a named option.
    if name == "context_query":
        argv = ["context", "query", "--json", "--budget=1400", "--", args["query"]]
    elif name == "source_symbols":
        argv = ["context", "symbols", "--json", "--", args["path"]]
    elif name == "source_read":
        argv = ["context", "read", "--json"]
        if "knowledge" in args:
            argv.append("--knowledge=" + args["knowledge"])
        else:
            argv.extend(["--", *args["references"]])
    else:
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
        if name in commands and parsed.operation != name:
            raise RuntimeError("Operation routing mismatch")
        if "events" in args:
            parsed.batch_json = json.dumps(args["events"], ensure_ascii=False)
        parsed.inspection_only = inspect
        parsed.operation_sink = results.append
        code = dispatch(parsed, argv, parser)
    if results:
        return code, results[0]
    return code or 2, {"status": "blocked", "diagnostic": diagnostics.getvalue().strip()[:4096]}
