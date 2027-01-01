from __future__ import annotations

from agent_devtools.operations import configure_output, emit

import argparse
import json
import sys
import math
from pathlib import Path

from .affected import build_affected_briefing, resolve_changed
from .config import ContextConfigError, load_context_config
from .index import ContextIndexError, ensure_index, index_stats, validate_context
from .search import SearchResult, inspect_identity, query_context
from .semantic_diff import compare_semantic_states
from agent_devtools.work.context_projection import ContextProjectionError, context_stage_choices, current_context, expand_context, prepare_context, why_selected


def configure_source_commands(sub) -> None:
    """Share options and dispatch for direct and context-prefixed commands."""
    symbols = sub.add_parser("symbols", help="list symbols and line ranges in a file",
                             epilog="Example: adt symbols assets/js/warehouse.js")
    symbols.add_argument("path", metavar="PATH")
    read = sub.add_parser("read", help="read code by symbol, exact ID or knowledge link",
                          formatter_class=argparse.RawDescriptionHelpFormatter,
                          epilog="Examples:\n  adt read warehouse.send calculations.saveCalc\n  adt read --knowledge ID")
    read.add_argument("references", nargs="*", metavar="REF")
    read.add_argument("--knowledge", metavar="ID", help="read explicit file#symbol:name links of one active local record")
    read.add_argument("--max-bytes", type=int, default=65536, help="total UTF-8 content budget; never truncate")
    for command in (symbols, read):
        command.add_argument("--config", type=Path, default=None)
        command.add_argument("--json", action="store_true", dest="json_output")
    symbols.set_defaults(command="context", context_command="symbols")
    read.set_defaults(command="context", context_command="read")


def configure_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="context_command", required=True)
    prepare = sub.add_parser("prepare", help="assemble a budgeted stage-aware projection from current task + durable knowledge")
    prepare.add_argument("--task", default=None, help="optional task/query override; defaults to current work goal")
    prepare.add_argument("--stage", choices=context_stage_choices(), default=None)
    prepare.add_argument("--scope", action="append", default=[], help="additional hierarchical scope; repeat as needed")
    prepare.add_argument("--path", action="append", default=[], help="additional relevant project path; repeat as needed")
    prepare.add_argument("--budget", type=int, default=1400, help="approximate token budget for projected durable knowledge")
    prepare.add_argument("--dedup-threshold", type=float, default=0.60)
    prepare.add_argument("--include-historical", action="store_true", help="include non-active lifecycle/semantic knowledge for explicit historical review")
    prepare.add_argument("--json", action="store_true", dest="json_output")
    prepare.add_argument("--delta-from", type=Path, default=None,
                         help="explicit baseline projection JSON; requires --json")
    prepare.add_argument("--since", help="explicit retained Agent View handle")
    prepare.add_argument("--brief", action="store_true", help="knowledge references only, expand before use")
    prepare.add_argument("--details", action="store_true", help="show retrieval diagnostics instead of Agent View")
    sanitize = sub.add_parser("sanitize", help="opt-in shadow analysis or explicit sanitized working-set preview")
    sanitize.add_argument("--budget", type=int, default=1400, help="ordinary knowledge budget")
    sanitize.add_argument("--protected-budget", type=int, default=4000, help="separate protected-context budget")
    sanitize.add_argument("--preview", action="store_true", help="include experimental working set; no host reset")
    sanitize.add_argument("--defer", action="append", default=[], help="explicit exact knowledge:<id>@SHA256 reference; preview only")
    sanitize.add_argument("--residency", action="store_true", help="opt-in retained protected reserve; requires --preview")
    sanitize.add_argument("--layered", action="store_true", help="opt-in L0-L3 preview with compact reserve receipt")
    sanitize.add_argument("--scope", action="append", default=[], help="prospective scope to include before acting")
    sanitize.add_argument("--path", action="append", default=[], help="prospective project-relative path, not a completed change")
    sanitize.add_argument("--reserve-manifest", metavar="SHA256", help="machine-only exact manifest from a layered preview")
    sanitize.add_argument("--json", action="store_true", dest="json_output")
    retain = sub.add_parser("retain", help="retain exact scoped decisions/requirements and attest applicability coverage")
    retain.add_argument("references", nargs="+")
    retain.add_argument("--reason", required=True, help="why declared scopes cover applicability; explicit agent attestation")
    revoke = sub.add_parser("revoke-applicability", help="withdraw a retained revision's scope attestation without deleting it")
    revoke.add_argument("reference")
    revoke.add_argument("--reason", required=True)
    obligations = sub.add_parser("obligations", help="list unresolved archived task boundaries")
    obligations.add_argument("--limit", type=int, default=20)
    obligations.add_argument("--offset", type=int, default=0)
    obligation = sub.add_parser("obligation", help="record an explicit disposition of a whole archived task boundary")
    obligation.add_argument("reference")
    obligation.add_argument("--status", required=True, choices=["open", "blocked", "delegated", "fulfilled", "cancelled", "superseded"])
    obligation.add_argument("--reason", required=True)
    obligation.add_argument("--evidence", action="append", default=[])
    obligation.add_argument("--delegate")
    obligation.add_argument("--successor", help="newer unresolved exact archived task reference")
    obligation.add_argument("--user-approved", action="store_true", help="attest explicit user approval; required for cancellation")
    current = sub.add_parser("current", help="show the structured current-task and operational projection without knowledge retrieval")
    current.add_argument("--stage", choices=context_stage_choices(), default=None)
    current.add_argument("--json", action="store_true", dest="json_output")
    why = sub.add_parser("why", help="explain why one knowledge record was selected by the last context prepare")
    why.add_argument("knowledge_id")
    why.add_argument("--json", action="store_true", dest="json_output")
    why.add_argument("--projection", metavar="ID", help="read retained diagnostic metadata for an earlier projection; no historical content guarantee")
    expand = sub.add_parser("expand", help="expand knowledge:<id>, project or instruction:<name> cues")
    expand.add_argument("reference")
    expand.add_argument("additional", nargs="*", help="additional instruction:NAME references")
    expand.add_argument("--seen", action="append", default=[], metavar="instruction:NAME@SHA256",
                        help="omit an exact instruction revision already read in this context")
    expand.add_argument("--checkout", help="explicit local checkout id from projects list")
    configure_output(expand, "context_expand")
    history = sub.add_parser("task-history", help="list preserved task boundary snapshots")
    history.add_argument("--limit", type=int, default=20)
    history.add_argument("--before", type=int, help="continue listing before this sequence number")
    history.add_argument("--json", action="store_true", dest="json_output")
    unit = sub.add_parser("unit", help="resolve a typed context unit reference; exact revision if supplied")
    unit.add_argument("reference")
    unit.add_argument("--content", action="store_true", help="include the full resolved source")
    rehydrate = sub.add_parser("rehydrate", help="recover a bounded batch of exact context-unit revisions")
    rehydrate.add_argument("references", nargs="+")
    rehydrate.add_argument("--max-bytes", type=int, default=256 * 1024)
    ensure = sub.add_parser("ensure", help="create/update the disposable local context index")
    ensure.add_argument("--rebuild", action="store_true")
    ensure.add_argument("--config", type=Path, default=None)
    ensure.add_argument("--json", action="store_true", dest="json_output")
    rebuild = sub.add_parser("rebuild", help="force an atomic full context-index rebuild")
    rebuild.add_argument("--config", type=Path, default=None)
    rebuild.add_argument("--json", action="store_true", dest="json_output")
    validate = sub.add_parser("validate", help="validate semantic anchors/selectors without persisting knowledge")
    validate.add_argument("--config", type=Path, default=None)
    validate.add_argument("--json", action="store_true", dest="json_output")
    query = sub.add_parser("query", help="assemble a small relevance-filtered project context packet")
    query.add_argument("query")
    query.add_argument("--limit", type=int, default=8)
    query.add_argument("--budget", type=int, default=None, help="hard approximate token budget")
    query.add_argument("--max-chars", type=int, default=None, help="legacy compatibility; converted to an approximate token budget")
    query.add_argument("--config", type=Path, default=None)
    query.add_argument("--json", action="store_true", dest="json_output")
    configure_source_commands(sub)
    inspect = sub.add_parser("inspect", help="show one stable semantic/symbol/structural identity")
    inspect.add_argument("identity")
    inspect.add_argument("--config", type=Path, default=None)
    inspect.add_argument("--json", action="store_true", dest="json_output")
    stats = sub.add_parser("stats", help="show local context-index state")
    stats.add_argument("--config", type=Path, default=None)
    stats.add_argument("--json", action="store_true", dest="json_output")
    affected = sub.add_parser("affected", help="assemble impact-first context for the current/explicit change set")
    affected.add_argument("--changed", action="append", default=[])
    affected.add_argument("--base", default=None)
    affected.add_argument("--before", type=Path, default=None, help="optional before source tree; changed semantic identities are derived and prioritized")
    affected.add_argument("--profile", default="affected")
    affected.add_argument("--limit", type=int, default=10)
    affected.add_argument("--budget", type=int, default=None)
    affected.add_argument("--max-chars", type=int, default=None)
    affected.add_argument("--config", type=Path, default=None)
    affected.add_argument("--json", action="store_true", dest="json_output")
    diff = sub.add_parser("diff", help="compare stable semantic identities between two source trees")
    diff.add_argument("--before", type=Path, required=True, help="source tree used as the before state")
    diff.add_argument("--after", type=Path, default=None, help="source tree used as the after state; defaults to current project")
    diff.add_argument("--include-unchanged", action="store_true")
    diff.add_argument("--json", action="store_true", dest="json_output")


def _row(item: SearchResult) -> dict:
    return {
        "id": item.chunk_id,
        "path": item.path,
        "kind": item.kind,
        "label": item.label,
        "anchor": item.anchor,
        "selector": item.selector,
        "startLine": item.start_line,
        "endLine": item.end_line,
        "sourceKind": item.source_kind,
        "weight": item.weight,
        "priority": item.priority,
        "score": round(item.score, 6),
        "why": list(item.why),
        "content": item.content,
    }


def _budget(args: argparse.Namespace, default: int) -> int:
    if getattr(args, "budget", None) is not None:
        return int(args.budget)
    if getattr(args, "max_chars", None) is not None:
        return max(128, math.ceil(int(args.max_chars) / 4))
    return default


def _print_results(results: tuple[SearchResult, ...] | list[SearchResult]) -> None:
    for index, item in enumerate(results, start=1):
        identity = item.anchor or item.chunk_id
        selector = f" · {item.selector}" if item.selector else ""
        print(f"\n{index}. {item.path}:{item.start_line}-{item.end_line} · {item.kind} · {identity}{selector} · score={item.score:.2f}")
        print(f"   why: {', '.join(item.why)}")
        for line in item.content.rstrip().splitlines():
            print(f"   {line}")


def _instruction_batch(root: Path, args: argparse.Namespace) -> int:
    from ..cues import expanded
    from ..work.task_history import valid_digest

    refs = [args.reference, *args.additional]
    if args.checkout or not all(ref.startswith("instruction:") for ref in refs):
        raise ContextProjectionError("batch expansion and --seen require local instruction references")
    seen = set(args.seen)
    for ref in seen:
        name, _, digest = ref.partition("@")
        if not name.startswith("instruction:") or not valid_digest(digest):
            raise ContextProjectionError("--seen requires instruction:NAME@SHA256")
        expand_context(root, name)  # Check the name, allowing an older digest.

    # Validate the entire batch before reporting any delivery.
    unique = {}
    for ref in dict.fromkeys(refs):
        try:
            item = expand_context(root, ref)
        except ContextProjectionError as exc:
            raise ContextProjectionError(f"{ref}: {exc}") from exc
        unique[item["reference"]] = item
    items = [item for ref, item in unique.items() if ref not in seen]
    skipped = [ref for ref in unique if ref in seen]
    if args.json_output:
        emit(args, {"format": "agent-devtools-instruction-batch", "formatVersion": 1,
                    "items": items, "skipped": skipped})
    else:
        from ..instructions import batch_statements
        for ref, text in batch_statements(items):
            print(f"{ref}\n{text}")
        for ref in skipped:
            print(f"Already read: {ref}")
    for item in items:
        expanded(root, item)
    args.delivered_revisions = [item["reference"] for item in items]
    return 0


def main(root: Path, args: argparse.Namespace) -> int:
    try:
        if args.context_command in {"obligations", "obligation"}:
            from agent_devtools.work.boundary_obligations import BoundaryObligationError, list_obligations, record_disposition
            try:
                if args.context_command == "obligations":
                    payload = list_obligations(root, limit=args.limit, offset=args.offset)
                else:
                    payload = record_disposition(root, args.reference, status=args.status, reason=args.reason,
                                                 evidence=args.evidence, delegate=args.delegate, successor=args.successor,
                                                 user_approved=args.user_approved)
            except BoundaryObligationError as exc:
                raise ContextProjectionError(str(exc)) from exc
            print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
            return 0
        if args.context_command == "revoke-applicability":
            from agent_devtools.work.context_residency import ResidencyError, revoke_applicability
            try:
                payload = revoke_applicability(root, args.reference, reason=args.reason)
            except ResidencyError as exc:
                raise ContextProjectionError(str(exc)) from exc
            print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
            return 0
        if args.context_command == "retain":
            from agent_devtools.work.context_residency import ResidencyError, retain_knowledge
            try:
                payload = retain_knowledge(root, args.references, reason=args.reason)
            except ResidencyError as exc:
                raise ContextProjectionError(str(exc)) from exc
            print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
            return 0
        if args.context_command == "sanitize":
            manifest = getattr(args, "reserve_manifest", None)
            layered = bool(getattr(args, "layered", False) or manifest is not None)
            from agent_devtools.work.host_context import HostContextError, _action_intent
            try:
                intent = _action_intent(getattr(args, "scope", []), getattr(args, "path", []))
            except HostContextError as exc:
                raise ContextProjectionError(str(exc)) from exc
            prospective = {"scope": intent["scopes"], "paths": intent["paths"]} if intent["scopes"] or intent["paths"] else {}
            report = prepare_context(root, budget=args.budget, sanitation={
                "protected_budget": args.protected_budget, "defer": args.defer,
                "include_preview": args.preview or layered,
                "residency_root": root if layered or getattr(args, "residency", False) else None,
                "layered": layered, "reserve_manifest": manifest,
            }, **prospective)
            if manifest is not None and report["status"] == "ok":
                print(json.dumps({"status": "ok", "fingerprint": manifest, "manifest": report["reserveManifest"]},
                                 ensure_ascii=False, separators=(",", ":")))
            elif args.json_output or args.preview or layered:
                print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
            else:
                print(f"CONTEXT SANITATION · {report['status']} · shadow only")
                for error in report.get("errors", []):
                    print(error)
                protected = report.get("protected", {})
                if protected:
                    print(f"Protected: {protected['records']} records; {protected['volume']['estimatedTokens']}/{protected['budget']} approximate tokens")
                    print(f"Pending archived tasks: {protected['pendingTaskBoundaries']}")
                advisory = report.get("advisory", {})
                for item in advisory.get("candidates", []):
                    print(f"Advisory: {item['reference']} · {item['reason']}")
                if advisory.get("omitted"):
                    print(f"Further advisory candidates: {advisory['omitted']}")
                if report.get("volumes"):
                    print(f"Candidate bytes saved: {report['volumes']['utf8BytesSaved']} (compact JSON, not model tokens)")
                print("No changes to host context or canonical retrieval.")
            return 0 if report["status"] == "ok" else 2
        if args.context_command == "task-history":
            from agent_devtools.work.task_history import TaskHistoryError, list_history
            try:
                payload = list_history(root, limit=args.limit, before=args.before)
            except TaskHistoryError as exc:
                raise ContextProjectionError(str(exc)) from exc
            if args.json_output:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                for item in payload["snapshots"]:
                    print(f"{item['reference']} · {item['recovery']} · {item.get('goal', 'unavailable')}")
                if payload["more"]:
                    print(f"Next page: context task-history --before {payload['nextBefore']}")
                if not payload["snapshots"]:
                    print("No preserved task boundaries.")
            return 0
        if args.context_command == "rehydrate":
            from agent_devtools.work.context_recovery import rehydrate
            try:
                payload = rehydrate(root, args.references, max_bytes=args.max_bytes)
            except ValueError as exc:
                raise ContextProjectionError(str(exc)) from exc
            print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
            return 0 if payload["status"] == "ok" else 2
        if args.context_command == "unit":
            from agent_devtools.work.context_units import resolve_unit
            try:
                payload = resolve_unit(root, args.reference, include_content=args.content)
            except ValueError as exc:
                raise ContextProjectionError(str(exc)) from exc
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0 if payload["status"] == "ok" else 1
        if args.context_command == "diff":
            before_root = args.before.expanduser().resolve()
            after_root = (args.after.expanduser() if args.after else root).resolve()
            if not before_root.is_dir():
                raise ContextConfigError(f"semantic diff --before is not a directory: {before_root}")
            if not after_root.is_dir():
                raise ContextConfigError(f"semantic diff --after is not a directory: {after_root}")
            before_config = load_context_config(before_root, None)
            after_config = load_context_config(after_root, None)
            report = compare_semantic_states(before_config, after_config, include_unchanged=bool(args.include_unchanged))
            if args.json_output:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                counts = report["counts"]
                print(f"semantic diff · added={counts['added']} removed={counts['removed']} modified={counts['modified']} unchanged={counts['unchanged']}")
                for item in report["changes"]:
                    before = item["before"]
                    after = item["after"]
                    if before is not None and after is not None:
                        location = (
                            f"{before['path']}:{before['startLine']}-{before['endLine']} -> "
                            f"{after['path']}:{after['startLine']}-{after['endLine']}"
                        )
                    else:
                        state = after or before
                        location = f"{state['path']}:{state['startLine']}-{state['endLine']}"
                    print(f"{item['status']}: {item['identity']} · {location}")
            return 0
        if args.context_command == "prepare":
            delta_from = getattr(args, "delta_from", None)
            since = getattr(args, "since", None)
            details = bool(getattr(args, "details", False))
            brief = getattr(args, "brief", False)
            if brief and (details or since is not None or delta_from is not None):
                raise ContextProjectionError("--brief cannot be combined with --details, --since or --delta-from")
            if since is not None and (args.json_output or delta_from is not None or details):
                raise ContextProjectionError("--since is for Agent View, not --json, --delta-from or --details")
            if details and args.json_output:
                raise ContextProjectionError("--details and --json are separate views")
            baseline = None
            if delta_from is not None:
                if not args.json_output:
                    raise ContextProjectionError("--delta-from requires --json")
                # Read before prepare overwrites last-context-projection.json.
                path = delta_from.expanduser()
                path = path if path.is_absolute() else root / path
                try:
                    baseline = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    baseline = None
            payload = prepare_context(
                root,
                task=args.task,
                stage=args.stage,
                scope=args.scope,
                paths=args.path,
                budget=args.budget,
                dedup_threshold=args.dedup_threshold,
                include_historical=bool(args.include_historical),
            )
            if brief:
                from agent_devtools.work.agent_context_view import render_brief
                print(render_brief(payload, args.json_output))
            elif delta_from is not None:
                from agent_devtools.work.projection_delta import build_delta
                print(json.dumps(build_delta(baseline, payload), ensure_ascii=False, separators=(",", ":")))
            elif args.json_output:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            elif not details:
                from agent_devtools.work.agent_context_view import render_context
                from agent_devtools.work.context_projection import usage_path
                print(render_context(root, usage_path(root), payload, since=since))
            else:
                task = payload.get("task") or {}
                operational = payload.get("operational") or {}
                print(
                    f"context projection · stage={payload['stage']} · "
                    f"selected={payload['selectedRecords']}/{payload['candidateRecords']} · "
                    f"budget={payload['estimatedTokens']}/{payload['budget']}"
                )
                if task.get("currentObjective"):
                    print(f"task: {task['currentObjective']}")
                if operational.get("requiredBeforeNextStage"):
                    print("required: " + "; ".join(operational["requiredBeforeNextStage"]))
                print(f"next safe action: {operational.get('nextSafeAction')}")
                from agent_devtools.work.agent_context_view import render_item
                for section in ("knowledge", "possiblyRelated"):
                    if section == "possiblyRelated" and payload.get(section):
                        print("possibly related:")
                    for item in payload.get(section, []):
                        print(render_item(item))
                        if "score" in item:
                            print(f"    score={item['score']}")
                        print("    why: " + "; ".join(item.get("reason", [])))
                        print(f"    expand: {item['expandRef']}")
            return 0
        if args.context_command == "current":
            payload = current_context(root, stage=args.stage)
            if args.json_output:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                task = payload.get("task") or {}
                operational = payload.get("operational") or {}
                print(f"current task · stage={operational.get('stage')}")
                print(f"objective: {task.get('currentObjective') or 'none'}")
                if task.get("activeScope"):
                    print("scope: " + ", ".join(task["activeScope"]))
                if operational.get("blockers"):
                    print("blockers: " + "; ".join(operational["blockers"]))
                if operational.get("requiredBeforeNextStage"):
                    print("required: " + "; ".join(operational["requiredBeforeNextStage"]))
                print(f"next safe action: {operational.get('nextSafeAction')}")
            return 0
        if args.context_command == "why":
            projection_id = getattr(args, "projection", None)
            if projection_id:
                from agent_devtools.work.context_projection import projection_diagnostic
                snapshot = projection_diagnostic(root, projection_id)
                item = next((r for r in snapshot["items"] if r["id"] == args.knowledge_id), None)
                if item is None:
                    raise ContextProjectionError("knowledge record not in retained projection diagnostic; may have been omitted")
                payload = {**item, "stage": snapshot["stage"], "projectionId": projection_id,
                           "expandRef": item.get("revisionRef"), "historicalContentRetained": "not-inferred"}
            else:
                payload = why_selected(root, args.knowledge_id)
            if args.json_output:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(f"{payload['id']} · score={payload['score']} · stage={payload['stage']} · mode={payload['mode']}")
                print("why: " + "; ".join(payload.get("reason", [])))
                if payload.get("expandRef"):
                    print(f"expand: {payload['expandRef']}")
                else:
                    print("Exact historical content reference unavailable.")
            return 0
        if args.context_command == "expand":
            if args.additional or args.seen:
                return _instruction_batch(root, args)
            if args.reference.startswith("project:"):
                from .. import projects
                from ..work.knowledge import KnowledgeError
                try:
                    payload = projects.expand(root, args.reference, args.checkout)
                except (ValueError, OSError, KeyError, TypeError, KnowledgeError) as exc:
                    raise ContextProjectionError(str(exc)) from exc
            elif args.checkout:
                raise ContextProjectionError("--checkout requires a project reference")
            else:
                payload = expand_context(root, args.reference)
                from .reading import implementation_ids
                if payload.get("effectiveLifecycleStatus") == "active":
                    links = implementation_ids(payload["record"])
                    if links:
                        payload["implementationIds"] = links
                if not getattr(args, "inspection_only", False):
                    from ..cues import expanded
                    expanded(root, payload)
                if payload.get("format") == "agent-devtools-instruction":
                    args.delivered_revisions = [payload["reference"]]
            if args.json_output:
                emit(args, payload)
            else:
                record = payload["record"]
                if payload.get("format") == "agent-devtools-instruction":
                    print(f"{record['level']} · {record['id']}\n{record['statement']}")
                    return 0
                if "origin" in payload:
                    print(payload["reference"], json.dumps(payload["origin"], ensure_ascii=False))
                for ref in record.get("references", []):
                    print("reference: " + ref)
                print(
                    f"{record['id']} {record['kind']} {payload['effectiveLifecycleStatus']} · "
                    f"{record['subject']} · {record['statement']}"
                )
                if payload.get("implementationIds"):
                    print(f"implementation: read --knowledge {record['id']} ({len(payload['implementationIds'])} unverified links)")
                if payload.get("scope"):
                    print("scope: " + ", ".join(payload["scope"]))
                if payload.get("evidenceRefs"):
                    print("evidence: " + ", ".join(payload["evidenceRefs"]))
            if payload.get("format") == "agent-devtools-knowledge-explanation" and "origin" not in payload:
                args.knowledge_access = ("expanded", payload["record"]["id"])
            return 0
        config = load_context_config(root, getattr(args, "config", None))
        if args.context_command in {"ensure", "rebuild"}:
            report = ensure_index(config, rebuild=(args.context_command == "rebuild" or bool(getattr(args, "rebuild", False))))
            if args.json_output:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                print(
                    f"PASS: context {report['mode']} · {report['files']} files · {report['chunks']} chunks · "
                    f"changed={report['changed']} removed={report['removed']} · FTS5={'yes' if report['fts5'] else 'no'} · "
                    f"{report['elapsedSeconds']:.3f}s"
                )
            return 0
        if args.context_command == "validate":
            report = validate_context(config)
            if args.json_output:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                print(
                    f"PASS: context semantic metadata · {report['files']} files · {report['stableIdentities']} stable identities · "
                    f"anchors={report['explicitAnchors']} selectors={report['structuralSelectors']} sidecar={report['sidecarMappings']}"
                )
            return 0
        if args.context_command == "stats":
            report = index_stats(config)
            if args.json_output:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            elif not report.get("exists"):
                print(f"context index: missing · {report['database']}")
            else:
                print(
                    f"context index: {report['files']} files · {report['chunks']} chunks · {report['relations']} relations · "
                    f"{report['bytes']} bytes · FTS5={'yes' if report['fts5'] else 'no'}"
                )
            return 0
        if args.context_command == "affected":
            changed = resolve_changed(root, args.changed, args.base)
            semantic_identities: tuple[str, ...] = ()
            semantic_diff = None
            if args.before is not None:
                before_root = args.before.expanduser().resolve()
                if not before_root.is_dir():
                    raise ContextConfigError(f"affected --before is not a directory: {before_root}")
                before_config = load_context_config(before_root, None)
                semantic_diff = compare_semantic_states(before_config, config, include_unchanged=False)
                semantic_identities = tuple(
                    str(item["identity"]) for item in semantic_diff["changes"]
                    if item.get("status") in {"added", "removed", "modified"}
                )
            briefing = build_affected_briefing(
                root,
                config,
                changed_files=changed,
                profile=args.profile,
                limit=args.limit,
                budget=_budget(args, config.default_budget),
                semantic_identities=semantic_identities,
            )
            payload = {
                "changedFiles": list(briefing.changed_files),
                "semanticIdentities": list(briefing.semantic_identities),
                "semanticDiffCounts": semantic_diff["counts"] if semantic_diff is not None else None,
                "impactAvailable": briefing.impact_available,
                "initialImpact": list(briefing.initial_impact),
                "effectiveImpact": list(briefing.effective_impact),
                "selectedSuites": list(briefing.selected_suites),
                "selectedApplicationGroups": list(briefing.selected_application_groups),
                "fallbackFull": briefing.fallback_full,
                "fallbackReasons": list(briefing.fallback_reasons),
                "query": briefing.query,
                "scope": briefing.scope_payload(),
                "candidateFiles": briefing.candidate_files,
                "candidateChunks": briefing.candidate_chunks,
                "estimatedTokens": briefing.estimated_tokens,
                "budget": briefing.budget,
                "omitted": briefing.omitted,
                "results": [_row(item) for item in briefing.results],
            }
            if args.json_output:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                impact = ", ".join(briefing.effective_impact) or "unavailable"
                suites = ", ".join(briefing.selected_suites) or "none"
                print(f"affected context · changed={len(changed)} · semantic={len(briefing.semantic_identities)} · impact={impact} · suites={suites}")
                if briefing.fallback_full:
                    print("fallback full: " + "; ".join(briefing.fallback_reasons))
                if briefing.required_paths or briefing.preferred_paths:
                    print(
                        "scope: "
                        f"required={len(briefing.required_paths)} "
                        f"preferred={len(briefing.preferred_paths)} "
                        f"requiredPathBudgetExceeded={briefing.omitted.get('requiredPathBudgetExceeded', 0)}"
                    )
                print(
                    f"query: {briefing.query} · candidates={briefing.candidate_files} files/{briefing.candidate_chunks} chunks · "
                    f"budget={briefing.estimated_tokens}/{briefing.budget} estimated tokens"
                )
                if briefing.omitted:
                    print("omitted: " + ", ".join(f"{key}={value}" for key, value in sorted(briefing.omitted.items())))
                _print_results(briefing.results)
            return 0
        if args.context_command == "read":
            references = args.references
            if bool(references) == (args.knowledge is not None):
                raise ContextIndexError("provide references or --knowledge ID, exclusively")
            if args.knowledge is not None:
                from .reading import implementation_ids
                if not args.knowledge.strip() or args.knowledge.startswith(("project:", "instruction:")):
                    raise ContextIndexError("expected a local knowledge ID")
                knowledge = expand_context(root, args.knowledge)
                if knowledge.get("effectiveLifecycleStatus") != "active":
                    raise ContextIndexError("implementation lookup requires active knowledge")
                references = implementation_ids(knowledge["record"])
                if not references:
                    raise ContextIndexError(
                        "no explicit file#symbol:name links. Identify the implementation with symbols PATH "
                        "and read REF. If verified and authorized, add PATH#symbol:NAME to the canonical record.")
        ensure_index(config)
        if args.context_command in {"read", "symbols"}:
            from .reading import read_index
            listing = args.context_command == "symbols"
            items = read_index(config, [args.path] if listing else references, listing=listing,
                               exact_only=not listing and args.knowledge is not None,
                               max_bytes=getattr(args, "max_bytes", 65536))
            output = {"items": items}
            if not listing:
                from ..core import maiden_findings
                ids = [knowledge["record"]["id"]] if args.knowledge is not None else []
                maiden_findings.attach(output, root, ids, [item["id"] for item in items])
                args.maiden_count = len(output.get("maidenFindings", []))
            if getattr(args, "operation_sink", None):
                emit(args, output)
            elif args.json_output:
                print(json.dumps(output, ensure_ascii=False, separators=(",", ":")))
            else:
                for item in items:
                    location = f"{item['startLine']}-{item['endLine']}"
                    if listing:
                        print(location, item["id"])
                    else:
                        print(f"--- {item['id']} · {item['path']}:{location}")
                        print(item["content"], end="" if item["content"].endswith("\n") else "\n")
            if not listing and not args.json_output:
                maiden_findings.display(output, file=sys.stderr)
            if not listing and args.knowledge is not None:
                args.knowledge_access = ("implementationRead", knowledge["record"]["id"])
            return 0
        if args.context_command == "query":
            report = query_context(config, args.query, limit=args.limit, budget=_budget(args, config.default_budget))
            payload = {
                "query": args.query,
                "candidateFiles": report.candidate_files,
                "candidateChunks": report.candidate_chunks,
                "estimatedTokens": report.estimated_tokens,
                "budget": report.budget,
                "omitted": report.omitted,
                "results": [_row(item) for item in report.results],
            }
            if args.json_output:
                emit(args, payload)
            else:
                print(
                    f"context query: {args.query!r} · {len(report.results)} result(s) · "
                    f"candidates={report.candidate_files} files/{report.candidate_chunks} chunks · "
                    f"budget={report.estimated_tokens}/{report.budget} estimated tokens"
                )
                if report.omitted:
                    print("omitted: " + ", ".join(f"{key}={value}" for key, value in sorted(report.omitted.items())))
                _print_results(report.results)
            return 0
        if args.context_command == "inspect":
            item = inspect_identity(config, args.identity)
            if item is None:
                print(f"stable context identity not found: {args.identity}")
                return 1
            if args.json_output:
                print(json.dumps(_row(item), ensure_ascii=False, indent=2))
            else:
                print(f"{item.chunk_id} · {item.path}:{item.start_line}-{item.end_line}")
                if item.selector:
                    print(f"selector: {item.selector}")
                print(item.content, end="" if item.content.endswith("\n") else "\n")
            return 0
    except (ContextConfigError, ContextIndexError, ContextProjectionError) as exc:
        print(f"agent context: {exc}")
        if args.context_command == "expand" and not args.reference.startswith(("instruction:", "project:")):
            print("Next: use the exact reference from begin. Check IDs with knowledge list. Short aliases belong to one task.")
        return 2
    raise AssertionError(args.context_command)
