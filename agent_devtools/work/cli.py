from __future__ import annotations

from agent_devtools.operations import configure_output, emit

import argparse
import hashlib
import json
import sys
from pathlib import Path

from .brief import _latest_run, build_brief, render_brief
from .completion import complete_work
from agent_devtools.core.io import atomic_json_write
from .state import task_state_path
from .entry import WorkEntryError, enter_work
from .checkpoint import CheckpointError, create_checkpoint, inspect_checkpoint, restore_checkpoint
from .state import TaskStateError, align_task, clear_task, complete_task, load_task_state, start_task, update_task, utc_now
from .knowledge_inventory import project_records as load_knowledge_records
from .knowledge import KnowledgeError, conflicts as knowledge_conflicts, effective_lifecycle_statuses, effective_statuses, explain as explain_knowledge, knowledge_status, promote as promote_knowledge, remember as remember_knowledge, set_lifecycle as set_knowledge_lifecycle, supersede as supersede_knowledge, validate_knowledge, soft_contradictions
from ..instructions import cue as instruction_cue, render as render_instruction
from .journal import SemanticJournalError, append_event, events_for_task, journal_status, possible_stale_cognition
from .semantic_closeout import semantic_checkpoint, attest_representations
from .verification import RESEARCH_CHECKS, VerificationError, latest_verification, record_external_verification, record_verification, verification_history, verification_record, verification_status, record_research_bundle, run_verification_command
from .sources import SourceError, add_source, list_sources
from agent_devtools.profiles import ProfileError, load_profile
from agent_devtools.ui import is_verbose
from agent_devtools.work.context_projection import ContextProjectionError, context_efficiency_status, prepare_context


def configure_task_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="task_command", required=True)
    start = sub.add_parser("start", help="start a tiny local task-continuity record")
    start.add_argument("--goal", required=True)
    start.add_argument("--scope", action="append", default=[])
    start.add_argument("--constraint", action="append", default=[])
    start.add_argument("--done", action="append", default=[], help="definition-of-done item")
    start.add_argument("--next-step", default="")
    start.add_argument("--replace", action="store_true")
    start.add_argument("--json", action="store_true", dest="json_output")

    update = sub.add_parser("update", help="advanced compatibility primitive; routine semantic work should use cognition")
    update.add_argument("--goal")
    update.add_argument("--add-scope", action="append", default=[])
    update.add_argument("--add-constraint", action="append", default=[])
    update.add_argument("--add-done", "--done", dest="add_done", action="append", default=[])
    update.add_argument("--decision", "--add-decision", dest="decision", action="append", default=[])
    update.add_argument("--finding", "--add-finding", dest="finding", action="append", default=[])
    update.add_argument("--assumption", "--add-assumption", dest="assumption", action="append", default=[])
    update.add_argument("--blocker", action="append", default=[])
    update.add_argument("--resolve-blocker", action="append", default=[])
    update.add_argument("--changed", action="append", default=[])
    update.add_argument("--verified", action="append", default=[])
    update.add_argument("--summary")
    update.add_argument("--next-step")
    update.add_argument("--json", action="store_true", dest="json_output")

    show = sub.add_parser("show", help="show current local task state")
    show.add_argument("--json", action="store_true", dest="json_output")
    clear = sub.add_parser("clear", help="remove local task state")
    clear.add_argument("--yes", action="store_true", help="confirm local task-state deletion")


def configure_brief_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--budget", type=int, default=1400, help="approximate context token budget")
    parser.add_argument("--before", type=Path, default=None, help="optional before source tree for semantic-diff-aware resume context")
    parser.add_argument("--no-context", action="store_true")
    parser.add_argument("--json", action="store_true", dest="json_output")
    parser.add_argument("--out", type=Path, default=None, help="also save the rendered/JSON briefing")



def configure_verify_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="verify_command", required=True)
    record = sub.add_parser("record", help="record profile-neutral verification evidence")
    record.add_argument("--label", required=True)
    record.add_argument("--status", choices=("pass", "fail"), required=True)
    record.add_argument("--evidence", action="append", default=[])
    record.add_argument("--criterion", action="append", default=[], help="exact current requirement knowledge:<id>@<digest>")
    record.add_argument("--summary", default="")
    record.add_argument("--external-tool", default="", help="attest a result observed outside Agent DevTools")
    record.add_argument("--artifact", action="append", default=[], help="hash a project-relative external result artifact")
    record.add_argument("--recheck-of", default="", metavar="RECORD|latest", help="external recheck of a failed verification in this task, same label")
    record.add_argument("--fallback-for", default="", metavar="FINGERPRINT", help="explicit external fallback attestation for a recorded tool failure")
    record.add_argument("--json", action="store_true", dest="json_output")
    run = sub.add_parser("run", help="execute a command and record machine-captured verification evidence")
    run.add_argument("--label", default="command")
    run.add_argument("--criterion", action="append", default=[], help="explicit test-to-criterion mapping; exact current requirement reference")
    run_summary = run.add_mutually_exclusive_group()
    run_summary.add_argument("--summary", default="")
    run_summary.add_argument("--summary-from-file", type=Path, help="read UTF-8 verification summary from a file")
    run.add_argument("--timeout", type=float, default=None, help="optional command timeout in seconds")
    run.add_argument("--output-limit", type=int, default=1600, help="maximum UTF-8 preview characters retained per stream")
    run.add_argument("--fallback-for", default="", metavar="FINGERPRINT", help="bind this command as a fallback for a recorded tool-failure fingerprint; a successful run resolves that failure's blocker")
    run.add_argument("--json", action="store_true", dest="json_output")
    from ..check.config import EVIDENCE_TYPES
    for command in (record, run):
        command.add_argument("--evidence-type", choices=EVIDENCE_TYPES, action="append", default=[],
                             help="repeatable description of evidence, never grants acceptance")
    run.add_argument("argv", nargs=argparse.REMAINDER, help="command argv after `--`; executed directly without a shell")
    status = sub.add_parser("status", help="show latest verification evidence; compact machine views are available for large dirty worktrees")
    status.add_argument("--preview", action="store_true", help="show a compact captured stdout/stderr preview when available")
    status.add_argument("--summary", action="store_true", help="emit a compact latest-record view without per-file or changed-file arrays")
    status.add_argument("--no-files", action="store_true", help="omit per-file source hash arrays while preserving the rest of the record")
    status.add_argument("--json", action="store_true", dest="json_output")
    history = sub.add_parser("history", help="show recent verification records, newest first")
    history.add_argument("--limit", type=int, default=5)
    history.add_argument("--preview", action="store_true", help="show compact captured previews")
    history.add_argument("--json", action="store_true", dest="json_output")
    research = sub.add_parser("research", help="review or record the structured research verification bundle")
    for name in ("arithmetic", "sourcing", "assumptions", "knowledge", "unresolved-questions"):
        research.add_argument(f"--{name}", choices=("pass", "warn", "fail"))
    research.add_argument(
        "--confirm-all-pass",
        action="store_true",
        help="compact PASS for all five dimensions; cannot be combined with granular --arithmetic/--sourcing/--assumptions/--knowledge/--unresolved-questions statuses",
    )
    research.add_argument("--evidence", action="append", default=[])
    research.add_argument("--summary", default="")
    research.add_argument("--json", action="store_true", dest="json_output")


_RESEARCH_REVIEW = {
    "arithmetic": "Calculations and quantitative comparisons were checked, or explicitly marked not applicable.",
    "sourcing": "Important factual claims are supported by adequate source provenance.",
    "assumptions": "Material assumptions are explicit and their effect on the conclusion was reviewed.",
    "knowledge": "Durable conclusions/requirements that should survive the session are represented in project knowledge.",
    "unresolved_questions": "Material unresolved questions are either closed or explicitly retained.",
}


_STRONG_RESEARCH_WARNING_IDS = {"missing-source-provenance", "potentially-material-open-questions", "possible-stale-cognition"}

def _research_context_warnings(root: Path, *, pending_evidence: list[str] | None = None) -> list[dict]:
    state = load_task_state(root)
    if state is None:
        return []
    warnings: list[dict] = []
    assumptions = [str(item).strip() for item in state.get("assumptions", []) if str(item).strip()]
    questions = [str(item).strip() for item in state.get("openQuestions", []) if str(item).strip()]
    task_id = str(state.get("taskId") or "")
    started = str(state.get("startedAtUtc") or "")
    current_sources = []
    for record in load_knowledge_records(root):
        if record.get("kind") != "source":
            continue
        session = record.get("sourceSession") if isinstance(record.get("sourceSession"), dict) else {}
        created = str(record.get("createdAtUtc") or "")
        if str(session.get("taskId") or "") == task_id or (
            not session.get("taskId") and started and created and created >= started
        ):
            current_sources.append(record)
    evidence = [str(item).strip() for item in state.get("evidence", []) if str(item).strip()]
    evidence.extend(str(item).strip() for item in (pending_evidence or []) if str(item).strip())
    task_events = events_for_task(root, task_id)
    material_questions = [item for item in task_events if item.get("kind") == "question" and str(item.get("subject") or "").strip()]
    stale = possible_stale_cognition(task_events)
    if assumptions:
        warnings.append({
            "id": "active-assumptions",
            "count": len(assumptions),
            "message": (
                f"Current task retains {len(assumptions)} explicit assumption(s). "
                "Confirm PASS only after reviewing their effect on the conclusion."
            ),
        })
    if questions:
        warnings.append({
            "id": "open-questions",
            "count": len(questions),
            "message": (
                f"Current task retains {len(questions)} open question(s). "
                "A PASS for unresolved_questions means they were explicitly retained and are non-blocking, not that they disappeared."
            ),
        })
    if material_questions:
        subjects = sorted({str(item.get("subject") or "").strip() for item in material_questions})
        warnings.append({
            "id": "potentially-material-open-questions",
            "count": len(material_questions),
            "subjects": subjects,
            "message": (
                f"Current task has {len(material_questions)} subject-bearing open question(s) "
                f"({', '.join(subjects)}). Review whether any could change the recommendation or architecture "
                "before treating unresolved questions as non-blocking."
            ),
        })
    if stale:
        transitions = sorted({f"{item['olderSubject']} -> {item['newerSubject']}" for item in stale})
        warnings.append({"id":"possible-stale-cognition","count":len(stale),"subjectTransitions":transitions,"message":(f"Current task has {len(stale)} possible stale cognition pair(s): {', '.join(transitions)}. Reconcile or explicitly account for the older assumption/question before compact PASS.")})
    if not current_sources and not evidence:
        warnings.append({
            "id": "missing-source-provenance",
            "sourceCount": 0,
            "evidenceCount": 0,
            "message": (
                "Current research task has no recorded source provenance or evidence. "
                "Confirm sourcing=pass only if external sourcing is genuinely unnecessary; otherwise add source/evidence provenance or use sourcing=warn."
            ),
        })
    return warnings


def _research_review_payload(root: Path) -> dict:
    warnings = _research_context_warnings(root)
    blocking = sorted({str(item.get("id") or "") for item in warnings if str(item.get("id") or "") in _STRONG_RESEARCH_WARNING_IDS})
    granular = "agent verify research --arithmetic <pass|warn|fail> --sourcing <pass|warn|fail> --assumptions <pass|warn|fail> --knowledge <pass|warn|fail> --unresolved-questions <pass|warn|fail> --summary \"<what was verified>\""
    commands = [granular] if blocking else ["agent verify research --confirm-all-pass --summary \"<what was verified>\"", granular]
    return {"format":"agent-devtools-research-verification-review","formatVersion":1,"status":"review-required","checks":[{"id":name,"prompt":_RESEARCH_REVIEW[name]} for name in RESEARCH_CHECKS],"contextWarnings":warnings,"guidance":{"rule":"Review all five dimensions before recording PASS; strong contextual warnings disable compact attestation and require granular statuses.","compactAttestationAllowed":not blocking,"blockingWarningIds":blocking,"nextCommands":commands}}


def _verify_summary(root: Path, args: argparse.Namespace) -> str:
    source = getattr(args, "summary_from_file", None)
    if source is None:
        return str(getattr(args, "summary", "") or "")
    path = Path(source).expanduser()
    if not path.is_absolute():
        path = root / path
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as exc:
        raise VerificationError(f"cannot read verification summary file: {exc}") from exc


def _compact_verification_preview(
    item: dict,
    *,
    limit: int = 240,
    prefer_stdout: bool = False,
) -> str:
    first = "stdoutPreview" if prefer_stdout else "stderrPreview"
    second = "stderrPreview" if prefer_stdout else "stdoutPreview"
    raw = str(item.get(first) or item.get(second) or "").strip()
    if not raw:
        return ""
    compact = " ⏎ ".join(part.strip() for part in raw.splitlines() if part.strip())
    if len(compact) <= limit:
        return compact
    return compact[:limit].rstrip() + " …"


def _verification_without_file_rows(item: dict) -> dict:
    compact = dict(item)
    binding = item.get("sourceBinding")
    if isinstance(binding, dict):
        binding_copy = dict(binding)
        state = binding.get("state")
        if isinstance(state, dict):
            state_copy = dict(state)
            state_copy.pop("files", None)
            binding_copy["state"] = state_copy
        compact["sourceBinding"] = binding_copy
    current = item.get("currentSourceState")
    if isinstance(current, dict):
        current_copy = dict(current)
        current_copy.pop("files", None)
        compact["currentSourceState"] = current_copy
    return compact


def _verification_summary_item(item: dict) -> dict:
    keys = (
        "id", "label", "status", "assessmentStatus", "verificationKind",
        "completedAtUtc", "summary", "command", "cwd", "exitCode", "timedOut",
        "timeoutSeconds", "durationMs", "stdoutBytes", "stderrBytes",
        "stdoutSha256", "stderrSha256", "sourceFreshness", "criterionBinding", "criterionFreshness",
        "externalTool", "externalArtifactStatus", "recheckOf", "fallbackFor",
    )
    compact = {key: item[key] for key in keys if key in item}
    binding = item.get("sourceBinding")
    if isinstance(binding, dict):
        state = binding.get("state") if isinstance(binding.get("state"), dict) else {}
        compact["sourceBinding"] = {
            "beforeFingerprint": binding.get("beforeFingerprint"),
            "afterFingerprint": binding.get("afterFingerprint"),
            "changedDuringExecution": bool(binding.get("changedDuringExecution")),
            "changedFileCount": len(state.get("changedFiles") or []),
        }
    current = item.get("currentSourceState")
    if isinstance(current, dict):
        compact["currentSourceState"] = {
            "available": bool(current.get("available")),
            "gitHead": current.get("gitHead"),
            "fingerprint": current.get("fingerprint"),
            "changedFileCount": len(current.get("changedFiles") or []),
        }
    relevance = item.get("relevance")
    if isinstance(relevance, dict):
        compact["relevance"] = {
            "status": relevance.get("status"),
            "reason": relevance.get("reason"),
            "suite": relevance.get("suite"),
            "selectedSuiteCount": len(relevance.get("selectedSuites") or []),
            "fallbackFull": bool(relevance.get("fallbackFull")),
            "fallbackReasons": list(relevance.get("fallbackReasons") or []),
        }
    return compact


def _verification_status_view(payload: dict, *, summary: bool, no_files: bool) -> dict:
    result = dict(payload)
    latest = payload.get("latest")
    if not isinstance(latest, dict):
        return result
    if summary:
        result["latest"] = _verification_summary_item(latest)
    elif no_files:
        result["latest"] = _verification_without_file_rows(latest)
    return result


def main_verify(root: Path, args: argparse.Namespace) -> int:
    review_only = False
    try:
        if args.verify_command == "record":
            external_tool = getattr(args, "external_tool", "")
            artifacts = getattr(args, "artifact", [])
            fallback_for = getattr(args, "fallback_for", "")
            recheck_of = getattr(args, "recheck_of", "")
            if external_tool:
                item = record_external_verification(root, label=args.label, status=args.status,
                    tool=external_tool, evidence=args.evidence, summary=args.summary, artifacts=artifacts,
                    fallback_for=fallback_for, recheck_of=recheck_of, evidence_types=getattr(args, "evidence_type", []), criteria=getattr(args, "criterion", []))
            elif artifacts or fallback_for or recheck_of:
                raise VerificationError("--artifact, --fallback-for and --recheck-of on record require --external-tool")
            else:
                item = record_verification(root, label=args.label, status=args.status, evidence=args.evidence, summary=args.summary, evidence_types=getattr(args, "evidence_type", []), criteria=getattr(args, "criterion", []))
            payload = {"format": "agent-devtools-verification", "formatVersion": 1, "record": item}
        elif args.verify_command == "run":
            item = run_verification_command(
                root,
                command=args.argv,
                label=args.label,
                summary=_verify_summary(root, args),
                timeout=args.timeout,
                output_limit=args.output_limit,
                fallback_for=str(getattr(args, "fallback_for", "") or ""),
                evidence_types=getattr(args, "evidence_type", []), criteria=getattr(args, "criterion", []),
            )
            payload = {"format": "agent-devtools-verification", "formatVersion": 1, "record": item}
        elif args.verify_command == "research":
            raw_checks = {
                "arithmetic": args.arithmetic,
                "sourcing": args.sourcing,
                "assumptions": args.assumptions,
                "knowledge": args.knowledge,
                "unresolved_questions": args.unresolved_questions,
            }
            provided = [value is not None for value in raw_checks.values()]
            confirm_all = bool(getattr(args, "confirm_all_pass", False))
            context_warnings = _research_context_warnings(root, pending_evidence=list(args.evidence))
            blocking_warning_ids = sorted({str(item.get("id") or "") for item in context_warnings if str(item.get("id") or "") in _STRONG_RESEARCH_WARNING_IDS})
            if confirm_all and blocking_warning_ids:
                raise VerificationError("--confirm-all-pass is unavailable while strong contextual warnings remain: " + ", ".join(blocking_warning_ids) + ". Resolve/add provenance as appropriate or use granular research statuses.")
            if confirm_all and any(provided):
                raise VerificationError(
                    "--confirm-all-pass cannot be combined with granular research statuses; "
                    "use the granular form when any dimension is warn/fail"
                )
            if not confirm_all and not any(provided):
                payload = _research_review_payload(root)
                review_only = True
            elif not confirm_all and not all(provided):
                raise VerificationError(
                    "partial research verification is not recordable; run `agent verify research` for the guided review "
                    "or provide all five pass/warn/fail statuses"
                )
            else:
                checks = (
                    {name: "pass" for name in RESEARCH_CHECKS}
                    if confirm_all
                    else {name: str(raw_checks[name]) for name in RESEARCH_CHECKS}
                )
                item = record_research_bundle(root, checks=checks, evidence=args.evidence, summary=args.summary)
                payload = {
                    "format": "agent-devtools-verification",
                    "formatVersion": 1,
                    "record": item,
                    "contextWarnings": context_warnings,
                }
        elif args.verify_command == "status":
            raw_status = {"format": "agent-devtools-verification", "formatVersion": 1, **verification_status(root)}
            payload = _verification_status_view(
                raw_status,
                summary=bool(getattr(args, "summary", False)),
                no_files=bool(getattr(args, "no_files", False)),
            )
        else:
            payload = {"format": "agent-devtools-verification-history", "formatVersion": 1, **verification_history(root, limit=args.limit)}
    except VerificationError as exc:
        print(f"agent verify: {exc}", file=sys.stderr)
        return 2
    if getattr(args, "json_output", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif args.verify_command == "history":
        if not payload["records"]:
            print("verification history: none")
        else:
            print(f"verification history: {payload['shown']}/{payload['count']} newest first")
            for index, history_item in enumerate(payload["records"], 1):
                kind = str(history_item.get("verificationKind") or "attestation")
                extra = f" · exit={history_item.get('exitCode')}" if kind == "executed-command" else ""
                print(
                    f"  {index}. {str(history_item.get('status') or '').upper()} · "
                    f"{kind} · {history_item.get('label')} · {history_item.get('completedAtUtc')}{extra}"
                )
                freshness = str(history_item.get("sourceFreshness") or "")
                relevance = history_item.get("relevance") if isinstance(history_item.get("relevance"), dict) else {}
                if freshness and freshness != "unknown":
                    print(f"     source: {freshness} · relevance={relevance.get('status', 'unknown')}")
                if history_item.get("criterionFreshness"):
                    print(f"     criteria: {history_item['criterionFreshness']['status']} (semantic sufficiency not inferred)")
                if args.preview or str(history_item.get("status") or "").lower() == "fail":
                    preview = _compact_verification_preview(history_item)
                    if preview:
                        print(f"     preview: {preview}")
    elif review_only:
        print("Research verification review:")
        for item in payload["checks"]:
            print(f"  {item['id']}: {item['prompt']}")
        for warning in payload.get("contextWarnings", []):
            print(f"Context warning: {warning['message']}")
        print("Next, after reviewing all five dimensions:")
        if not payload["guidance"].get("compactAttestationAllowed", True):
            print("  compact --confirm-all-pass unavailable while strong warnings remain: " + ", ".join(payload["guidance"].get("blockingWarningIds", [])))
        print("  " + payload["guidance"]["nextCommands"][0])
        print("If any dimension is warn/fail, use granular statuses rather than compact PASS.")
    else:
        item = payload.get("record") or payload.get("latest")
        if item:
            assessment = str(item.get("assessmentStatus") or item["status"]).upper()
            gate = str(item["status"]).upper()
            gate_suffix = f" · gate={gate}" if assessment != gate else ""
            print(f"verification: {assessment} · {item['label']}{gate_suffix} · {item['completedAtUtc']}")
            kind = str(item.get("verificationKind") or "attestation")
            if kind == "executed-command":
                command_text = " ".join(str(part) for part in item.get("command", []))
                timeout_text = " · timed out" if item.get("timedOut") else ""
                print(f"evidence: executed · record={item.get('id')} · exit={item.get('exitCode')} · {command_text}{timeout_text}")
                fallback_for = item.get("fallbackFor") if isinstance(item.get("fallbackFor"), dict) else {}
                if fallback_for:
                    print(
                        f"fallback: failure={fallback_for.get('fingerprint')} · "
                        f"kind={fallback_for.get('failureKind', 'unknown')} · "
                        f"event={fallback_for.get('failureEventId')}"
                    )
            elif kind == "attestation":
                print("evidence: attested · command not executed by Agent DevTools")
            elif kind == "machine-check":
                print("evidence: machine-check")
            elif kind == "external-attestation":
                print(f"evidence: external-attestation · tool={item.get('externalTool')} · record={item.get('id')} · not executed by Agent DevTools")
                if item.get("fallbackFor"):
                    print(f"fallback: {item['fallbackFor']['fingerprint']} · {item.get('fallbackResolution', {}).get('status', 'attested')}")
                if item.get("recheckOf"):
                    print(f"recheck: {item['recheckOf']}")
                for artifact in item.get("externalArtifactStatus", []):
                    if artifact["status"] != "current":
                        print(f"artifact: {artifact['path']} · {artifact['status']}")
            freshness = str(item.get("sourceFreshness") or "")
            relevance = item.get("relevance") if isinstance(item.get("relevance"), dict) else {}
            if freshness and freshness != "unknown":
                print(f"source: {freshness} · relevance={relevance.get('status', 'unknown')}")
                if freshness == "stale":
                    print("warning: source state changed after this verification")
                elif relevance.get("status") == "unrelated":
                    print("warning: configured suite is not selected for the current affected change set")
            if item.get("criterionBinding"):
                binding = item["criterionBinding"]
                criterion_status = (item.get("criterionFreshness") or {}).get("status") or (
                    "changed-during-execution" if binding.get("changedDuringExecution") else
                    "not-observed-after-execution" if binding.get("unavailableDuringExecution") else "explicitly bound")
                print(f"criteria: {criterion_status} · semantic sufficiency not inferred")
            show_preview = (
                bool(getattr(args, "preview", False))
                or args.verify_command == "run"
                or str(item.get("status") or "").lower() == "fail"
            )
            if show_preview:
                prefer_stdout = (
                    args.verify_command == "run"
                    and str(item.get("status") or "").lower() == "pass"
                )
                preview = _compact_verification_preview(item, prefer_stdout=prefer_stdout)
                if preview:
                    print(f"preview: {preview}")
        else:
            print("verification: none")
        if args.verify_command == "research":
            if item and item.get("warningChecks"):
                print("warning checks: " + ", ".join(item["warningChecks"]))
                print(
                    "result limit: warnings remain; this verification does not prove unperformed "
                    "execution/real-world validation and does not override unresolved task blockers."
                )
            for warning in payload.get("contextWarnings", []):
                print(f"Context warning: {warning['message']}")
    if review_only:
        return 1
    if args.verify_command in {"record", "run", "research"} and payload["record"]["status"] == "fail":
        return 1
    return 0

def _add_compact_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--summary", dest="compact_summary", help="optional author-written semantic summary")
    parser.add_argument("--constraint", dest="compact_constraints", action="append", default=[])
    parser.add_argument("--exception", dest="compact_exceptions", action="append", default=[])


def _compact_arguments(args: argparse.Namespace) -> dict | None:
    from .knowledge_compact import compact_fields
    try:
        return compact_fields(getattr(args, "compact_summary", None),
                              getattr(args, "compact_constraints", ()),
                              getattr(args, "compact_exceptions", ())) or None
    except ValueError as exc:
        raise TaskStateError(str(exc)) from exc


def configure_cognition_parser(parser: argparse.ArgumentParser) -> None:
    parser.epilog = (
        "Examples: agent cognition decision 'Keep stable IDs' --subject architecture; "
        "agent cognition batch --from-file events.json; "
        "agent cognition checkpoint --promote-required (after reviewing required candidates)."
    )
    sub = parser.add_subparsers(dest="cognition_command", required=True)
    for name in ("observation", "decision", "finding", "assumption", "requirement", "constraint", "open-question", "evidence", "blocker"):
        cmd = sub.add_parser(name, help=f"record one {name} in current task state")
        cmd.add_argument("text", nargs="?", help="semantic text (canonical positional form)")
        cmd.add_argument("--text", dest="text_option", help="natural alias for the positional semantic text")
        cmd.add_argument("--stdin", action="store_true", dest="stdin_input", help="read UTF-8 semantic text from stdin")
        cmd.add_argument("--from-file", type=Path, help="read UTF-8 semantic text from a file; relative paths resolve from the project root")
        if name != "blocker":
            cmd.add_argument("--subject", help="optional durable-knowledge subject for reusable/durable classification")
        if name not in {"blocker", "observation"}:
            _add_compact_arguments(cmd)
        cmd.add_argument("--json", action="store_true", dest="json_output")
    batch = sub.add_parser("batch", help="record multiple typed semantic events from one UTF-8 JSON array")
    batch_source = batch.add_mutually_exclusive_group(required=True)
    batch_source.add_argument("--stdin", action="store_true", dest="stdin_input", help="read a UTF-8 JSON event array from stdin")
    batch_source.add_argument("--from-file", type=Path, help="read a UTF-8 JSON event array from a file")
    batch.add_argument("--promote-required", action="store_true",
                       help="also promote all reviewed REQUIRED candidates of the current task; "
                            "advisory events stay unpromoted")
    configure_output(batch, "cognition_record")

    resolve = sub.add_parser("resolve-blocker", help="resolve an exact recorded blocker; robust UTF-8 text transports are supported")
    resolve.add_argument("text", nargs="?", help="exact blocker text for short shell-safe values")
    resolve.add_argument("--text", dest="text_option", help="alias for short exact blocker text")
    resolve.add_argument("--stdin", action="store_true", dest="stdin_input", help="read exact UTF-8 blocker text from stdin")
    resolve.add_argument("--from-file", type=Path, help="read exact UTF-8 blocker text from a file")
    resolve.add_argument("--json", action="store_true", dest="json_output")
    status = sub.add_parser("status", help="show compact cognition state")
    status.add_argument("--json", action="store_true", dest="json_output")
    checkpoint = sub.add_parser("checkpoint", help="classify current semantic journal for closeout; optionally promote required durable candidates explicitly")
    checkpoint.add_argument("--promote-required", action="store_true", help="promote every required durable candidate through knowledge remember, then re-run the checkpoint")
    checkpoint.add_argument("--represented-by", action="append", default=[], metavar="EVENT_ID=KNOWLEDGE_REF",
                            help="attest existing event is represented by exact active knowledge revision; no promotion")
    checkpoint.add_argument("--json", action="store_true", dest="json_output")

    tool_failure = sub.add_parser("tool-failure", help="record one observed external-tool failure; equivalent retry count is derived from the semantic journal")
    tool_failure.add_argument("--tool", required=True, help="tool/capability name, for example write or browser")
    tool_failure.add_argument("--operation", default="", help="short attempted operation label")
    tool_failure.add_argument("--error", required=True, help="stable error class/message from this failed attempt")
    tool_failure.add_argument("--importance", choices=("optional", "mandatory"), required=True)
    tool_failure.add_argument("--kind", choices=("infrastructure", "precondition", "environment", "tool", "unknown"), default="unknown", help="failure classification retained in provenance")
    tool_failure.add_argument("--verification-id", default="", metavar="RECORD|latest", help="optional failed verification record to bind to this failure")
    tool_failure.add_argument("--recovered", action="store_true",
                              help="link the latest consecutive failed/passed verify runs of the same command")
    tool_failure.add_argument("--recovered-by", metavar="RECORD|latest",
                              help="link an already successful verify run after the failed --verification-id")
    tool_failure.add_argument("--attempts", type=int, default=None, help="deprecated compatibility input; ignored because equivalent attempts are derived from recorded failure events")
    tool_failure.add_argument("--fallback", default="", help="available alternative path, if any")
    tool_failure.add_argument("--json", action="store_true", dest="json_output")


def _cognition_text(root: Path, args: argparse.Namespace) -> str:
    positional = str(getattr(args, "text", "") or "")
    optional = str(getattr(args, "text_option", "") or "")
    stdin_requested = bool(getattr(args, "stdin_input", False))
    from_file = getattr(args, "from_file", None)
    sources = [
        bool(positional.strip()),
        bool(optional.strip()),
        stdin_requested,
        from_file is not None,
    ]
    if sum(1 for selected in sources if selected) != 1:
        raise TaskStateError(
            "provide cognition text either positionally or with --text, or use exactly one of --stdin/--from-file; "
            "choose exactly one source, e.g. agent cognition finding 'Observed behavior'"
        )
    if stdin_requested:
        value = sys.stdin.read()
    elif from_file is not None:
        path = Path(from_file).expanduser()
        if not path.is_absolute():
            path = root / path
        path = path.resolve()
        if not path.is_file():
            raise TaskStateError(f"cognition --from-file is not a readable file: {path}")
        try:
            value = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise TaskStateError(f"cannot read cognition UTF-8 text from {path}: {exc}") from exc
    else:
        value = positional or optional
    if stdin_requested or from_file is not None:
        value = value.rstrip("\r\n")
    else:
        value = value.strip()
    if not value.strip():
        raise TaskStateError("cognition text source is empty")
    return value


_COGNITION_BATCH_KINDS = {
    "observation",
    "decision",
    "finding",
    "assumption",
    "requirement",
    "constraint",
    "open-question",
    "question",
    "evidence",
    "blocker",
}

_COGNITION_BATCH_STATE = {
    "decision": ("add_decisions", "decisions"),
    "finding": ("add_findings", "findings"),
    "assumption": ("add_assumptions", "assumptions"),
    "requirement": ("add_requirements", "requirements"),
    "constraint": ("add_constraints", "constraints"),
    "open-question": ("add_open_questions", "openQuestions"),
    "evidence": ("add_evidence", "evidence"),
    "blocker": ("add_blockers", "blockers"),
}


def _read_cognition_batch(root: Path, args: argparse.Namespace) -> list[dict]:
    stdin_requested = bool(getattr(args, "stdin_input", False))
    from_file = getattr(args, "from_file", None)
    if int(stdin_requested) + int(from_file is not None) != 1:
        raise TaskStateError("cognition batch requires exactly one of --stdin or --from-file")
    if stdin_requested:
        raw = args.batch_json if hasattr(args, "batch_json") else sys.stdin.read()
    else:
        path = Path(from_file).expanduser()
        if not path.is_absolute():
            path = root / path
        path = path.resolve()
        if not path.is_file():
            raise TaskStateError(f"cognition batch --from-file is not a readable file: {path}")
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise TaskStateError(f"cannot read cognition batch UTF-8 JSON from {path}: {exc}") from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TaskStateError(
            f"cognition batch input must be a JSON array. {exc.msg} at line {exc.lineno}, column {exc.colno}. "
            'Example: [{"kind":"observation","text":"Checked source"}]. No events recorded.'
        ) from exc
    if not isinstance(payload, list) or not payload:
        raise TaskStateError("cognition batch input must be a non-empty JSON array")
    if len(payload) > 100:
        raise TaskStateError("cognition batch accepts at most 100 semantic events per invocation")

    state = load_task_state(root)
    if state is None:
        raise TaskStateError("no task state exists; use begin or work start first")
    normalized: list[dict] = []
    seen_state_items: set[tuple[str, str]] = set()
    for index, raw_item in enumerate(payload):
        if not isinstance(raw_item, dict):
            raise TaskStateError(f"cognition batch item {index} must be an object")
        kind = str(raw_item.get("kind") or "").strip()
        if kind not in _COGNITION_BATCH_KINDS:
            raise TaskStateError(f"cognition batch item {index} has unsupported kind: {kind!r}")
        if kind == "question":
            kind = "open-question"
        text = str(raw_item.get("text") or "").strip()
        if not text:
            raise TaskStateError(f"cognition batch item {index} requires non-empty text")
        subject = str(raw_item.get("subject") or "").strip()
        if kind == "blocker" and subject:
            raise TaskStateError(f"cognition batch item {index}: blocker does not accept subject")
        source = str(raw_item.get("source") or "cognition.batch").strip() or "cognition.batch"
        compact = None
        if "compactKnowledge" in raw_item:
            from .knowledge_compact import validate_compact
            if not subject or kind in {"blocker", "observation"}:
                raise TaskStateError(f"cognition batch item {index}: compact knowledge requires promotable subject")
            try:
                compact = validate_compact(raw_item["compactKnowledge"])
            except ValueError as exc:
                raise TaskStateError(f"cognition batch item {index}: {exc}") from exc
        if kind != "observation":
            _arg_name, state_key = _COGNITION_BATCH_STATE[kind]
            dedupe_key = (state_key, text)
            if dedupe_key in seen_state_items or text in list(state.get(state_key, [])):
                raise TaskStateError(
                    f"cognition batch item {index} duplicates existing {kind} text; "
                    "batch capture must not silently collapse separate semantic events"
                )
            seen_state_items.add(dedupe_key)
        normalized.append({
            "kind": kind,
            "text": text,
            "subject": subject,
            "source": source,
            "compact": compact,
        })
    return normalized


def _record_cognition_batch(root: Path, args: argparse.Namespace) -> dict:
    items = _read_cognition_batch(root, args)
    state = load_task_state(root)
    assert state is not None
    task_id = str(state.get("taskId") or "")
    recorded: list[dict] = []
    warnings: list[dict] = []

    for item in items:
        kind = item["kind"]
        text = item["text"]
        subject = item["subject"]
        source = item["source"]
        if kind == "observation":
            event = append_event(
                root,
                task_id=task_id,
                kind="observation",
                text=text,
                subject=subject,
                metadata={"source": source, "capture": "batch",
                          "taskScope": list(state.get("scope", []))},
                created_at_utc=utc_now(),
            )
        else:
            arg_name, state_key = _COGNITION_BATCH_STATE[kind]
            kwargs = {arg_name: [text], "semantic_source": source}
            if subject and kind != "blocker":
                kwargs["semantic_subjects"] = {state_key: subject}
            if item.get("compact") is not None:
                kwargs["semantic_compact"] = item["compact"]
            before_events = int(journal_status(root, task_id)["events"])
            state = update_task(root, **kwargs)
            status = journal_status(root, task_id)
            if int(status["events"]) != before_events + 1 or not status["lastEvent"]:
                raise TaskStateError(f"cognition batch failed to preserve a distinct {kind} semantic event")
            event = status["lastEvent"]

        if subject and kind not in {"blocker", "observation"}:
            knowledge_kind = "open_question" if kind == "open-question" else kind
            warnings.extend(
                soft_contradictions(root, kind=knowledge_kind, text=text, subject=subject)
            )
        recorded.append({
            "id": event["id"],
            "kind": kind,
            "subject": subject or None,
            "source": source,
            "text": text,
        })

    final_state = load_task_state(root)
    assert final_state is not None
    counts: dict[str, int] = {}
    for item in recorded:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    return {
        "format": "agent-devtools-cognition-batch",
        "formatVersion": 1,
        "taskId": task_id,
        "recorded": recorded,
        "count": len(recorded),
        "byKind": dict(sorted(counts.items())),
        "knowledgeWarnings": warnings,
        "journal": journal_status(root, task_id),
        "status": final_state.get("status"),
    }


def _equivalent_failure_attempts(events: list[dict], fingerprint: str) -> int:
    """Count unresolved equivalent failure observations since the last successful fallback."""
    count = 0
    for event in events:
        metadata = event.get("metadata") if isinstance(event.get("metadata"), dict) else {}
        source = str(metadata.get("source") or "")
        if (
            source in {"verify.run", "verify.external"}
            and str(metadata.get("fallbackForFailureFingerprint") or "") == fingerprint
            and str(metadata.get("status") or "") == "pass"
        ):
            count = 0
            continue
        if (
            source == "cognition.tool-failure"
            and str(metadata.get("fingerprint") or "") == fingerprint
        ):
            count = 0 if metadata.get("recoveredBy") else count + 1
    return count


def _tool_failure_recovery(root: Path, args: argparse.Namespace) -> tuple[dict, dict]:
    state = load_task_state(root)
    if state is None:
        raise TaskStateError("no task state exists; use begin or work start first")
    tool = str(args.tool or "").strip()
    operation = str(args.operation or "").strip()
    error = str(args.error or "").strip()
    importance = str(args.importance or "").strip()
    failure_kind = str(getattr(args, "kind", "unknown") or "unknown").strip()
    fallback = str(args.fallback or "").strip()
    legacy_attempts = getattr(args, "attempts", None)
    verification_id = str(getattr(args, "verification_id", "") or "").strip()
    if not tool or not error:
        raise TaskStateError("tool-failure requires non-empty --tool and --error")

    task_id = str(state.get("taskId") or "")
    events = events_for_task(root, task_id)
    recovered_by = str(getattr(args, "recovered_by", "") or "").strip()
    if getattr(args, "recovered", False):
        if verification_id or recovered_by:
            raise TaskStateError("--recovered cannot be combined with explicit verification references")
        from .verification import verification_history
        pair = verification_history(root, limit=2)["records"]
        if (len(pair) != 2 or [r.get("status") for r in pair] != ["pass", "fail"]
                or any(r.get("verificationKind") != "executed-command" or r.get("fallbackFor") for r in pair)
                or not pair[0].get("command")
                or any(pair[0].get(k) != pair[1].get(k) for k in ("command", "cwd", "label"))):
            raise TaskStateError("--recovered requires consecutive failed then passed verify runs of the same "
                                 "command and label; review evidence before using explicit verification IDs")
        recovered_by, verification_id = (r["id"] for r in pair)
    linked_verification = None
    if verification_id:
        if verification_id == "latest":
            linked_verification = latest_verification(root)
            if linked_verification is None:
                raise TaskStateError("--verification-id latest requested, but no verification record exists")
        else:
            linked_verification = verification_record(root, verification_id)
        if str(linked_verification.get("status") or "").lower() != "fail":
            raise TaskStateError("tool-failure --verification-id must reference a failed verification record")
        actual_id = str(linked_verification.get("id") or "")
        if not any(
            str((event.get("metadata") or {}).get("recordId") or "") == actual_id
            for event in events
        ):
            raise TaskStateError("tool-failure --verification-id must belong to the current task")
        verification_id = actual_id

    fingerprint = hashlib.sha256("\0".join((tool, operation, error)).encode("utf-8")).hexdigest()[:16]
    if recovered_by:
        if not verification_id or state["status"] != "active":
            raise TaskStateError("--recovered-by requires an active task and a failed --verification-id")
        passed = latest_verification(root) if recovered_by == "latest" else verification_record(root, recovered_by)
        if not passed or passed.get("status") != "pass" or passed.get("verificationKind") != "executed-command":
            raise TaskStateError("--recovered-by requires a successful verify run")
        recovered_by = passed["id"]
        records = [event.get("metadata") or {} for event in events]
        positions = {row["recordId"]: i for i, row in enumerate(records)
                     if row.get("source") == "verify.run" and row.get("recordId")}
        if verification_id not in positions or positions.get(recovered_by, -1) <= positions[verification_id]:
            raise TaskStateError("recovery requires a later successful verify run in the same task")
        if passed.get("fallbackFor") or any(row.get("source") == "cognition.tool-failure" and
                (row.get("verificationId") == verification_id or row.get("recoveredBy") == recovered_by)
                for row in records):
            raise TaskStateError("verification already linked to a tool failure")
        if any(row.get("source") == "cognition.tool-failure" and row.get("fingerprint") == fingerprint
               for row in records[positions[recovered_by] + 1:]):
            raise TaskStateError("recovery predates another observation of this failure")

    attempts = _equivalent_failure_attempts(events, fingerprint) + 1
    retry_ceiling = 2
    ceiling_reached = attempts >= retry_ceiling
    retry_allowed = not ceiling_reached
    blocker = ""

    if recovered_by:
        if attempts > retry_ceiling:
            raise TaskStateError("retry ceiling already reached; use verify run --fallback-for")
        retry_allowed = False
        recommended = "recovered"
    elif retry_allowed:
        recommended = "retry-once"
    elif importance == "optional":
        recommended = "use-fallback" if fallback else "skip-optional-step"
    else:
        recommended = "use-fallback-and-resolve-blocker" if fallback else "stop-and-resolve-blocker"
        blocker = f"mandatory tool failure [{fingerprint}] {tool}" + (f"/{operation}" if operation else "") + f": {error}"
        state = update_task(root, add_blockers=[blocker])

    event = append_event(
        root,
        task_id=task_id,
        kind="observation",
        text=f"tool failure {tool}" + (f"/{operation}" if operation else "") + f" attempt {attempts}: {error}",
        metadata={
            "source": "cognition.tool-failure",
            "tool": tool,
            "operation": operation,
            "error": error,
            "failureKind": failure_kind,
            "fingerprint": fingerprint,
            "importance": importance,
            "attempts": attempts,
            "attemptsSource": "semantic-journal",
            "legacyAttemptsIgnored": legacy_attempts,
            "retryCeiling": retry_ceiling,
            "retryCeilingReached": ceiling_reached,
            "fallback": fallback,
            "verificationId": verification_id or None,
            "recoveredBy": recovered_by or None,
            "blocking": bool(blocker),
        },
        created_at_utc=utc_now(),
    )

    try:
        profile_id = load_profile(root).profile_id
    except ProfileError:
        profile_id = ""

    next_commands: list[str] = []
    if blocker and fallback:
        next_commands.append(f"agent verify run --fallback-for {fingerprint} -- <fallback-command>")
    elif blocker:
        next_commands.append("agent cognition resolve-blocker --stdin")
    elif ceiling_reached and not recovered_by and profile_id == "research":
        next_commands.extend(["agent verify research", "agent cognition checkpoint", "agent work complete"])
    elif ceiling_reached and not recovered_by:
        next_commands.extend(["agent cognition checkpoint", "agent work complete"])

    return {
        "format": "agent-devtools-tool-failure-recovery",
        "formatVersion": 2,
        "eventId": event["id"],
        "tool": tool,
        "operation": operation,
        "error": error,
        "failureKind": failure_kind,
        "fingerprint": fingerprint,
        "verificationId": verification_id or None,
        "recoveredBy": recovered_by or None,
        "importance": importance,
        "attempts": attempts,
        "attemptsSource": "semantic-journal",
        "legacyAttemptsIgnored": legacy_attempts,
        "retryCeiling": retry_ceiling,
        "retryAllowed": retry_allowed,
        "blocking": bool(blocker),
        "blocker": blocker or None,
        "fallback": fallback or None,
        "recommendedAction": recommended,
        "progressPreserved": True,
        "nextCommands": next_commands,
        "policy": "Record each observed failure once. Retry accounting is derived from equivalent unresolved failure fingerprints; a successful bound fallback resets that fingerprint's retry count.",
    }, state


def _promote_checkpoint_required(root: Path, promoted: list[dict]) -> dict:
    """One canonical promotion path for an explicitly reviewed current task."""
    before = semantic_checkpoint(root)
    if any(item.get("representationReview") for item in before["requiredPromotions"]):
        raise TaskStateError("stale knowledge representation; re-attest exact current revision before promotion")
    for item in before["requiredPromotions"]:
        promoted.append(remember_knowledge(root, event_id=str(item["eventId"])))
    after = semantic_checkpoint(root) if promoted else before
    return {**after, "promotion": {
        "mode": "required-explicit",
        "beforeRequired": len(before["requiredPromotions"]),
        "promoted": [record["id"] for record in promoted],
    }}


def _batch_promotion(root: Path, payload: dict) -> int:
    # Capture has already succeeded. Never tell the caller to replay the batch
    # after a partial promotion: the journal is the source of truth.
    promoted: list[dict] = []
    try:
        report = _promote_checkpoint_required(root, promoted)
        pending = len(report["requiredPromotions"])
        payload["promotion"] = {
            **report["promotion"], "status": "pending" if pending else "ok",
            "remainingRequired": pending,
        }
        code = 1 if pending else 0
    except (TaskStateError, SemanticJournalError, KnowledgeError, VerificationError, OSError, ValueError) as exc:
        payload["promotion"] = {
            "mode": "required-explicit", "status": "blocked",
            "promoted": [record["id"] for record in promoted],
            "error": str(exc),
        }
        code = 2
    payload["captureCommitted"] = True
    if code:
        payload["promotion"]["nextCommand"] = "agent cognition checkpoint"
    return code


def main_cognition(root: Path, args: argparse.Namespace) -> int:
    try:
        if args.cognition_command == "batch":
            payload = _record_cognition_batch(root, args)
            code = _batch_promotion(root, payload) if getattr(args, "promote_required", False) else 0
            if args.json_output:
                emit(args, payload)
            else:
                by_kind = " · ".join(f"{kind}={count}" for kind, count in payload["byKind"].items())
                print(f"recorded: {payload['count']} cognition events" + (f" · {by_kind}" if by_kind else ""))
                for warning in payload.get("knowledgeWarnings", []):
                    print(f"KNOWLEDGE WARNING {warning['recordId']} · {warning['subject']} · {warning['statement']}")
                if "promotion" in payload:
                    promotion = payload["promotion"]
                    print(f"Required promotion: {promotion['status']} · promoted={len(promotion['promoted'])}")
                    if promotion.get("error"):
                        print(f"Promotion error: {promotion['error']}")
                    if code:
                        print("Capture committed; do not replay batch. Next: agent cognition checkpoint")
            return code
        if args.cognition_command == "tool-failure":
            payload, state = _tool_failure_recovery(root, args)
            payload["instructionCues"] = [instruction_cue("failure")]
            if not payload["recoveredBy"] and payload["attempts"] >= payload["retryCeiling"]:
                from .. import cues
                payload["opportunities"] = cues.guidance_opportunities(root, {}, ["failure.repeated"])
                if not args.json_output:
                    cues.display(payload, rules=False)
            if not args.json_output:
                print(render_instruction(payload["instructionCues"][0]))
            if args.json_output:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(f"Tool failure: {payload['tool']} · attempts={payload['attempts']}/{payload['retryCeiling']} · kind={payload['failureKind']} · importance={payload['importance']} · action={payload['recommendedAction']} · fingerprint={payload['fingerprint']}")
                if payload.get("legacyAttemptsIgnored") is not None:
                    print("Note: --attempts is deprecated and ignored; equivalent attempts are derived from the semantic journal.")
                if payload.get("verificationId"):
                    print(f"Linked verification: {payload['verificationId']}")
                if payload["recoveredBy"]:
                    print("Recovered by verify run:", payload["recoveredBy"])
                elif payload["retryAllowed"]:
                    print("Next: retry this exact tool/action at most once.")
                elif payload["importance"] == "optional":
                    print("Retry ceiling reached. Do not loop; use the fallback or skip this optional step.")
                    if payload["fallback"]:
                        print(f"Fallback: {payload['fallback']}")
                    print("Preserve completed findings/evidence and continue the canonical lifecycle.")
                else:
                    print("Retry ceiling reached. Mandatory step is now a blocker.")
                    if payload["fallback"]:
                        print(f"Fallback: {payload['fallback']}")
                    print(f"Blocker: {payload['blocker']}")
                for command in payload["nextCommands"]:
                    print(f"Next command: {command}")
            return 1 if payload["blocking"] else 0
        if args.cognition_command == "checkpoint":
            if getattr(args, "represented_by", []):
                attest_representations(root, args.represented_by)
            promoted = []
            if bool(getattr(args, "promote_required", False)):
                payload = _promote_checkpoint_required(root, promoted)
            else:
                payload = semantic_checkpoint(root)
            from .context_recovery import boundary_receipt
            payload["contextRecovery"] = boundary_receipt(root)
            payload["guidance"] = {
                "requiredAction": bool(payload["requiredPromotions"]),
                "advisoryOnly": bool(payload["advisoryCandidates"]) and not bool(payload["requiredPromotions"]),
                "promotionNeeded": bool(payload["requiredPromotions"] or payload["advisoryCandidates"]),
                "sessionOnly": len(payload.get("sessionOnlyEvents", [])),
                "routineRule": "Do not call agent knowledge promote manually; use --subject during cognition and let checkpoint classify durable candidates.",
                "nextCommands": (
                    ["agent cognition checkpoint --promote-required", "agent work complete"]
                    if payload["requiredPromotions"]
                    else ["agent work complete"]
                ),
            }
            if args.json_output:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(
                    f"Semantic checkpoint: events={payload['events']} · "
                    f"required={len(payload['requiredPromotions'])} · "
                    f"advisory={len(payload['advisoryCandidates'])} · "
                    f"session-only={len(payload.get('sessionOnlyEvents', []))}"
                )
                if promoted:
                    for record in promoted:
                        print(f"PROMOTED {record['kind']} · {record['subject']} · {record['id']}")
                for diagnostic in payload.get("representationDiagnostics", []):
                    print(f"STALE REPRESENTATION {diagnostic['eventId']} · {diagnostic['knowledgeRef']}")
                for item in payload["requiredPromotions"]:
                    print(f"REQUIRED {item['kind']} · {item['subject']} · {item['text']}")
                for item in payload["advisoryCandidates"]:
                    print(f"REVIEW {item['kind']} · {item['subject']} · {item['text']}")
                for item in payload.get("possibleStaleCognition", []):
                    print(f"STALE? {item['kind']} · {item['olderSubject']} -> {item['newerSubject']} · {item['olderText']} -> {item['newerText']}")
                if payload["requiredPromotions"]:
                    print("Next:")
                    if any(item.get("representationReview") for item in payload["requiredPromotions"]):
                        print("  re-attest corrected exact revision with checkpoint --represented-by EVENT_ID=KNOWLEDGE_REF")
                    print("  review REQUIRED candidates")
                    print("  agent cognition checkpoint --promote-required")
                    print("  agent work complete")
                elif payload["advisoryCandidates"]:
                    print("Advisory candidates do not block completion.")
                    for item in payload["advisoryCandidates"]:
                        print(f"  optional durable candidate: agent knowledge remember {item['eventId']}")
                    print("Next: agent work complete")
                else:
                    print("Durable knowledge: no promotion needed.")
                    if payload.get("sessionOnlyEvents"):
                        print(f"  {len(payload['sessionOnlyEvents'])} semantic event(s) remain session-only by design.")
                    print("Next: agent work complete")
                print("Routine rule: Do not call `agent knowledge promote` manually; record reusable cognition with --subject and let checkpoint classify it.")
            return 0 if payload["clean"] else 1
        subject = str(getattr(args, "subject", "") or "").strip()
        semantic_text = ""
        if args.cognition_command != "status":
            semantic_text = _cognition_text(root, args)
        if args.cognition_command == "status":
            state = load_task_state(root)
            if state is None:
                raise TaskStateError("no task state exists; use work start or task start first")
        elif args.cognition_command == "observation":
            state = load_task_state(root)
            if state is None:
                raise TaskStateError("no task state exists; use work start or task start first")
            append_event(
                root,
                task_id=str(state.get("taskId") or ""),
                kind="observation",
                text=semantic_text,
                subject=subject,
                metadata={"source": "cognition.observation", "taskScope": list(state.get("scope", []))},
                created_at_utc=utc_now(),
            )
        else:
            kwargs = {}
            subject_key = None
            if args.cognition_command == "decision":
                kwargs["add_decisions"], subject_key = [semantic_text], "decisions"
            elif args.cognition_command == "finding":
                kwargs["add_findings"], subject_key = [semantic_text], "findings"
            elif args.cognition_command == "assumption":
                kwargs["add_assumptions"], subject_key = [semantic_text], "assumptions"
            elif args.cognition_command == "constraint":
                kwargs["add_constraints"], subject_key = [semantic_text], "constraints"
            elif args.cognition_command == "requirement":
                kwargs["add_requirements"], subject_key = [semantic_text], "requirements"
            elif args.cognition_command == "open-question":
                kwargs["add_open_questions"], subject_key = [semantic_text], "openQuestions"
            elif args.cognition_command == "evidence":
                kwargs["add_evidence"], subject_key = [semantic_text], "evidence"
            elif args.cognition_command == "blocker":
                kwargs["add_blockers"] = [semantic_text]
            elif args.cognition_command == "resolve-blocker":
                kwargs["resolve_blockers"] = [semantic_text]
            if subject and subject_key:
                kwargs["semantic_subjects"] = {subject_key: subject}
            compact = _compact_arguments(args)
            if compact is not None:
                kwargs["semantic_compact"] = compact
            state = update_task(root, **kwargs)
    except (TaskStateError, SemanticJournalError, KnowledgeError, VerificationError) as exc:
        print(f"agent cognition: {exc}")
        return 2
    kind_map = {"open-question": "open_question"}
    knowledge_kind = kind_map.get(args.cognition_command, args.cognition_command)
    warnings = soft_contradictions(root, kind=knowledge_kind, text=semantic_text, subject=subject) if subject and args.cognition_command not in {"status", "resolve-blocker", "blocker", "observation"} else []
    payload = {
        "format": "agent-devtools-cognition", "formatVersion": 3,
        "taskId": state.get("taskId"), "status": state.get("status"),
        "decisions": state.get("decisions", []), "findings": state.get("findings", []),
        "assumptions": state.get("assumptions", []), "requirements": state.get("requirements", []),
        "constraints": state.get("constraints", []),
        "openQuestions": state.get("openQuestions", []), "evidence": state.get("evidence", []), "blockers": state.get("blockers", []),
        "nextAction": state.get("nextStep", ""), "subject": subject or None, "knowledgeWarnings": warnings,
        "journal": journal_status(root, str(state.get("taskId") or "")),
    }
    if args.json_output:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        if args.cognition_command == "status":
            print(f"Cognition: task={payload['taskId']} status={payload['status']}")
            for key, title in (("decisions","decisions"),("findings","findings"),("assumptions","assumptions"),("requirements","requirements"),("constraints","constraints"),("openQuestions","open questions"),("evidence","evidence"),("blockers","blockers")):
                values = payload[key]
                if values:
                    print(f"{title}: " + "; ".join(values))
        else:
            label = args.cognition_command
            if subject:
                label += f" · {subject}"
            print(f"recorded: {label}")
        for warning in payload.get("knowledgeWarnings", []):
            print(f"KNOWLEDGE WARNING {warning['recordId']} · {warning['subject']} · {warning['statement']}")
    return 0


def configure_begin_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--goal", help="new work goal; omit to resume the active task")
    parser.add_argument("--continue-last", action="store_true",
                        help="start fresh from the completed task scope, constraints and acceptance criteria")
    parser.add_argument("--profile", help="compatibility hint only; must match the already-selected workspace profile")
    parser.add_argument("--scope", action="append", default=[])
    parser.add_argument("--constraint", action="append", default=[])
    parser.add_argument("--done", action="append", default=[])
    parser.add_argument("--next-action", default="")
    parser.add_argument("--alignment-pending", action="store_true")
    parser.add_argument("--replace", action="store_true")
    parser.add_argument("--handoff", type=Path, default=None)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--budget", type=int, default=1400)
    parser.add_argument("--no-context", action="store_true")
    parser.add_argument("--recover-context", action="store_true", help="explicitly rebuild experimental protected working set after context loss")
    configure_output(parser, "task_begin")


def _render_begin_knowledge(projection: dict, *, brief=False) -> None:
    from .agent_context_view import render_item
    primary = projection.get("knowledge", [])
    related = projection.get("possiblyRelated", [])
    catalogue = projection.get("entryCatalogue", [])
    diagnostics = projection.get("knowledgeDiagnostics", [])
    if not primary and not any(w.startswith("KNOWLEDGE_INSUFFICIENT:") for w in diagnostics):
        print("  durable context: none selected (selection details unavailable)")
    for warning in diagnostics:
        if warning.startswith("PROJECTION_LIMIT:"):
            continue  # The numerical budget omission below is more specific.
        print(f"  {warning}")
    coverage = projection.get("knowledgeCoverage", {})
    if coverage.get("markdownRecords") and (not brief or
            coverage.get("markdownFilesWithKnowledge") != coverage.get("markdownFiles")):
        print(f"  sources: JSON={coverage['jsonRecords']}; Markdown={coverage['markdownRecords']} "
              f"records in {coverage['markdownFilesWithKnowledge']}/{coverage['markdownFiles']} files")
    facts = projection.get("retrievalDiagnostics", {})
    embedding = facts.get("embeddings")
    if embedding:
        parts = [embedding["status"]]
        if embedding.get("queryRoute"):
            parts.append(" → ".join(f"{r['provider']}/{r['backend']} {r['status']}" for r in embedding["queryRoute"]))
        if embedding.get("reason"):
            parts.append(embedding["reason"])
        if "cached" in embedding:
            parts.append(f"{embedding['cached']}/{embedding['records']} cached")
        if embedding["status"] == "ready":
            if embedding.get("ranking") == "hybrid":
                parts.append("hybrid")
            parts.append(f"{embedding.get('relatedDelivered', 0)} vector-backed leads")
        else:
            parts.append("using standard retrieval")
        if embedding.get("refresh"):
            parts.append("refresh " + embedding["refresh"])
        print("  embeddings:", " · ".join(parts))
    if facts.get("aliasScopesUsed"):
        print("  query aliases (derived scope, not task declaration): " + ", ".join(facts["aliasScopesUsed"]))
    groups = [(primary, "durable context"), (related, "possibly related (weaker cues)")]
    order = (embedding or {}).get("readingOrder")
    if order and order != [row["id"] for row in primary + related]:
        by_id = {row["id"]: (row, label) for rows, label in groups for row in rows}
        if sorted(order) == sorted(by_id) and len(by_id) == len(primary) + len(related):
            groups = []
            for key in order:
                row, label = by_id[key]
                if not groups or groups[-1][1] != label:
                    groups.append(([], label))
                groups[-1][0].append(row)
    groups.append((catalogue, "active catalogue (applicability not established)"))
    for rows, label in groups:
        if rows:
            if not brief or label != "durable context" or order:
                print(f"  {label}: {len(rows)}")
            for item in rows:
                print(render_item(item, concise_source=True))
                if label == "durable context" and item.get("mode") == "cue":
                    matches = [r for r in item.get("reason", []) if r.startswith(("scope:", "applicability:", "path:", "reference:", "subject:", "terms:"))]
                    if brief:
                        matches = [r for r in matches if not r.startswith("terms:")]
                    if matches:
                        print("  match: " + "; ".join(matches[:2]))
                    # Only one concise provenance explanation; detailed
                    # evidence remains in the structured projection.
                    admission = next((r for r in item.get("reason", []) if r.startswith("admission:primary:")), None)
                    if admission and not brief:
                        print("  " + admission)
                if label == "possibly related (weaker cues)":
                    # Show why a weak cue was delivered, not a claim of relevance.
                    matches = [r for r in item.get("reason", []) if r.startswith(("related:", "applicability:"))]
                    if matches:
                        print("  match: " + "; ".join(matches))
    omitted_count = (projection.get("omitted", {}).get("contextBudget", 0)
                     + projection.get("entryCatalogueOmitted", 0))
    if omitted_count:
        print(f"  budget omitted {omitted_count} candidate/catalogue record(s).")
    if any(item.get("mode") != "full" for item in [*primary, *related, *catalogue]):
        print("  Expand a cue: context expand <id> (or displayed alias).")


def main_begin(root: Path, args: argparse.Namespace) -> int:
    from .knowledge_inventory import begin_inventory_view
    from ..core.config_view import config_view
    with config_view(), begin_inventory_view():
        return _main_begin(root, args)


def _main_begin(root: Path, args: argparse.Namespace) -> int:
    from .. import projects
    try:
        try:
            project, related = projects.config(root)
        except (ValueError, OSError) as exc:
            raise WorkEntryError(str(exc)) from exc
        current_profile = load_profile(root)
        profile_hint = str(getattr(args, "profile", "") or "").strip()
        if profile_hint and profile_hint != current_profile.profile_id:
            raise WorkEntryError(
                f"profile is already {current_profile.profile_id}; do not change it through begin. "
                "Use bootstrap/profile only when project intent itself changes."
            )
        recover_context = bool(getattr(args, "recover_context", False))
        if recover_context and args.no_context:
            raise WorkEntryError("--recover-context cannot be combined with --no-context")
        entry = enter_work(
            root,
            goal=args.goal,
            continue_last=getattr(args, "continue_last", False),
            scope=args.scope,
            constraints=args.constraint,
            definition_of_done=args.done,
            next_action=args.next_action,
            alignment_pending=bool(args.alignment_pending),
            replace=bool(args.replace),
            handoff=args.handoff,
            force=bool(args.force),
            budget=args.budget,
            include_context=False,
        )
        task = entry.get("task") if isinstance(entry.get("task"), dict) else {}
        projection = None
        recovered_context = None
        transferred_history = (entry.get("handoff") or {}).get("semanticHistory") or {}
        if recover_context:
            if entry.get("action") == "handoff-resumed" and transferred_history.get("status") != "merged":
                recovered_context = {"format": "agent-devtools-context-sanitation", "formatVersion": 1,
                                     "status": "blocked", "changesHostContext": False,
                                     "errors": ["legacy handoff did not establish semantic history coverage; recover missing context separately"]}
            else:
                recovered_context = prepare_context(root, budget=args.budget, sanitation={"include_preview": True})
        elif not args.no_context:
            projection = prepare_context(
                root,
                task=str(task.get("goal") or args.goal or "").strip() or None,
                stage="orient",
                scope=task.get("scope", []) or args.scope,
                budget=args.budget,
                entry_catalogue=True, include_domains=True,
            )
        canonical_routine = ["begin", "work", "checkpoint", "complete"]
        resumed_active = entry.get("action") == "resumed" and not str(args.goal or "").strip()
        recovery = {
            "mode": "active-task-resume" if resumed_active else "normal-entry",
            "interruptionSafe": bool(resumed_active),
            "conversationMemoryAuthoritative": False,
            "projectStateAuthoritative": True,
            "canonicalRecoveryCommand": "agent begin",
        }
        if not args.no_context:
            from .context_recovery import boundary_receipt, continuation_brief
            if task.get("continuedFrom"):
                recovery["previousTask"] = continuation_brief(root, task["continuedFrom"])
            recovery["receipt"] = boundary_receipt(root, inspect_pending=recovered_context is None)
        normal_commands = ["agent cognition"]
        if current_profile.profile_id == "research":
            normal_commands.append("agent verify research")
        elif current_profile.verification_mode == "check":
            normal_commands.append("agent work complete")
        else:
            normal_commands.append("agent verify run")
        normal_commands.extend(["agent cognition checkpoint", "agent work complete"])
        normal_commands = list(dict.fromkeys(normal_commands))
        normal_surface = {
            "mode": "canonical-surface",
            "profile": current_profile.profile_id,
            "commands": normal_commands,
            "advancedPrimitives": [
                "agent task update",
                "agent work enter",
                "agent work finish",
                "agent knowledge promote",
                "agent checkpoint create",
                "agent resume",
            ],
            "rule": "Use normal commands for routine work; do not explore advanced primitives unless debugging, compatibility, or explicit recovery requires them.",
        }
        payload = {
            "format": "agent-devtools-work-ritual-begin",
            "formatVersion": 3,
            "lifecycle": "agent-work-lifecycle",
            "canonicalRoutine": canonical_routine,
            "ritual": canonical_routine,
            "entry": entry,
            "knowledge": knowledge_status(root),
            "contextProjection": projection,
            "nextAction": task.get("nextStep") or "continue the current work item",
            "recovery": recovery,
            "normalSurface": normal_surface,
        }
        from .guidance import observe
        guidance = observe(root, stage="begin", task=task, git=(entry.get("brief") or {}).get("git"),
                           entry_action=entry.get("action", ""),
                           knowledge_fingerprint=(projection or {}).get("knowledgeRevisionFingerprint"),
                           include_knowledge=not args.no_context,
                           lexical_diagnostics=((projection or {}).get("retrievalDiagnostics") or {}).get("lexicalAnalysis"),
                           projection=projection or {})
        if guidance.get("bestPractices"):
            payload["configurationReview"] = guidance["bestPractices"]
        if guidance["hints"] or guidance["diagnostics"] or guidance["omitted"]:
            payload["guidance"] = guidance
        linked = {ref.split(":")[1] for item in (projection or {}).get("knowledge", [])
                  for ref in item.get("references", []) if ref.startswith("project:")}
        from .. import cues
        routing = cues.scan(root, entry, current_profile.profile_id, guidance, linked=linked,
                            include_rules=not args.no_context, domains=(projection or {}).get("domainCues", []))
        payload["instructionCues"] = routing.pop("instructionCues")
        routing["agentJudgment"] = cues.AGENT_JUDGMENT
        payload["cueReview"] = routing
        if not args.no_context:
            from .. import shared
            from ..core import maiden_findings
            selected = {row["id"] for group in ("knowledge", "possiblyRelated")
                        for row in (projection or {}).get(group, []) if row.get("id")}
            maiden_findings.attach(payload, root, selected, begin=True)
            args.maiden_count = len(payload.get("maidenFindings", []))
            advice = shared.entry(root, project, str(task.get("goal") or ""))
            if advice:
                payload["sharedKnowledge"] = advice
            from ..core.user_runtime import offer
            suggestion = offer(root, advice or {})
            if suggestion:
                payload["runtimeOffer"] = suggestion
        from ..core.runtime_decisions import decision
        question = decision(root, getattr(args, "runtime_target", None))
        if question:
            payload["userDecision"] = question
        if linked - set(related):
            payload["undeclaredProjects"] = sorted(linked - set(related))
        if project:
            payload["projects"] = projects.on_begin(root, project, related)
            if not args.no_context and "warning" not in payload["projects"]:
                from .. import bbs
                notices = bbs.notify(project)
                if notices:
                    payload["bbs"] = notices
        if recovered_context is not None:
            payload["recoveredContext"] = recovered_context
    except (TaskStateError, WorkEntryError, KnowledgeError, ContextProjectionError) as exc:
        print(f"agent begin: {exc}", file=sys.stderr)
        return 2
    if not args.json_output and task.get("continuedFrom"):
        print(f"Previous task: context rehydrate {task['continuedFrom']}")
        history = recovery.get("previousTask", {})
        if history.get("status") == "historical":
            print("  Historical goal:", history["goal"])
            if history["reviewNote"]:
                print("  Previous review (recheck):", history["reviewNote"])
            for decision in history["decisions"]:
                print("  Previous decision:", decision)
        elif history:
            print("  Previous snapshot unavailable. Verify against current sources.")
        for field in ("scope", "constraints", "definitionOfDone"):
            for value in task.get(field, []):
                print(f"  {field}: {value}")
    verbose = not args.json_output and is_verbose(root)
    brief = (not verbose and entry["action"] == "started" and entry["alignmentReady"]
             and not task.get("continuedFrom") and not args.handoff and not getattr(args, "recover_context", False))
    if args.json_output:
        emit(args, payload)
    elif not verbose:
        context_summary = "off" if projection is None else str(projection.get("selectedRecords", 0))
        print(
            f"BEGIN: {entry['action']} · "
            f"alignment={'ready' if entry['alignmentReady'] else 'pending'} · "
            f"knowledge={payload['knowledge']['records']} · context={context_summary}"
        )
        if question:
            print("  " + question["instruction"])
        if projection is not None:
            _render_begin_knowledge(projection, brief=brief)
        if payload["recovery"]["mode"] == "active-task-resume":
            print("  interruption recovery: active task resumed from project state")
            print("  project task state is authoritative; do not reconstruct progress from chat memory")
        if not entry["alignmentReady"]:
            print("  Next: resolve material gaps with the user before implementation. See work align --help.")
        if payload["nextAction"] != "continue the current work item":
            print(f"  next: {payload['nextAction']}")
    else:
        print(
            f"BEGIN: {entry['action']} · "
            f"alignment={'ready' if entry['alignmentReady'] else 'pending'} · "
            f"knowledge={payload['knowledge']['records']}"
        )
        if question:
            print("  " + question["instruction"])
        if projection is not None:
            _render_begin_knowledge(projection)
        if payload["recovery"]["mode"] == "active-task-resume":
            print("  interruption recovery: active task resumed from project state")
            print("  project task state is authoritative; do not reconstruct progress from chat memory")
        print(f"  next: {payload['nextAction']}")
        print("  normal surface: " + " -> ".join(payload["normalSurface"]["commands"]))
        print("  advanced primitives are not routine: " + ", ".join(payload["normalSurface"]["advancedPrimitives"]))
        print("  canonical routine: work -> checkpoint -> complete")
    if not args.json_output:
        for row in payload["instructionCues"]:
            print(render_instruction(row))
        review = payload["cueReview"]
        if brief:
            review = {**review, "agentJudgment": "DevTools has no built-in AI. Verify hints and tune search. English for tools, user language for replies/docs."}
        cues.display(review)
        _render_guidance(payload.get("guidance"))
        receipt = payload["recovery"].get("receipt") or {}
        if transferred_history.get("status") == "not-included-legacy":
            print("  recovery: legacy handoff did not include semantic history")
        if receipt.get("pendingTaskBoundaries"):
            pending = receipt.get("pendingRelevance", {})
            for row in pending.get("related", []):
                print(f"  recovery: {row['relation']} · {row['goal']} · {row['reference']}")
                if row.get('acceptanceReview') == 'pending':
                    print("    user acceptance pending")
                if row.get('blockerCount'):
                    print(f"    archived blockers: {row['blockerCount']}")
            counts = pending.get("counts", {})
            remaining = receipt['pendingTaskBoundaries'] - len(pending.get('related', []))
            if remaining:
                print(f"  recovery: {remaining} other archived task(s); unknown={counts.get('unknown', 0)}, not evaluated={pending.get('notEvaluated', 0)}; context sanitize --preview if needed")
        elif receipt.get("status") == "unavailable" and receipt.get("reason") != "no valid current task":
            print(f"  recovery: unavailable ({receipt.get('reason')}); do not assume context is complete")
        if recovered_context is not None:
            print(json.dumps(recovered_context, ensure_ascii=False, separators=(",", ":")))
    if not args.json_output and payload.get("undeclaredProjects"):
        print("  Review projectId and relatedProjects for references to: " + ", ".join(payload["undeclaredProjects"]))
    if not args.json_output and payload.get("maidenFindings"):
        from ..core import maiden_findings
        maiden_findings.display(payload)
    if not args.json_output and payload.get("maidenUnread"):
        print(f"  MAIDEN: {payload['maidenUnread']} unread suggestions · maiden suggestions")
    if not args.json_output and payload.get("runtimeOffer"):
        print("  " + payload["runtimeOffer"])
    if not args.json_output and payload.get("sharedKnowledge"):
        shared.display(payload["sharedKnowledge"])
    if project and not args.json_output:
        if payload.get("bbs"):
            bbs.display(payload["bbs"])
        info = payload["projects"]
        if "warning" in info:
            print("  registry warning: " + info["warning"])
        for name, row in info.get("related", {}).items():
            print(f"  project {name} ({row['relation']}): {row['status']}")
    return 2 if recovered_context is not None and recovered_context.get("status") != "ok" else 0


def configure_work_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="work_command", required=True)
    enter = sub.add_parser("enter", help="advanced lifecycle primitive; routine agents should use top-level begin")
    enter.add_argument("--goal")
    enter.add_argument("--scope", action="append", default=[])
    enter.add_argument("--constraint", action="append", default=[])
    enter.add_argument("--done", action="append", default=[])
    enter.add_argument("--next-action", default="")
    alignment_mode = enter.add_mutually_exclusive_group()
    alignment_mode.add_argument("--no-material-gaps", action="store_true", help="explicitly confirm the routine fast path; retained for compatibility")
    alignment_mode.add_argument("--alignment-pending", action="store_true", help="keep a new task pending for explicit material-gap assessment")
    enter.add_argument("--replace", action="store_true")
    enter.add_argument("--handoff", type=Path, default=None)
    enter.add_argument("--force", action="store_true", help="allow divergent restore only with --handoff")
    enter.add_argument("--budget", type=int, default=1400)
    enter.add_argument("--no-context", action="store_true")
    enter.add_argument("--json", action="store_true", dest="json_output")

    start = sub.add_parser("start", help="start work and emit an orientation briefing")
    start.add_argument("--goal", required=True)
    start.add_argument("--scope", action="append", default=[])
    start.add_argument("--constraint", action="append", default=[])
    start.add_argument("--done", action="append", default=[])
    start.add_argument("--next-action", default="")
    start.add_argument("--replace", action="store_true")
    start.add_argument("--budget", type=int, default=1400)
    start.add_argument("--json", action="store_true", dest="json_output")

    align = sub.add_parser("align", help="resolve material task gaps before substantial execution")
    action = align.add_mutually_exclusive_group(required=True)
    action.add_argument("--gap", action="append", default=[], help="material ambiguity that is expensive to get wrong; repeat as needed")
    action.add_argument("--user-approved", action="store_true", help="record explicit user approval after clarification")
    action.add_argument("--no-material-gaps", action="store_true", help="frictionless fast path when the task is already sufficiently specified; no user turn is required")
    align.add_argument("--proposal", default="", help="recommended concrete option(s) presented to the user")
    align.add_argument("--interpretation", default="", help="agent interpretation of the expected result and boundaries")
    align.add_argument("--ui-scenario", default="", help="optional user journey when the task changes UI")
    align.add_argument("--ui-entry-point", default="", help="where the user expects to start")
    align.add_argument("--ui-interaction", default="", help="primary actions and feedback")
    align.add_argument("--ui-risks", default="", help="UX ambiguities, extra steps and contextual risks")
    align.add_argument("--summary", default="", help="approval/resolution summary; optional for --no-material-gaps")
    align.add_argument("--json", action="store_true", dest="json_output")

    status = sub.add_parser("status", help="show cognition + context + check-plan briefing")
    status.add_argument("--budget", type=int, default=1400)
    status.add_argument("--before", type=Path, default=None)
    status.add_argument("--no-context", action="store_true")
    configure_output(status, "task_status")

    complete = sub.add_parser("complete", help="reuse current check evidence or verify, then finish")
    complete.epilog = (
        "For configured development suites use agent check run --profile affected while working, "
        "or let work complete perform the needed checks. Do not separately repeat a current check. "
        "Raw verify run evidence is not a native check report."
    )
    complete.add_argument("--summary")
    complete.add_argument("--suggest-practice", nargs=3, metavar=("SUBJECT", "STATEMENT", "EVIDENCE"),
                          help="save a pending user-local suggestion only after successful completion")
    complete.add_argument("--used-knowledge", action="append", default=[], metavar="REF",
                          help="repeat for durable facts actually used (ID, knowledge reference or task alias)")
    complete.add_argument("--knowledge-review", choices=("updated", "unchanged", "pending"),
                          help="explicit durable-knowledge review outcome (required)")
    complete.add_argument("--acceptance-review", choices=("accepted", "pending", "not-applicable"),
                          help="user-visible acceptance outcome; pending for untested/delegated scenarios (required)")
    complete.add_argument("--review-note", default="",
                          help="specific evidence, reason or delegated-test reference (required)")
    complete.add_argument("--no-change", action="store_true", help="close a read-only task with unchanged project snapshot and no suite PASS claim")
    complete.add_argument("--no-cache", action="store_true", help="force selected checks to execute even when current PASS exists")
    complete.add_argument("--resume", action="store_true", help="resume compatible development verification chunks")
    complete.add_argument("--verify", action="store_true", help="execute the command after `--` before adaptive completion")
    complete.add_argument("--verify-label", default="completion-command", help="label for the explicit completion command")
    complete.add_argument("--verify-timeout", type=float, default=None, help="optional timeout for the explicit completion command")
    complete.add_argument("--verify-output-limit", type=int, default=1600, help="captured preview characters per stream for the explicit completion command")
    configure_output(complete, "task_complete")
    complete.add_argument("verify_argv", nargs=argparse.REMAINDER, help="command argv after `--`; executed directly without a shell")

    finish = sub.add_parser("finish", help="advanced no-execution primitive; routine agents should use work complete (checkpoint is automatic)")
    finish.add_argument("--summary")
    finish.add_argument("--json", action="store_true", dest="json_output")

    report = sub.add_parser("report", help="read-only consolidated projection of task outcome, verification and knowledge state")
    configure_output(report, "task_report")


def _maintenance_text(maintenance: dict, review=None) -> str:
    rows = maintenance.get('candidates', [])
    if review:
        by_id = {r["knowledgeId"]: r for r in rows}
        rows = [by_id[r["knowledgeId"]] for r in review["items"]]
    grouped = {}
    for row in rows[:4]:
        reason = ", ".join(r["kind"] + ("[file fallback]" if r.get("granularity") == "file"
                                    and "#symbol:" in r.get("anchor", "") else "")
                           + (": " + r["anchor"] if "anchor" in r else "") for r in row["reasons"])
        grouped.setdefault(reason, []).append(row["knowledgeId"])
    details = "; ".join(f"{', '.join(keys)} ({reason})" for reason, keys in grouped.items())
    count = maintenance.get('candidateCount', len(rows))
    linkage = maintenance.get('linkageCoverage') or {}
    missing = linkage.get('selectedWithoutKnownLinks', [])
    hint = (' Review verified source anchors or component mappings for: ' + ', '.join(missing)
            + '.' if missing else '')
    if not count and linkage.get('eligibleRecords') and not linkage.get('linkedRecords'):
        coverage = maintenance.get('sourceCoverage') or {}
        return (f"Affected knowledge: no addressable candidates; {linkage['eligibleRecords']} evaluated active records without supported anchors or mapped components. "
                f"Observed source units: {coverage.get('observedAnchors', 0)}/{coverage.get('current', 0)}. "
                "Source observation is not semantic coverage; link existing facts when relevant." + hint)
    return f'Affected knowledge: {count} review candidate(s)' + (f'; {details}' if details else '') + (f'; +{count-4} more' if count > 4 else '') + '; semantic freshness not inferred.' + hint


def _maintenance_visible(maintenance: dict) -> bool:
    linkage = maintenance.get('linkageCoverage') or {}
    return bool(linkage.get('selectedWithoutKnownLinks') or maintenance.get('candidateCount') or (linkage.get('eligibleRecords') and not linkage.get('linkedRecords')))


def _render_guidance(guidance: dict | None) -> None:
    if not guidance:
        return
    for hint in guidance.get("hints", []):
        print(f"  guidance [{hint['id']}]: {hint['message']}")
        if hint.get("reference"):
            print(f"    {hint['reference']}")
    for diagnostic in guidance.get("diagnostics", []):
        print(f"  guidance diagnostic: {diagnostic}")
    if guidance.get("omitted"):
        print(f"  guidance: {guidance['omitted']} lower-priority hint(s) omitted")


def _work_report(root: Path) -> dict:
    state = load_task_state(root)
    if state is None:
        raise TaskStateError("no task state exists; use begin --goal to start work")
    task_id = str(state.get("taskId") or "")
    from .guidance import status as guidance_status, retrieval_status
    from .verification import external_task_evidence, task_evidence_review, task_verification_status
    return {
        "format": "agent-devtools-work-report",
        "externalEvidence": external_task_evidence(root, task_id),
        "evidenceReview": task_evidence_review(root, task_id),
        "completionReview": state.get("completionReview"),
        "retrievalReview": retrieval_status(root, task_id),
        "formatVersion": 1,
        "taskId": task_id,
        "goal": state.get("goal"),
        "status": state.get("status"),
        "startedAtUtc": state.get("startedAtUtc"),
        "updatedAtUtc": state.get("updatedAtUtc"),
        "completedAtUtc": state.get("completedAtUtc"),
        "definitionOfDone": list(state.get("definitionOfDone", [])),
        "summary": state.get("summary") or "",
        "decisions": list(state.get("decisions", [])),
        "findings": list(state.get("findings", [])),
        "assumptions": list(state.get("assumptions", [])),
        "requirements": list(state.get("requirements", [])),
        "constraints": list(state.get("constraints", [])),
        "openQuestions": list(state.get("openQuestions", [])),
        "evidence": list(state.get("evidence", [])),
        "blockers": list(state.get("blockers", [])),
        "nextAction": state.get("nextStep") or "",
        "completionVerification": state.get("completionVerification"),
        "verification": task_verification_status(root, task_id),
        "knowledge": knowledge_status(root),
        "semanticJournal": journal_status(root, task_id),
        "contextEfficiency": context_efficiency_status(root, task_id),
        "guidance": guidance_status(root),
        "readOnly": True,
    }


def main_work(root: Path, args: argparse.Namespace) -> int:
    try:
        if args.work_command == "enter":
            payload = enter_work(
                root,
                goal=args.goal,
                scope=args.scope,
                constraints=args.constraint,
                definition_of_done=args.done,
                next_action=args.next_action,
                no_material_gaps=bool(args.no_material_gaps),
                alignment_pending=bool(args.alignment_pending),
                replace=bool(args.replace),
                handoff=args.handoff,
                force=bool(args.force),
                budget=args.budget,
                include_context=not args.no_context,
            )
        elif args.work_command == "start":
            start_task(root, goal=args.goal, scope=args.scope, constraints=args.constraint,
                       definition_of_done=args.done, next_step=args.next_action, replace=args.replace)
            payload = build_brief(root, mode="work", budget=args.budget, include_context=True)
        elif args.work_command == "align":
            state = align_task(
                root,
                material_gaps=args.gap,
                proposal=args.proposal,
                user_approved=args.user_approved,
                no_material_gaps=args.no_material_gaps,
                resolution=args.summary,
                interpretation=args.interpretation,
                ui_scenario=args.ui_scenario,
                ui_entry_point=args.ui_entry_point,
                ui_interaction=args.ui_interaction,
                ui_risks=args.ui_risks,
            )
            payload = {
                "format": "agent-devtools-work-alignment",
                "formatVersion": 1,
                "taskId": state.get("taskId"),
                "goal": state.get("goal"),
                "taskAlignment": state.get("taskAlignment"),
            }
        elif args.work_command == "status":
            payload = build_brief(root, mode="work", budget=args.budget,
                                  include_context=not args.no_context, before_root=args.before)
        elif args.work_command == "complete":
            from .. import cues
            routing = cues.dynamic(root)
            if not args.json_output:
                cues.display(routing)
            # Agent-facing review only. The reusable complete_work() retains
            # its original machine/semantic gate behavior for API callers.
            knowledge_review = getattr(args, "knowledge_review", None)
            acceptance_review = getattr(args, "acceptance_review", None)
            review_note = str(getattr(args, "review_note", "") or "").strip()
            if all((knowledge_review, acceptance_review, review_note)) is False:
                review_task = load_task_state(root) or {}
                from .guidance import maintenance_preview
                maintenance = maintenance_preview(root, review_task)
                alignment = review_task.get("taskAlignment") or {}
                ux = alignment.get("uiAlignment") or {}
                expectations = []
                if alignment.get("interpretation"):
                    expectations.append("Expected outcome: " + str(alignment["interpretation"]))
                if ux.get("scenario"):
                    expectations.append("Agreed UI scenario: " + str(ux["scenario"]))
                if ux.get("entryPoint"):
                    expectations.append("UI entry: " + str(ux["entryPoint"]))
                if ux.get("risks"):
                    expectations.append("UX risks: " + str(ux["risks"]))
                if _maintenance_visible(maintenance):
                    expectations.append(_maintenance_text(maintenance) + " See delegate review.")
                context = ("\n" + "\n".join(expectations) + "\n") if expectations else "\n"
                missing = []
                if not knowledge_review:
                    missing.append("--knowledge-review 'updated|unchanged|pending'")
                if not acceptance_review:
                    missing.append("--acceptance-review 'accepted|pending|not-applicable'")
                if not review_note:
                    missing.append("--review-note 'specific evidence or reason'")
                raise TaskStateError(
                    "WORK COMPLETION: REVIEW REQUIRED (task state unchanged; no checks executed)." + context +
                    "Agent: compare the requested outcome with delivered behavior and current durable knowledge. "
                    "If user-visible acceptance cannot be tested, delegate exact steps, expected results "
                    "and failure-report guidance to the user; do not claim PASS. "
                    "Capture missing reusable decisions in canonical Markdown or with cognition before checkpoint; do not duplicate documented knowledge.\n"
                    "Next: retry `agent work complete` with the original options and add/correct: "
                    + " ".join(missing) + ". Select one listed value; put review options before any command argv separator. "
                    "Review states are agent attestations, not automatically inferred facts."
                )
            verify_argv = list(args.verify_argv or [])
            if verify_argv and verify_argv[0] == "--":
                verify_argv = verify_argv[1:]
            if args.verify and not verify_argv:
                raise TaskStateError("work complete --verify requires a command after `--`")
            if not args.verify and verify_argv:
                raise TaskStateError("command argv requires explicit `work complete --verify -- <command>`")
            from .retrieval_review import attest
            try:
                used = attest(root, getattr(args, "used_knowledge", []))
                draft = None
                if getattr(args, "suggest_practice", None):
                    from .. import shared
                    draft = shared.completion_draft(root, args.suggest_practice)
            except ValueError as exc:
                raise TaskStateError(str(exc)) from exc
            payload = complete_work(
                root,
                summary=args.summary,
                run_verification=True,
                no_cache=bool(args.no_cache),
                no_change=getattr(args, "no_change", False),
                resume=bool(args.resume),
                cue_review=routing,
                verification_command=verify_argv or None,
                verification_label=args.verify_label,
                verification_timeout=args.verify_timeout,
                verification_output_limit=args.verify_output_limit,
            )
            # Persist only after all authoritative completion gates succeed.
            review = {
                "knowledgeReview": knowledge_review,
                "acceptanceReview": acceptance_review,
                "reviewNote": review_note,
                "reviewedAtUtc": utc_now(),
                "provenance": "agent-cli-attestation",
            }
            if used:
                review["usedKnowledge"] = used
            task = dict(payload["task"])
            task["completionReview"] = review
            atomic_json_write(task_state_path(root), task)
            payload["task"] = task
            payload["completionReview"] = review
            if draft:
                payload["sharedSuggestion"] = shared.capture(root, draft)
            from .context_recovery import boundary_receipt
            payload["contextRecovery"] = boundary_receipt(root)
            from .guidance import observe
            from .knowledge import knowledge_fingerprint
            observed = None
            try:
                # Separate the observation from the agent's review declaration.
                if payload["knowledgeValidation"].get("sourceDiagnostics") is not None:
                    observed = knowledge_fingerprint(root)
            except (KnowledgeError, OSError, ValueError, TypeError):
                pass
            guidance = observe(root, stage="complete", task=task,
                               knowledge_fingerprint=observed, review=knowledge_review,
                               verification_report=payload.get("latestVerification") if payload.get("verificationPerformed") else None)
            from .adaptive_ranking import remember
            warning = remember(root, task, used)
            if warning:
                guidance["diagnostics"].append(warning)
            payload["instructionCues"] = [instruction_cue("completion")]
            payload["cueReview"] = routing
            payload["opportunities"] = cues.guidance_opportunities(root, guidance)
            if not args.json_output:
                cues.display(payload, rules=False)
            if (guidance.get("knowledgeMaintenance") or {}).get("candidateCount"):
                payload["instructionCues"].append(instruction_cue("knowledge"))
            payload["retrievalReview"] = guidance.get("retrievalReview")
            payload["knowledgeReviewObservation"] = guidance["knowledgeReviewObservation"]
            if "knowledgeMaintenance" in guidance:
                payload["knowledgeMaintenance"] = guidance.pop("knowledgeMaintenance")
                from ..core import delegate_review
                delegate_review.attach(payload, root, payload["knowledgeMaintenance"])
                args.maiden_count = len(payload.get("maidenFindings", []))
            if guidance.get("bestPractices"):
                payload["configurationReview"] = guidance["bestPractices"]
            if guidance["hints"] or guidance["diagnostics"] or guidance["omitted"]:
                payload["guidance"] = guidance
        elif args.work_command == "finish":
            payload = complete_work(root, summary=args.summary, run_verification=False)
            payload["format"] = "agent-devtools-work-finish"
        elif args.work_command == "report":
            payload = _work_report(root)
        else:
            return 2
    except (TaskStateError, WorkEntryError, VerificationError, KnowledgeError) as exc:
        print(f"agent work: {exc}")
        if args.work_command == "complete":
            print(render_instruction(instruction_cue("completion")))
            if "knowledge" in str(exc).casefold() or "checkpoint" in str(exc).casefold():
                print(render_instruction(instruction_cue("knowledge")))
        return 2
    if args.json_output:
        emit(args, payload)
    elif args.work_command == "report":
        print("WORK REPORT")
        cost = (payload.get("retrievalReview") or {}).get("cliBeforeCompletion") or {}
        if cost.get("byCommand"):
            top = sorted(cost["byCommand"].items(), key=lambda row: -row[1]["estimatedTokens"])[:3]
            print(f"  CLI before completion: {cost['calls']} calls · ~{cost['outputEstimatedTokens']} output tokens · " +
                  ", ".join(f"{key} ~{value['estimatedTokens']}" for key, value in top))
        from .retrieval_review import display
        display(payload.get("retrievalReview"))
        print(f"Status: {payload['status']} · task={payload['taskId']}")
        print(f"Recorded goal: {payload['goal']}")
        semantic_history = []
        for key, kind in (
            ("decisions", "decision"),
            ("findings", "finding"),
            ("assumptions", "assumption"),
            ("requirements", "requirement"),
            ("constraints", "constraint"),
            ("openQuestions", "question"),
            ("evidence", "evidence"),
            ("blockers", "blocker"),
        ):
            semantic_history.extend((kind, value) for value in payload[key])
        if semantic_history:
            print(
                f"Unscoped semantic history: {len(semantic_history)} event(s); "
                "not auto-classified as current/superseded"
            )
            for kind, value in semantic_history:
                print(f"  [unscoped {kind}] {value}")
        classified = [r for r in payload["evidenceReview"]["entries"] if r["types"]]
        for item in classified[-5:]:
            print(f"Evidence · {item.get('suite', item['label'])} · {item['status']} · {item['execution']} · "
                  f"{item['source']} {', '.join(item['types'])}")
        if classified:
            review = (payload.get("completionReview") or {}).get("acceptanceReview", "unrecorded")
            print(f"Coverage requires review · acceptance review {review}")
        for evidence in payload.get("externalEvidence", []):
            artifacts = ", ".join(f"{r['path']} ({r['status']})" for r in evidence["artifacts"])
            print(f"External attestation: {evidence['tool']} · {evidence['label']} · {evidence['status']} {artifacts}")
        decision = payload.get("completionVerification") or {}
        if decision:
            print(f"Closeout: {decision['action']} · {decision['reason']}")
        latest = payload["verification"].get("latest")
        if latest:
            assessment = str(latest.get("assessmentStatus") or latest["status"]).upper()
            gate = str(latest["status"]).upper()
            print(
                f"Verification: {assessment} · {latest['label']} · "
                f"gate={gate} · {latest['completedAtUtc']}"
            )
            warnings = list(latest.get("warningChecks") or [])
            if warnings:
                print("Warning checks: " + ", ".join(warnings))
        elif payload["verification"]["running"] is None:
            print("Verification: UNKNOWN · active marker found, process not visible")
        else:
            print("Verification: RUNNING" if payload["verification"]["running"] else "Verification: none for this task")
        print(f"Knowledge: {payload['knowledge']['records']} record(s)")
        if latest and latest.get("criterionFreshness"):
            print(f"Criterion revisions: {latest['criterionFreshness']['status']} (semantic sufficiency not inferred)")
        review_observed = payload["guidance"].get("knowledgeReviewObservation")
        if review_observed and review_observed.get("revisionChange") != "not-observed":
            print(f"Knowledge review: attested={review_observed['attestation']} · observed={review_observed['revisionChange']}")
        if payload["nextAction"]:
            print(f"Next: {payload['nextAction']}")
    elif args.work_command in {"complete", "finish"}:
        brief = not is_verbose(root) and args.work_command == "complete"
        decision = payload["task"].get("completionVerification") or {}
        action = payload.get("verificationAction", "recorded")
        reason = payload.get("verificationReason", "")
        if brief:
            print(f"PASS: completed · verification: {action} · knowledge: "
                  f"{'PASS' if payload['knowledgeValidation']['ok'] else 'RECONCILE'}")
        else:
            print(f"PASS: work completed · {payload['task']['goal']}")
        if suggestion := payload.get("sharedSuggestion"):
            if "warning" in suggestion:
                print("  " + suggestion["warning"])
            else:
                print(f"  Shared practice: {suggestion['status']} · shared read {suggestion['id']}")
        from .retrieval_review import display
        display(payload.get("retrievalReview"))
        if not brief:
            print(f"  verification: {action}")
        if reason:
            if brief and action == "executed":
                reason = reason.removesuffix("; run work complete")
                if reason == "cannot complete work without a successful check":
                    reason = "no reusable PASS"
            print("  reason: " + reason)
        if "executedSuites" in decision:
            print(f"  executed suites: {len(decision['executedSuites'])}")
        if payload.get("verificationPerformed") and payload.get("verificationOutput"):
            output = payload["verificationOutput"]
            if brief and decision.get("sourceReport") and action == "executed":
                from ..check.cli import report_header
                # Only collapse a known successful header. Retain every suite and fallback diagnostic.
                header = report_header("PASS", len(decision["coveredSuites"]), decision["sourceReport"])
                output = output.removeprefix(header + "\n")
            print("  " + output.replace("\n", "\n  "))
        if payload.get("semanticPromotions"):
            print(f"  durable promotions: {len(payload['semanticPromotions'])}")
        from ..core import maiden_findings
        maiden_findings.display(payload)
        maintenance = payload.get("knowledgeMaintenance")
        if maintenance:
            from ..core.maiden_insights import source_review
            checks = source_review(maintenance)
            if checks:
                print("  Source review · " + " · ".join(f"{k}: {', '.join(v[:3])}" for k,v in checks.items()))
        for row in payload.get("instructionCues", []):
            if row["expandRef"] == "instruction:knowledge":
                print(render_instruction(row))
        if maintenance and _maintenance_visible(maintenance):
            print("  " + _maintenance_text(maintenance, payload.get("delegateReview")))
        if not brief:
            print(f"  knowledge: {'PASS' if payload['knowledgeValidation']['ok'] else 'RECONCILE'}")
        guidance = payload.get("guidance")
        if guidance and maintenance and maintenance.get("candidateCount"):
            guidance = {**guidance, "hints": [h for h in guidance.get("hints", []) if h["id"] != "knowledge.affected"]}
        _render_guidance(guidance)
    elif args.work_command == "enter":
        print(
            f"ENTER: {payload['action']} · "
            f"alignment={'ready' if payload['alignmentReady'] else 'pending'}"
        )
        print(render_brief(payload["brief"]))
    elif args.work_command == "align":
        alignment = payload["taskAlignment"]
        print(f"Task alignment: {alignment['status']}")
        if alignment.get("materialGaps"):
            print("Material gaps: " + "; ".join(alignment["materialGaps"]))
        if alignment.get("proposal"):
            print("Proposal: " + alignment["proposal"])
        if alignment.get("interpretation"):
            print("Expected result: " + alignment["interpretation"])
        ui = alignment.get("uiAlignment") or {}
        if any(ui.values()):
            print("UI alignment:")
            for field, label in (("scenario", "Scenario"), ("entryPoint", "Entry"), ("interaction", "Interaction"), ("risks", "UX risks")):
                if ui.get(field):
                    print(f"  {label}: {ui[field]}")
        if alignment.get("resolution", ""):
            print("Resolution: " + alignment["resolution"])
    else:
        print(render_brief(payload))
    return 0



def configure_knowledge_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="knowledge_command", required=True)
    promote = sub.add_parser("promote", help="expert primitive: promote exact recorded cognition; routine workflow should use cognition + checkpoint classification")
    promote.add_argument("kind", choices=("decision", "finding", "assumption", "requirement", "constraint", "open_question", "evidence"))
    promote.add_argument("text", help="exact cognition text already recorded in current task")
    promote.add_argument("--subject", required=True, help="stable human-readable knowledge subject")
    promote.add_argument("--anchor", action="append", default=[], help="semantic identity related to this knowledge")
    promote.add_argument("--supersedes", action="append", default=[], help="older durable record id superseded by this record")
    promote.add_argument("--scope", action="append", default=[], help="durable hierarchical scope; defaults to captured event scope, then current task scope")
    promote.add_argument("--confidence", choices=("low", "medium", "high"))
    promote.add_argument("--evidence-ref", action="append", default=[], help="durable verification/evidence reference")
    promote.add_argument("--author", help="optional human/team author label; defaults to AGENT_DEVTOOLS_AUTHOR")
    promote.add_argument("--agent-environment", help="optional agent environment label; defaults to AGENT_DEVTOOLS_AGENT_ENVIRONMENT")
    promote.add_argument("--workstation", help="optional workstation label; defaults to AGENT_DEVTOOLS_WORKSTATION")
    promote.add_argument("--source", action="append", default=[], help="tracked research source id supporting this knowledge")
    _add_compact_arguments(promote)
    promote.add_argument("--json", action="store_true", dest="json_output")

    remember = sub.add_parser("remember", help="promote one subject-bearing semantic journal event by event id")
    remember.add_argument("event_id")
    remember.add_argument("--scope", action="append", default=[], help="durable scope; defaults to captured event scope, then current task scope")
    remember.add_argument("--confidence", choices=("low", "medium", "high"))
    remember.add_argument("--evidence-ref", action="append", default=[])
    _add_compact_arguments(remember)
    remember.add_argument("--json", action="store_true", dest="json_output")

    lifecycle = sub.add_parser("lifecycle", help="mark one durable record active, historical or rejected")
    lifecycle.add_argument("record_id")
    lifecycle.add_argument("status", choices=("active", "historical", "rejected"))
    lifecycle.add_argument("--json", action="store_true", dest="json_output")

    supersede_cmd = sub.add_parser("supersede", help="link an active successor to an older record without rewriting the older file")
    supersede_cmd.add_argument("older_id")
    supersede_cmd.add_argument("--by", required=True, dest="newer_id")
    supersede_cmd.add_argument("--json", action="store_true", dest="json_output")

    why = sub.add_parser("why", help="show durable provenance, lifecycle and relations for one knowledge record")
    why.add_argument("record_id")
    why.add_argument("--json", action="store_true", dest="json_output")

    listing = sub.add_parser("list", help="list durable tracked project knowledge")
    listing.add_argument("--kind", choices=("decision", "finding", "assumption", "requirement", "constraint", "open_question", "evidence", "source"))
    listing.add_argument("--subject")
    listing.add_argument("--json", action="store_true", dest="json_output")
    status = sub.add_parser("status", help="show durable knowledge counts and reconciliation health")
    status.add_argument("--json", action="store_true", dest="json_output")
    validate = sub.add_parser("validate", help="validate durable knowledge and report conflicts/invalid lifecycle relations")
    validate.add_argument("--json", action="store_true", dest="json_output")
    conflicts_cmd = sub.add_parser("conflicts", help="show conflicting active decisions for the same subject")
    conflicts_cmd.add_argument("--json", action="store_true", dest="json_output")


def main_knowledge(root: Path, args: argparse.Namespace) -> int:
    try:
        if args.knowledge_command == "promote":
            warnings = soft_contradictions(root, kind=args.kind, text=args.text, subject=args.subject, supersedes=args.supersedes)
            record = promote_knowledge(
                root,
                kind=args.kind,
                text=args.text,
                subject=args.subject,
                anchors=args.anchor,
                supersedes=args.supersedes,
                author=args.author,
                agent_environment=args.agent_environment,
                workstation=args.workstation,
                source_refs=args.source,
                scope=args.scope,
                confidence=args.confidence,
                evidence_refs=args.evidence_ref,
                compact=_compact_arguments(args),
            )
            payload = {"status": "promoted", "record": record, "knowledgeWarnings": warnings}
        elif args.knowledge_command == "remember":
            record = remember_knowledge(
                root,
                event_id=args.event_id,
                scope=args.scope,
                confidence=args.confidence,
                evidence_refs=args.evidence_ref,
                compact=_compact_arguments(args),
            )
            payload = {"status": "remembered", "record": record}
        elif args.knowledge_command == "lifecycle":
            record = set_knowledge_lifecycle(root, record_id=args.record_id, lifecycle_status=args.status)
            payload = {"status": "updated", "record": record}
        elif args.knowledge_command == "supersede":
            record = supersede_knowledge(root, older_id=args.older_id, newer_id=args.newer_id)
            payload = {"status": "superseded", "record": record, "olderId": args.older_id}
        elif args.knowledge_command == "why":
            payload = explain_knowledge(root, args.record_id)
        elif args.knowledge_command == "list":
            records = load_knowledge_records(root)
            statuses = effective_statuses(records)
            lifecycle = effective_lifecycle_statuses(records)
            records = [
                {
                    **item,
                    "effectiveStatus": statuses[item["id"]],
                    "effectiveLifecycleStatus": lifecycle[item["id"]],
                }
                for item in records
            ]
            if args.kind:
                records = [item for item in records if item["kind"] == args.kind]
            if args.subject:
                records = [item for item in records if item["subject"] == args.subject]
            payload = {"records": records, "count": len(records)}
        elif args.knowledge_command == "status":
            payload = knowledge_status(root)
        elif args.knowledge_command == "validate":
            payload = validate_knowledge(root)
        else:
            items = knowledge_conflicts(root)
            payload = {"conflicts": items, "count": len(items)}
    except (KnowledgeError, TaskStateError) as exc:
        print(f"agent knowledge: {exc}", file=sys.stderr)
        return 2
    if getattr(args, "json_output", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        if args.knowledge_command in {"promote", "remember", "lifecycle", "supersede"}:
            record = payload["record"]
            print(
                f"KNOWLEDGE {payload['status'].upper()} {record['kind']} {record['id']} · "
                f"{record['subject']}"
            )
            for warning in payload.get("knowledgeWarnings", []):
                print(f"KNOWLEDGE WARNING {warning['recordId']} · {warning['subject']} · {warning['statement']}")
        elif args.knowledge_command == "why":
            record = payload["record"]
            print(
                f"{record['id']} {record['kind']} {payload['effectiveLifecycleStatus']} · "
                f"{record['subject']} · {record['statement']}"
            )
            session = payload.get("sourceSession") or {}
            if session:
                print("  source session: " + ", ".join(f"{key}={value}" for key, value in session.items()))
            if payload.get("scope"):
                print("  scope: " + ", ".join(payload["scope"]))
            if payload.get("confidence"):
                print(f"  confidence: {payload['confidence']}")
            if payload.get("supersedes"):
                print("  supersedes: " + ", ".join(payload["supersedes"]))
            if payload.get("supersededBy"):
                print("  superseded by: " + ", ".join(payload["supersededBy"]))
        elif args.knowledge_command == "status":
            print(
                f"knowledge: {payload['records']} records · "
                f"{len(payload.get('conflicts', []))} conflicts · "
                f"{len(payload['danglingSupersedes'])} dangling · "
                f"{'PASS' if payload['ok'] else 'RECONCILE'}"
            )
            print(f"  canonical: {payload['canonicalStore']} · durable SQLite={'yes' if payload['sqliteDurableStore'] else 'no'}")
            if payload["byKind"]:
                print("  kinds: " + ", ".join(f"{key}={value}" for key, value in payload["byKind"].items()))
            if payload["byLifecycleStatus"]:
                print("  lifecycle: " + ", ".join(f"{key}={value}" for key, value in payload["byLifecycleStatus"].items()))
        elif args.knowledge_command == "validate":
            print(
                f"knowledge: {payload['records']} records · {len(payload.get('conflicts', []))} conflicts · "
                f"{len(payload.get('invalidSupersedes', []))} invalid supersedes · "
                f"{len(payload.get('supersessionCycles', []))} cycles · "
                f"{'PASS' if payload['ok'] else 'RECONCILE'}"
            )
        elif args.knowledge_command == "conflicts":
            print(f"knowledge conflicts: {payload['count']}")
            for item in payload["conflicts"]:
                print(f"  {item['subject']}: " + ", ".join(item["recordIds"]))
        else:
            for item in payload["records"]:
                print(
                    f"{item['id']} {item['kind']} {item.get('effectiveLifecycleStatus', 'active')} · "
                    f"{item['subject']} · {item['statement']}"
                )
    if not getattr(args, "json_output", False) and args.knowledge_command in {"validate", "status"}:
        for diagnostic in payload.get("sourceDiagnostics", []):
            print(f"  {diagnostic['severity'].upper()} {diagnostic['code']}: {diagnostic.get('path', diagnostic.get('id', ''))} · {diagnostic['message']}")
    if args.knowledge_command == "validate" and not payload.get("ok", True):
        return 1
    return 0

def configure_checkpoint_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="checkpoint_command", required=True)
    create = sub.add_parser("create", help="create a portable recovery ZIP for current unfinished work")
    create.add_argument("--out", type=Path, default=None)
    create.add_argument("--include", action="append", default=[], help="explicit project-relative file; useful without Git")
    create.add_argument("--max-bytes", type=int, default=100 * 1024 * 1024)
    create.add_argument("--json", action="store_true", dest="json_output")
    inspect = sub.add_parser("inspect", help="verify and inspect a checkpoint without changing files")
    inspect.add_argument("checkpoint", type=Path)
    inspect.add_argument("--json", action="store_true", dest="json_output")
    restore = sub.add_parser("restore", help="safely restore checkpointed working files/task state")
    restore.add_argument("checkpoint", type=Path)
    restore.add_argument("--force", action="store_true", help="allow base mismatch/divergent overwrite")
    restore.add_argument("--json", action="store_true", dest="json_output")


def _print_task(state: dict) -> None:
    print(f"Task: {state.get('goal')}")
    if state.get("summary"):
        print(f"progress: {state.get('summary')}")
    if state.get("nextStep"):
        print(f"next: {state.get('nextStep')}")
    for key, title in (
        ("scope", "scope"),
        ("constraints", "constraints"),
        ("definitionOfDone", "done when"),
        ("decisions", "decisions"),
        ("findings", "findings"),
        ("assumptions", "assumptions"),
        ("requirements", "requirements"),
        ("openQuestions", "open questions"),
        ("evidence", "evidence"),
        ("blockers", "blockers"),
        ("changedFiles", "changed"),
        ("verification", "verified"),
    ):
        values = state.get(key) or []
        if values:
            print(f"{title}: " + "; ".join(values))
    print(f"updated: {state.get('updatedAtUtc')}")


def main_task(root: Path, args: argparse.Namespace) -> int:
    try:
        if args.task_command == "start":
            state = start_task(root, goal=args.goal, scope=args.scope, constraints=args.constraint,
                               definition_of_done=args.done, next_step=args.next_step, replace=args.replace)
        elif args.task_command == "update":
            state = update_task(root, goal=args.goal, add_scope=args.add_scope, add_constraints=args.add_constraint,
                                add_done=args.add_done, add_decisions=args.decision, add_findings=args.finding, add_assumptions=args.assumption, add_blockers=args.blocker,
                                changed_files=args.changed, verification=args.verified, resolve_blockers=args.resolve_blocker, summary=args.summary,
                                next_step=args.next_step)
        elif args.task_command == "show":
            state = load_task_state(root)
            if state is None:
                print("agent task show: no task state")
                return 1
        elif args.task_command == "clear":
            if not args.yes:
                print("agent task clear: pass --yes to confirm local task-state deletion")
                return 2
            removed = clear_task(root)
            print("task state cleared" if removed else "no task state")
            return 0
        else:
            return 2
    except TaskStateError as exc:
        print(f"agent task: {exc}")
        return 2
    if getattr(args, "json_output", False):
        print(json.dumps(state, ensure_ascii=False, indent=2))
    else:
        _print_task(state)
    return 0


def main_brief(root: Path, args: argparse.Namespace, *, mode: str) -> int:
    if args.budget < 128:
        print(f"agent {mode}: --budget must be >= 128")
        return 2
    payload = build_brief(root, mode=mode, budget=args.budget, include_context=not args.no_context, before_root=args.before)
    output = json.dumps(payload, ensure_ascii=False, indent=2) if args.json_output else render_brief(payload)
    print(output)
    if args.out:
        out = args.out.expanduser()
        if not out.is_absolute():
            out = (root / out).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(output + "\n", encoding="utf-8")
    return 0


def main_checkpoint(root: Path, args: argparse.Namespace) -> int:
    try:
        if args.checkpoint_command == "create":
            payload = create_checkpoint(root, out=args.out, include=args.include, max_bytes=args.max_bytes)
        elif args.checkpoint_command == "inspect":
            payload = inspect_checkpoint(args.checkpoint)
        elif args.checkpoint_command == "restore":
            payload = restore_checkpoint(root, args.checkpoint, force=args.force)
        else:
            return 2
    except (CheckpointError, TaskStateError) as exc:
        print(f"agent checkpoint: {exc}")
        return 2
    if getattr(args, "json_output", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        if args.checkpoint_command == "create":
            print(
                f"PASS: checkpoint {payload['files']} file(s), {payload['deleted']} deletion(s), "
                f"sha256={payload['sha256']}\n  {payload['path']}"
            )
        elif args.checkpoint_command == "inspect":
            print(
                f"PASS: checkpoint {payload['files']} file(s), {payload['deleted']} deletion(s), "
                f"task={'yes' if payload['taskIncluded'] else 'no'} · {payload['path']}"
            )
        else:
            print(
                f"PASS: restored {payload['restoredFiles']} file(s), deleted {payload['deletedFiles']}, "
                f"task={'yes' if payload['taskRestored'] else 'no'}"
            )
    return 0

def configure_source_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="source_command", required=True)
    add = sub.add_parser("add", help="add one research/document source with optional claims")
    add.add_argument("--url", required=True)
    add.add_argument("--title", required=True)
    add.add_argument("--claim", action="append", default=[])
    add.add_argument("--accessed-at", default=None)
    add.add_argument("--json", action="store_true", dest="json_output")
    listing = sub.add_parser("list", help="list tracked research/document sources")
    listing.add_argument("--json", action="store_true", dest="json_output")


def main_source(root: Path, args: argparse.Namespace) -> int:
    try:
        if args.source_command == "add":
            item = add_source(root, url=args.url, title=args.title, claims=args.claim, accessed_at=args.accessed_at)
            payload = {"format": "agent-devtools-research-source", "formatVersion": 1, "source": item}
        else:
            items = list_sources(root)
            payload = {"format": "agent-devtools-research-sources", "formatVersion": 1, "sources": items, "count": len(items)}
    except SourceError as exc:
        print(f"agent source: {exc}", file=sys.stderr)
        return 2
    if getattr(args, "json_output", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif args.source_command == "add":
        print(f"SOURCE {payload['source']['id']} · {payload['source']['title']}")
    else:
        for item in payload["sources"]:
            print(f"{item.get('id')} · {item.get('title')} · {item.get('url')}")
    return 0
