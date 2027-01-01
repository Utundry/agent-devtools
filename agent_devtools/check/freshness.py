from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_devtools.core.files import FileInventory
from agent_devtools.core.hashing import fingerprint_paths, sha256_file
from agent_devtools.core.identity import engine_fingerprint
from agent_devtools.work.state import TaskStateError, load_task_state
from agent_devtools.work.verification import _load as load_verification

from .cache import StageCache
from .config import load_check_config, CheckConfigError
from .contracts import cached_outputs_match, missing_required
from .changes import git_changed_files
from .policy import load_policy, PolicyError
from .selection import apply_selection_safety_guards


def config_identity(root, config) -> str:
    return fingerprint_paths(root, [config.config_path or root / "agent-tools.json", config.policy_path])


def begin_binding(root, config) -> dict[str, Any]:
    task = load_task_state(root)
    path = config.config_path or root / "agent-tools.json"
    try:
        config_path = path.relative_to(root).as_posix()
    except ValueError:
        config_path = str(path)
    return {"version": 1, "taskId": (task or {}).get("taskId"),
            "engineFingerprint": engine_fingerprint(), "configFingerprint": config_identity(root, config),
            "configPath": config_path, "suites": {}}


def suite_key(root, config, plan, suite: str, input_hashes: dict[str, str]) -> str:
    from .runner import _resolved_execution, _execution_fingerprint
    spec = config.commands[suite]
    argv, cwd, _env, overrides = _resolved_execution(root, spec, plan)
    return StageCache.key(
        suite=suite, argv=argv, tool=spec.tool, input_hashes=input_hashes,
        execution=_execution_fingerprint(root, spec, cwd, overrides))


def _bound_task_report(root: Path, path: str, digest: str, binding: dict[str, Any],
                       started: str) -> dict[str, Any] | None:
    """An inspectable native report bound to exactly this task/config/engine."""
    try:
        report_path = (root / path).resolve()
        report_path.relative_to(root.resolve())
        if not digest or sha256_file(report_path) != digest:
            return None
        report = json.loads(report_path.read_text(encoding="utf-8"))
        prior = report.get("verificationBinding") or {}
        if (report.get("status") != "pass" or not str(report.get("mode", "")).startswith("check-")
                or not report.get("completedAtUtc") or report["completedAtUtc"] < started
                or any(prior.get(key) != binding.get(key) for key in
                       ("version", "taskId", "engineFingerprint", "configFingerprint", "configPath"))):
            return None
        return report
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return None


def latest_task_pass(root: Path, binding: dict[str, Any]) -> tuple[dict, dict] | None:
    """Only the latest native check may seed intra-task reuse, never an older PASS after FAIL."""
    task = load_task_state(root)
    if not task or not binding.get("taskId") or task.get("status") != "active":
        return None
    try:
        record = next((r for r in reversed(load_verification(root)["records"])
                       if r.get("label") == "check"), None)
        if not record or record.get("status") != "pass" or record.get("verificationKind") != "machine-check":
            return None
        path = record["evidence"][0]
        digest = record["reportSha256"]
        report = _bound_task_report(root, path, digest, binding, task["startedAtUtc"])
        if report is None:
            return None
        return report, {"report": path, "reportSha256": digest}
    except (RuntimeError, ValueError, TypeError, AttributeError, KeyError, IndexError):
        return None


def _physical_task_suite(report: dict, suite: str, key: str) -> dict | None:
    row = report.get("checks", {}).get(suite) or {}
    if (not key or report.get("verificationBinding", {}).get("suites", {}).get(suite) != key
            or suite not in {item["id"] for item in report.get("selection", {}).get("selectedSuites", [])}
            or row.get("status") != "pass" or row.get("taskReuseEligible") is not True
            or row.get("taskReuse") or (row.get("cache") or {}).get("status") not in {"bypass", "miss"}
            or not isinstance(row.get("result"), dict)):
        return None
    return row


def _task_reuse_origin(root: Path, origin: dict, binding: dict, started: str,
                       suite: str, key: str) -> dict | None:
    try:
        report = _bound_task_report(root, origin["report"], origin["reportSha256"], binding, started)
        return _physical_task_suite(report, suite, key) if report else None
    except (KeyError, ValueError, TypeError, AttributeError):
        return None


def outputs_current(root, spec, result, decision):
    if cached_outputs_match(root, spec.outputs, result):
        return True
    if decision is not None:
        decision["reason"] = ("output-missing" if missing_required(root, spec.outputs.required)
                              else "output-changed")
    return False


def comparison_report(root):
    """Diagnostic only. Never pass this relaxed binding to a reuse gate."""
    try:
        record = next((r for r in reversed(load_verification(root)["records"]) if r.get("label") == "check"), None)
        if not record or record.get("verificationKind") != "machine-check":
            return None
        path = (root / record["evidence"][0]).resolve()
        path.relative_to(root.resolve())
        if sha256_file(path) != record["reportSha256"]:
            return None
        report = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(report, dict) and str(report.get("mode")).startswith("check-"):
            return report
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, IndexError, AttributeError):
        return None


def explain_comparison(report, binding, suite, groups, decision, *, root=None):
    if not report:
        return
    old = report.get("verificationBinding")
    checks = report.get("checks")
    if not isinstance(old, dict) or not isinstance(checks, dict):
        return
    row = checks.get(suite)
    if not isinstance(row, dict) or not isinstance(old.get("suites"), dict):
        return
    changed = [name for name, key in (("engine", "engineFingerprint"), ("configuration", "configFingerprint"))
               if old.get(key) and old[key] != binding[key]]
    prior = row.get("reuseFingerprint")
    # Replayed rows describe the current invocation. Compare to the physical
    # origin only when its report still passes the original binding checks.
    origin = row.get("taskReuse") or row.get("crossTaskReuse") or row.get("executionEvidence")
    if origin or (isinstance(row.get("cache"), dict) and row["cache"].get("status") == "hit"):
        prior = None
        if root and isinstance(origin, dict) and origin.get("report"):
            source_binding = dict(old, taskId=origin.get("taskId", old.get("taskId")))
            source = _bound_task_report(root, origin["report"], origin.get("reportSha256"), source_binding, "")
            if source and isinstance(source.get("checks"), dict):
                physical = source["checks"].get(suite)
                if (isinstance(physical, dict) and physical.get("status") == "pass"
                        and not physical.get("taskReuse") and not physical.get("crossTaskReuse")
                        and isinstance(physical.get("cache"), dict)
                        and physical["cache"].get("status") in ("miss", "bypass")):
                    prior = physical.get("reuseFingerprint")
                    decision["physicalReport"] = origin["report"]
    available = isinstance(prior, dict) and prior.get("version") == 1 and groups.keys() <= prior.keys()
    if available:
        changed.extend(k for k in groups if k != "version" and groups[k] != prior[k])
    decision.update(comparison="available" if available else "unknown", changed=changed)
    if decision["reason"] in ("forced-or-resume", "no-cache", "resume"):
        return
    if report.get("status") != "pass":
        decision["reason"] = "previous-failure"
    elif changed or (old["suites"].get(suite) and old["suites"][suite] != binding["suites"][suite]):
        decision["reason"] = "key-changed"


def reusable_task_suite(root: Path, prior: tuple[dict, dict] | None, binding: dict,
                        plan, spec, suite: str, key: str, decision=None) -> tuple[dict, dict] | None:
    """Return a physically observed PASS with its original report, not a new execution."""
    if not prior or not spec.reuse_within_task:
        return None
    report, origin = prior
    try:
        old_groups = {item["id"] for item in report["selection"].get("selectedApplicationGroups", [])}
        new_groups = {item["id"] for item in plan.selected_application_groups}
        if not new_groups.issubset(old_groups):
            if decision is not None:
                decision["reason"] = "coverage-expanded"
            return None
        row = _physical_task_suite(report, suite, key)
        if row is None:
            previous = report.get("checks", {}).get(suite) or {}
            if (previous.get("status") != "pass" or not previous.get("taskReuse")
                    or report["verificationBinding"]["suites"].get(suite) != key):
                return None
            origin = previous["taskReuse"]
            task = load_task_state(root) or {}
            row = _task_reuse_origin(root, origin, binding, task.get("startedAtUtc", ""), suite, key)
        if row is None or not outputs_current(root, spec, row["result"], decision):
            return None
        return row["result"], {"report": origin["report"], "reportSha256": origin["reportSha256"]}
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return None


def previous_pass(root, binding):
    """Consider only the latest check, never jump over a failure."""
    if not binding.get("taskId") or binding.get("configPath") != "agent-tools.json":
        return None
    records = load_verification(root)["records"]
    for record in reversed(records):
        if record.get("status") != "pass":
            return None
        if record.get("label") != "check":
            continue
        if record.get("verificationKind") != "machine-check":
            return None
        try:
            origin = {"report": record["evidence"][0], "reportSha256": record["reportSha256"]}
            path = (root / origin["report"]).resolve()
            path.relative_to(root.resolve())
            if sha256_file(path) != origin["reportSha256"]:
                return None
            report = json.loads(path.read_text(encoding="utf-8"))
            prior = report["verificationBinding"]
            if (not prior["taskId"] or prior["taskId"] == binding["taskId"]
                    or report["mode"] != "check-affected" or report["status"] != "pass"
                    or any(prior[k] != binding[k] for k in ("engineFingerprint", "configFingerprint", "configPath", "version"))):
                return None
            return report, dict(origin, taskId=prior["taskId"])
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            return None
    return None


def cross_suite(root, prior, binding, plan, spec, suite, key, decision=None):
    """Validate the physical source even when the most recent report reused it."""
    if not prior or not spec.reuse_across_tasks_seconds:
        return None
    report, origin = prior
    try:
        if report["verificationBinding"]["suites"].get(suite) != key:
            return None
        previous = report["checks"][suite]
        if previous.get("crossTaskReuse"):
            origin = previous["crossTaskReuse"]
            report = _bound_task_report(root, origin["report"], origin["reportSha256"],
                                        dict(binding, taskId=origin["taskId"]), "")
            if not report or report["mode"] != "check-affected":
                return None
        groups = {item["id"] for item in report["selection"].get("selectedApplicationGroups", [])}
        if any(group["id"] not in groups for group in plan.selected_application_groups):
            return None
        row = _physical_task_suite(report, suite, key)
        if not row or not outputs_current(root, spec, row["result"], decision):
            return None
        now = datetime.now(timezone.utc)
        start = datetime.fromisoformat(row["startedAtUtc"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(report["completedAtUtc"].replace("Z", "+00:00"))
        if not start <= end <= now or (now - start).total_seconds() >= spec.reuse_across_tasks_seconds:
            if decision is not None:
                decision["reason"] = "expired" if start <= end <= now else "invalid-time"
            return None
        return row["result"], origin
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def validated_check_report(root: Path, state: dict[str, Any], *, allow_previous: bool = False) -> dict[str, Any]:
    """Validate report integrity, coverage and inputs without executing commands."""
    from .runner import _file_set_paths
    records = load_verification(root)["records"]
    record = next((item for item in reversed(records) if item.get("label") == "check"), None)
    if not record or record.get("status") != "pass":
        raise TaskStateError("cannot complete work without a successful check; run work complete")
    try:
        path = (root / record["evidence"][0]).resolve()
        path.relative_to(root.resolve())
        if sha256_file(path) != record.get("reportSha256"):
            raise TaskStateError("check report integrity mismatch; run work complete")
        report = json.loads(path.read_text(encoding="utf-8"))
        binding = report.get("verificationBinding") or {}
        if report.get("status") != "pass" or not str(report.get("mode", "")).startswith("check-"):
            raise TaskStateError("verification is not a completed check run")
        previous = binding.get("taskId") != state.get("taskId")
        if binding.get("version") != 1 or (previous and not allow_previous):
            raise TaskStateError("check is not bound to the current task; run work complete")
        if previous:
            if (not binding.get("taskId") or record.get("verificationKind") != "machine-check"
                    or Path(binding["configPath"]) != Path("agent-tools.json")
                    or report.get("mode") != "check-affected"):
                raise TaskStateError("previous report is not a canonical affected check")
            if any(r.get("status") != "pass" for r in records[records.index(record) + 1:]):
                raise TaskStateError("unsuccessful verification after previous check")
            completed = datetime.fromisoformat(report["completedAtUtc"].replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - completed).total_seconds()
            if age < 0:
                raise TaskStateError("previous check timestamp is in the future")
        elif report.get("completedAtUtc", "") < state.get("startedAtUtc", ""):
            raise TaskStateError("verification is older than the current task")
        config = load_check_config(root, Path(binding["configPath"]))
        if (binding.get("engineFingerprint") != engine_fingerprint()
                or binding.get("configFingerprint") != config_identity(root, config)):
            raise TaskStateError("check engine/config is stale; run work complete")
        policy = load_policy(config.policy_path)
        selection = report["selection"]
        from .config_impact import scoped_plan
        plan = policy.plan(selection["profile"], selection["changedFiles"],
                           inherited_links=selection.get("inheritedRelatedProjects") is True)
        if selection.get("fallbackFull"):
            plan.fallback_full = True
        plan = apply_selection_safety_guards(plan, config)
        changed = git_changed_files(root)
        current_profile = "affected" if "affected" in policy.profiles else selection["profile"]
        current_plan = apply_selection_safety_guards(scoped_plan(root, policy, current_profile,
            {"__unknown_current_change__"} if changed is None else changed | set(state.get("changedFiles", []))), config)
        required = set(config.suite_order) if changed is None else {item["id"] for item in current_plan.selected}
        current_groups = {item["id"] for item in current_plan.selected_application_groups}
        prior_groups = {item["id"] for item in plan.selected_application_groups}
        if not current_groups.issubset(prior_groups):
            raise TaskStateError("current changes exceed check group coverage; run work complete")
        covered = {item["id"] for item in plan.selected}
        if previous and (changed is None or not (changed or state.get("changedFiles")) or current_plan.fallback_full):
            required = set(config.suite_order)
        if previous and not covered:
            raise TaskStateError("previous report contains no suites")
        if not required.issubset(covered):
            raise TaskStateError("current changes exceed check coverage; run work complete")
        inventory = FileInventory(root, config.ignore)
        stale = []
        for suite in sorted(covered):
            spec = config.commands[suite]
            files = _file_set_paths(root, spec.file_set, config.ignore) if spec.file_set else []
            row = report.get("checks", {}).get(suite) or {}
            result = row.get("result", {})
            if previous:
                ttl = spec.reuse_across_tasks_seconds
                if not ttl:
                    raise TaskStateError(f"cross-task reuse disabled for {suite}")
                started = datetime.fromisoformat(row["startedAtUtc"].replace("Z", "+00:00"))
                if started > completed or (datetime.now(timezone.utc) - started).total_seconds() >= ttl:
                    raise TaskStateError(f"previous PASS expired for {suite} (TTL {ttl}s)")
                key = binding["suites"].get(suite)
                if not _physical_task_suite(report, suite, key):
                    raise TaskStateError(f"no stable physical PASS for {suite}")
                if key != suite_key(root, config, current_plan, suite, inventory.hashes(spec.inputs, files)):
                    paths = sorted((changed or set()) | set(state.get("changedFiles", [])))
                    detail = ". Changed paths: " + ", ".join(paths[:5]) if paths else ""
                    raise TaskStateError(f"inputs, environment or execution changed for {suite}" + detail)
            if "nestedReuse" in row:
                origin = row["nestedReuse"]
                parent = origin["parent"]
                source = report["checks"][parent]
                receipt = source["nestedEvidence"][suite]
                if (parent not in covered or suite not in config.commands[parent].nested_suites
                        or source.get("status") != "pass" or source.get("exitCode") != 0
                        or source.get("timedOut") or not receipt.get("key")
                        or receipt["key"] != binding["suites"].get(suite)
                        or origin != {"parent": parent, **receipt} or result != {"exitCode": 0}):
                    stale.append(suite + " (nested execution provenance)")
                    continue
            if "crossTaskReuse" in row:
                origin = row["crossTaskReuse"]
                source = _bound_task_report(root, origin["report"], origin["reportSha256"],
                                            dict(binding, taskId=origin["taskId"]), "")
                match = cross_suite(root, (source, origin) if source else None, binding, plan,
                                    spec, suite, binding["suites"].get(suite))
                if not match or match != (result, origin):
                    stale.append(suite + " (previous task provenance or TTL)")
                    continue
            if "taskReuse" in row:
                origin_row = _task_reuse_origin(root, row["taskReuse"], binding,
                    state.get("startedAtUtc", ""), suite, binding["suites"].get(suite))
                if (not spec.reuse_within_task or origin_row is None or origin_row.get("result") != result):
                    stale.append(suite + " (task reuse provenance)")
                    continue
            if (binding["suites"].get(suite) != suite_key(root, config, plan, suite, inventory.hashes(spec.inputs, files))
                    or missing_required(root, spec.requires)
                    or not cached_outputs_match(root, spec.outputs, result)):
                stale.append(suite)
        if binding.get("globalInputs") is not None and binding["globalInputs"] != inventory.hashes(config.certification.global_inputs):
            stale.append("certification global inputs")
        if stale:
            raise TaskStateError("verification inputs/outputs are stale: " + ", ".join(stale) + "; run work complete")
        return report
    except TaskStateError:
        raise
    except (OSError, ValueError, KeyError, IndexError, TypeError, CheckConfigError, PolicyError) as exc:
        raise TaskStateError(f"cannot validate check evidence: {exc}; run work complete") from exc
