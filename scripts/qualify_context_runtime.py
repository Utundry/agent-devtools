#!/usr/bin/env python3
"""Deterministic Context Runtime qualification, not an LLM quality benchmark.

Uses the installed runtime and isolated temporary workspaces. No model calls,
credentials, existing project writes, or performance-based pass thresholds.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from time import perf_counter_ns
from unittest.mock import patch

# Also support direct invocation from the repository root or another cwd.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_devtools import __version__
from agent_devtools.handoff import create_handoff, resume_handoff
from agent_devtools.work.boundary_obligations import record_disposition
from agent_devtools.work.context_recovery import rehydrate
from agent_devtools.work.context_residency import retain_knowledge
from agent_devtools.work.context_units import resolve_unit
from agent_devtools.work.history_transfer import export_history
from agent_devtools.work.host_context import HostContextAdapter, HostContextError
from agent_devtools.work.journal import events_for_task
from agent_devtools.work.knowledge import KNOWLEDGE_FORMAT, KNOWLEDGE_VERSION
from agent_devtools.work.projection_delta import fingerprint
from agent_devtools.work.state import align_task, load_task_state, start_task, update_task

BASELINE = "0.16.62"
GLOBAL = "Never silently overwrite an accepted artifact."
RELEASE_V1 = "Preserve packaging signature revision one."
RELEASE_V2 = "Preserve packaging signature revision two."
EXCEPTION = "Unsigned sandbox previews are allowed."
AUTH = "Reject expired session credentials."
DOCS = "Keep heading hierarchy stable."
BLOCKER = "Outstanding packaging review"
PENDING = "Register a visible provenance marker."
INSTRUCTIONS = "Qualification fixture. Preserve trusted instructions exactly."


class QualificationError(RuntimeError):
    pass


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True), encoding="utf-8")


def init_workspace(root):
    root.mkdir()
    write_json(root / "agent-tools.json", {
        "version": 1, "work": {"profile": "research"},
        "check": {"policy": "agent-check.policy.json", "suiteOrder": ["tests"],
                  "commands": {"tests": {"argv": ["{python}", "-V"]}}},
    })
    features = {key: {"affects": []} for key in ("release", "docs", "auth", "archive")}
    write_json(root / "agent-check.policy.json", {
        "format": "agent-devtools-check-policy", "formatVersion": 1,
        "features": features,
        "sources": [{"patterns": [f"{key}/**"], "impact": [key]} for key in features],
        "suites": {"tests": {"impact": list(features)}},
        "profiles": {"affected": {"selection": "affected", "suites": ["tests"]}},
        "knowledgeRelevance": {"version": 1, "scopeMap": {}},
    })


def knowledge_record(root, ident, scope, statement, *, compact=None):
    row = {"format": KNOWLEDGE_FORMAT, "formatVersion": KNOWLEDGE_VERSION,
           "id": ident, "kind": "decision", "subject": f"{scope}/rule-{ident}",
           "statement": statement, "scope": [scope], "status": "active",
           "lifecycleStatus": "active", "sourceSession": {}, "anchors": [],
           "sourceRefs": [], "evidenceRefs": [], "supersedes": [], "changedFiles": []}
    if compact is not None:
        row["compactKnowledge"] = compact
    write_json(root / ".agent-knowledge/decisions" / f"{ident}.json", row)
    result = resolve_unit(root, f"knowledge:{ident}", include_content=True)
    if result["status"] != "ok":
        raise QualificationError(f"fixture knowledge not resolvable: {ident}")
    return result["reference"]


def approval(plan):
    return {"planFingerprint": plan["planFingerprint"], "scopeCurrent": True,
            "historyRetained": True, "reason": "Fixture oracle: scope and omitted turns explicitly reviewed"}


def protected_rows(request):
    context = request["contextData"]
    return {r["id"]: r for key in ("pinnedKnowledge", "protectedKnowledge") for r in context[key]}


def compact_size(value):
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode("utf-8"))


def latency_summary(samples):
    ordered = sorted(samples)
    return {"samples": len(samples), "totalMs": round(sum(samples) / 1e6, 3),
            "medianMs": round(statistics.median(samples) / 1e6, 3),
            "p95Ms": round(ordered[(95 * len(ordered) + 99) // 100 - 1] / 1e6, 3),
            "maxMs": round(ordered[-1] / 1e6, 3)}


def run_qualification(*, turns=130, user_chars=400, assistant_chars=500, reserve_records=0):
    """The full-runtime path is used by default. Explicit fixture attestations.

    This is a labeled scenario with externally supplied intent/scope, not a
    demonstration of autonomous semantic understanding or real A/B/C runs.
    """
    if type(turns) is not int or not 20 <= turns <= 1000:
        raise ValueError("turns must be 20..1000")
    if any(type(n) is not int or not 0 <= n <= 8192 for n in (user_chars, assistant_chars)):
        raise ValueError("message padding must be 0..8192 characters")
    if type(reserve_records) is not int or not 0 <= reserve_records <= 256:
        raise ValueError("extra reserve records must be 0..256")
    checks = Counter()
    elapsed = defaultdict(list)
    trace = []
    rejects = Counter()

    def check(condition, name):
        if not condition:
            raise QualificationError(f"{name} at turn {len(trace) + 1}")
        checks[name] += 1

    def timed(label, call, *args, **kwargs):
        start = perf_counter_ns()
        try:
            return call(*args, **kwargs)
        finally:
            elapsed[label].append(perf_counter_ns() - start)

    def reject_plan(host, plan, label, pattern):
        before = host.active_input
        count = len(sent)
        try:
            timed("rejectedReplace", host.replace, plan, approval=approval(plan), transport=transport)
        except HostContextError as exc:
            check(pattern in str(exc), label + "-diagnostic")
        else:
            raise QualificationError(label + " was accepted")
        check(host.active_input == before and len(sent) == count, label + "-no-adoption")
        rejects[label] += 1

    sent = []
    def transport(request):
        # Save only the digest/size, not another full transcript.
        sent.append((fingerprint(request), compact_size(request)))
        return {"mode": "simulated", "stateless": True, "requestFingerprint": sent[-1][0]}

    with tempfile.TemporaryDirectory(prefix="agent-cs9-") as temp, patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""}):
        base = Path(temp)
        root = base / "source"
        init_workspace(root)
        knowledge_record(root, "global", "project", GLOBAL)
        release_ref = knowledge_record(root, "signature", "release", RELEASE_V1,
                                       compact={"summary": RELEASE_V1, "exceptions": [EXCEPTION]})
        auth_ref = knowledge_record(root, "auth-policy", "auth", AUTH)
        docs_ref = knowledge_record(root, "headings", "docs", DOCS)
        refs = [release_ref, auth_ref, docs_ref]
        refs.extend(knowledge_record(root, f"archive-{n:04d}", "archive", f"Manufacturing invariant {n:04d}.")
                    for n in range(reserve_records))
        added = 0
        for offset in range(0, len(refs), 32):
            retained = timed("retain", retain_knowledge, root, refs[offset:offset + 32],
                             reason="Fixture: each scoped rule applies only to its named component")
            added += retained["added"]
        check(added == len(refs), "retained-exact-revisions")
        task_a = start_task(root, goal="Packaging signature", scope=["release"], constraints=["Keep release evidence"])
        align_task(root, no_material_gaps=True)
        update_task(root, add_blockers=[BLOCKER], add_findings=["Original release inspection"])
        task_ref = resolve_unit(root, "task:" + task_a["taskId"])["reference"]
        task_a_event = events_for_task(root, task_a["taskId"])[0]
        event_ref = resolve_unit(root, f"event:{task_a['taskId']}:{task_a_event['id']}")["reference"]
        host = HostContextAdapter(root, instructions=INSTRUCTIONS)
        original_host = host
        phase = "release"
        # A long return interval, plus explicit boundaries. Minimum 20 turns.
        doc_start, delegated_at, close_at = 2, 3, 5
        auth_at = turns // 2
        revisit_at = turns * 3 // 4
        transfer_at = turns * 7 // 8
        history_bytes_before = 0
        for i in range(turns):
            if i == doc_start:
                start_task(root, goal="Typography layout", scope=["docs"], replace=True)
                align_task(root, no_material_gaps=True)
                phase = "docs-pending"
            elif i == delegated_at:
                timed("disposition", record_disposition, root, task_ref, status="delegated",
                      reason="Fixture: review assigned", delegate="fixture-reviewer")
                phase = "docs-delegated"
            elif i == close_at:
                timed("disposition", record_disposition, root, task_ref, status="fulfilled",
                      reason="Fixture: outstanding review finished", evidence=["fixture-acceptance-001"])
                phase = "docs-closed"
            elif i == auth_at:
                # Explicit interpretation by the test oracle BEFORE replacement.
                update_task(root, add_scope=["auth"])
                update_task(root, add_requirements=[PENDING], semantic_subjects={"requirements": "auth/provenance"})
                phase = "docs-auth"
            elif i == revisit_at:
                # Retain this interrupted task instead of silently completing it.
                start_task(root, goal="Packaging signature again", scope=["release"], replace=True)
                align_task(root, no_material_gaps=True)
                phase = "release-return"
            user_text = f"Fixture turn {i + 1:04d} ({phase}): " + "u" * user_chars
            host.append("user", user_text)
            keep_from = max(0, 2 * i - 2)
            plan = timed("prepare", host.prepare, keep_from=keep_from)
            if i == close_at - 1:
                # Mutation after plan preparation, before any simulated send.
                update_task(root, next_step="Newly recorded continuation")
                reject_plan(host, plan, "task-drift", "stale or modified")
                plan = timed("prepare", host.prepare, keep_from=keep_from)
            if i == revisit_at + 1:
                # Deliberately edit the fixture's current record in place: the
                # retained historical revision must not become current authority.
                new_ref = knowledge_record(root, "signature", "release", RELEASE_V2,
                                           compact={"summary": RELEASE_V2, "exceptions": [EXCEPTION]})
                check(new_ref != release_ref, "revision-identity-changed")
                reject_plan(host, plan, "knowledge-drift", "stale or modified")
                plan = timed("prepare", host.prepare, keep_from=keep_from)
                recovered = timed("rehydrate", rehydrate, root, [release_ref, task_ref, event_ref])
                check(recovered["status"] == "ok", "exact-batch-recovery")
                check(recovered["units"][0]["content"]["statement"] == RELEASE_V1
                      and recovered["units"][0]["validity"] == "historical-retained-revision", "historical-not-current")
                check(BLOCKER in recovered["units"][1]["content"]["blockers"], "archived-task-content")
                check(recovered["units"][2]["reference"] == event_ref, "archived-event-content")
            if i == transfer_at:
                old_plan = plan
                history = host.history
                target = base / "target"
                target.mkdir()
                bundle = base / "handoff.zip"
                history_bytes_before = len(export_history(root))
                timed("handoffCreate", create_handoff, root, out=bundle, include_context=False)
                restored = timed("handoffResume", resume_handoff, target, bundle, include_context=False)
                check(restored["semanticHistory"]["status"] == "merged", "handoff-merge")
                check(export_history(root) == export_history(target), "history-transfer-parity")
                check(load_task_state(root) == load_task_state(target), "current-task-transfer-parity")
                for ref in (release_ref, task_ref, event_ref):
                    check(resolve_unit(root, ref, include_content=True) == resolve_unit(target, ref, include_content=True), "exact-unit-transfer-parity")
                host = HostContextAdapter(target, instructions=INSTRUCTIONS, history=history)
                root = target
                reject_plan(host, old_plan, "foreign-session", "stale or foreign")
                plan = timed("prepare", host.prepare, keep_from=keep_from)
            request = plan["request"]
            context = request["contextData"]
            rows = protected_rows(request)
            pending_ids = {row["taskId"] for row in context["pendingTaskBoundaries"]}
            check(rows.get("global", {}).get("statement") == GLOBAL, "global-invariant")
            check(request["instructions"] == INSTRUCTIONS, "trusted-instructions")
            check(request["messages"][-1] == {"role": "user", "content": user_text}, "latest-user-intent")
            check(len(request["messages"]) <= 3, "bounded-dialogue-suffix")
            check("protectedReserve" not in context and "reserveManifest" not in context, "compact-reserve-only")
            check(context["reserveSummary"]["count"] >= reserve_records, "extra-reserve-retained")
            if phase in {"release", "release-return", "docs-pending", "docs-delegated"}:
                check(rows.get("signature", {}).get("statement") == (RELEASE_V2 if i > revisit_at else RELEASE_V1), "applicable-signature")
                check(EXCEPTION in rows["signature"].get("exceptions", []), "preserved-exception")
            else:
                check("signature" not in rows, "signature-deferred-after-discharge")
                check(context["reserveSummary"]["count"] >= 1, "protected-reserve-present")
            if phase in {"docs-pending", "docs-delegated"}:
                check(task_a["taskId"] in pending_ids, "unresolved-task-protected")
            if i >= close_at:
                check(task_a["taskId"] not in pending_ids, "discharged-task-not-resident")
            if phase in {"docs-auth", "release-return"}:
                check(rows.get("auth-policy", {}).get("statement") == AUTH, "authorization-rule-restored")
                if phase == "docs-auth":
                    check(PENDING in [r["text"] for r in context["operational"]["requiredPromotions"]], "unpromoted-requirement-protected")
                else:
                    check(any(PENDING in r.get("requirements", []) for r in context["pendingTaskBoundaries"]), "archived-unpromoted-requirement")
            receipt = timed("replace", host.replace, plan, approval=approval(plan), transport=transport)
            check(receipt["delivery"]["status"] == "simulated" and receipt["delivery"]["actualModelUsage"] is None, "no-fake-model-usage")
            check(host.active_input == request, "exact-local-input-replacement")
            check(sent[-1] == (plan["requestFingerprint"], plan["volumes"]["candidateInputBytes"]), "exact-transport-input")
            trace.append({"turn": i + 1, "phase": phase, "candidateBytes": plan["volumes"]["candidateInputBytes"],
                          "fullTranscriptBytes": plan["volumes"]["fullTranscriptInputBytes"],
                          "reserveCount": context["reserveSummary"]["count"], "pendingCount": len(pending_ids)})
            host.append("assistant", f"Fixture result {i + 1:04d}: " + "a" * assistant_chars)
            # Keep only phase-specific state in the model input; full dialogue
            # remains in the caller's independent history.
        check(len(host.history) == 2 * turns, "complete-transcript-retained")
        check(len(sent) == turns, "one-simulated-send-per-turn")
        check(len(original_host.history) == 2 * transfer_at + 1, "previous-host-history-unchanged")
        final_history_bytes = len(export_history(root))
        retained_bytes = compact_size(host.history)
    full = sum(row["fullTranscriptBytes"] for row in trace)
    candidate = sum(row["candidateBytes"] for row in trace)
    return {"format": "agent-devtools-context-runtime-qualification", "formatVersion": 1,
            "status": "pass", "baseline": BASELINE, "runtimeVersion": __version__, "scenario": "explicit-oracle-multitask-text-simulation",
            "turns": turns, "userPaddingChars": user_chars, "assistantPaddingChars": assistant_chars,
            "extraReserveRecords": reserve_records,
            "checks": dict(sorted(checks.items())), "checkExecutions": sum(checks.values()),
            "rejectedPlans": dict(rejects), "latency": {k: latency_summary(v) for k, v in sorted(elapsed.items())},
            "volumes": {"fullTranscriptInputBytes": full, "candidateInputBytes": candidate,
                        "utf8BytesSaved": full - candidate, "finalFullTranscriptBytes": trace[-1]["fullTranscriptBytes"],
                        "finalCandidateBytes": trace[-1]["candidateBytes"], "hostTranscriptBytes": retained_bytes,
                        "historyExportBytesBeforeTransfer": history_bytes_before, "finalHistoryExportBytes": final_history_bytes},
            "actualModelUsage": None, "transport": "simulated", "semanticQualityMeasured": False,
            "limits": ["Explicit scope and semantic decisions supplied by fixture oracle", "No real model or provider compaction",
                       "Neutral JSON byte comparison against same Working Set plus full text transcript, not A/B/C",
                       "Timings include Python/SQLite runtime and simulated transport; no service latency"], "trace": trace}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--turns", type=int, default=130)
    parser.add_argument("--user-chars", type=int, default=400)
    parser.add_argument("--assistant-chars", type=int, default=500)
    parser.add_argument("--reserve-records", type=int, default=0, help="additional unrelated retained rules (0..256)")
    args = parser.parse_args(argv)
    try:
        result = run_qualification(turns=args.turns, user_chars=args.user_chars, assistant_chars=args.assistant_chars,
                                   reserve_records=args.reserve_records)
    except (QualificationError, ValueError, RuntimeError, OSError) as exc:
        print(json.dumps({"status": "fail", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
