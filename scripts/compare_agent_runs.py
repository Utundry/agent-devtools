#!/usr/bin/env python3
"""Offline, paired A/B/C benchmark for Agent DevTools. Standard library only.

This evaluates externally recorded runs. It does not run an LLM, judge the
quality of a patch, or infer platform token usage from the CLI byte counter.
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import math
import re
import statistics
import sys
from pathlib import Path
from typing import Any

ARMS = ("A", "B", "C")
METRICS = {
    "modelInputTokens": "tokens", "modelOutputTokens": "tokens",
    "toolCalls": "calls", "repeatedReads": "reads", "elapsedMs": "ms",
    "recoveryMs": "ms", "cliCalls": "calls", "cliStdoutBytes": "bytes",
    "cliStderrBytes": "bytes", "cliDurationMs": "ms",
}
CLI_METRICS = ("cliCalls", "cliStdoutBytes", "cliStderrBytes", "cliDurationMs")
SHA = re.compile(r"[0-9a-f]{64}\Z")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\Z")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def is_sha(value: Any) -> bool:
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def validate_plan(plan: Any) -> None:
    require(isinstance(plan, dict) and plan.get("format") == "agent-devtools-abc-plan"
            and type(plan.get("formatVersion")) is int and plan["formatVersion"] == 1, "invalid plan format")
    arms = plan.get("arms")
    require(isinstance(arms, dict) and set(arms) == set(ARMS), "plan must contain exactly A/B/C")
    require(arms["A"] is None, "A must have no DevTools")
    for arm in ("B", "C"):
        require(isinstance(arms[arm], str) and VERSION.fullmatch(arms[arm]) is not None,
                f"{arm} requires exact runtime version")
    require(arms["B"] != arms["C"], "B and C must use distinct versions")
    for key in ("model", "environment", "budget", "measurementProtocol"):
        require(isinstance(plan.get(key), dict) and bool(plan[key]), f"plan requires {key} object")
    require(nonempty(plan["model"].get("id")), "model.id required")
    repetitions = plan.get("repetitions")
    require(type(repetitions) is int and 1 <= repetitions <= 100, "repetitions must be 1..100")
    cases = plan.get("cases")
    require(isinstance(cases, list) and bool(cases), "plan requires nonempty cases")
    seen = set()
    for case in cases:
        require(isinstance(case, dict) and nonempty(case.get("id")), "case requires ID")
        require(case["id"] not in seen, "duplicate case ID")
        seen.add(case["id"])
        for key in ("sourceSha256", "knowledgeSha256", "taskSha256", "acceptanceSha256"):
            require(is_sha(case.get(key)), f"{case['id']}: invalid {key}")
        criteria = case.get("criteria")
        require(isinstance(criteria, list) and bool(criteria) and all(nonempty(x) for x in criteria)
                and len(set(criteria)) == len(criteria), "criteria must be unique nonempty IDs")


def schedule(plan: dict) -> list[dict]:
    validate_plan(plan)
    permutations = list(itertools.permutations(ARMS))
    result = []
    for index, case in enumerate(plan["cases"]):
        for repetition in range(1, plan["repetitions"] + 1):
            order = permutations[(index + repetition - 1) % len(permutations)]
            for arm in order:
                result.append({"caseId": case["id"], "repetition": repetition, "arm": arm,
                               "runtimeVersion": plan["arms"][arm]})
    return result


def metric(value: Any, name: str) -> dict | None:
    if value is None:
        return None
    require(isinstance(value, dict), f"{name}: expected measurement object or null")
    number = value.get("value")
    require(type(number) in (int, float) and number >= 0 and math.isfinite(number), f"{name}: invalid value")
    if METRICS[name] != "ms":
        require(type(number) is int, f"{name}: integer required")
    require(nonempty(value.get("source")) and nonempty(value.get("evidence")), f"{name}: source/evidence required")
    allowed = {"platform"} if name.startswith("model") else ({"devtools-cli-log"} if name in CLI_METRICS else {"platform", "observer"})
    require(value.get("kind") in allowed, f"{name}: invalid measurement kind (estimates not accepted)")
    return value


def validate_runs(plan: dict, runs: Any) -> dict:
    validate_plan(plan)
    require(isinstance(runs, list), "runs must be a JSON array")
    expected = {(r["caseId"], r["repetition"], r["arm"]): r for r in schedule(plan)}
    cases = {case["id"]: case for case in plan["cases"]}
    fingerprint = digest(plan)
    found = {}
    sessions = set()
    for run in runs:
        require(isinstance(run, dict), "run must be an object")
        require(nonempty(run.get("caseId")) and type(run.get("repetition")) is int
                and run.get("arm") in ARMS, "invalid run identity")
        key = (run["caseId"], run["repetition"], run["arm"])
        require(key in expected and key not in found, f"unexpected or duplicate run {key}")
        require(run.get("planFingerprint") == fingerprint, f"{key}: plan fingerprint mismatch")
        require("runtimeVersion" in run and run["runtimeVersion"] == expected[key]["runtimeVersion"], f"{key}: runtime version mismatch")
        require(run.get("caseFingerprint") == digest(cases[key[0]]), f"{key}: case fingerprint mismatch")
        session = run.get("sessionId")
        require(nonempty(session) and session not in sessions, f"{key}: missing or reused session ID")
        sessions.add(session)
        require(run.get("isolationConfirmed") is True, f"{key}: isolated start must be confirmed")
        require(run.get("status") in ("completed", "blocked", "aborted"), f"{key}: invalid completion status")
        require(nonempty(run.get("artifactEvidence")), f"{key}: artifact/run evidence required")
        quality = run.get("acceptance")
        require(isinstance(quality, dict) and set(quality) == set(cases[key[0]]["criteria"]), f"{key}: acceptance criteria mismatch")
        for criterion, result in quality.items():
            require(isinstance(result, dict) and result.get("status") in ("pass", "fail", "not-run")
                    and nonempty(result.get("evidence")), f"{key}: invalid criterion {criterion}")
        metrics = run.get("metrics")
        require(isinstance(metrics, dict) and set(metrics) <= set(METRICS), f"{key}: unknown metric")
        for name, value in metrics.items():
            metric(value, name)
            if key[2] == "A" and name in CLI_METRICS:
                require(value is None, "DevTools CLI metrics are not applicable to arm A")
        found[key] = run
    return found


def accepted(run: dict) -> bool:
    return run["status"] == "completed" and all(x["status"] == "pass" for x in run["acceptance"].values())


def compare(plan: dict, runs: list[dict]) -> dict:
    found = validate_runs(plan, runs)
    expected = schedule(plan)
    groups = [(c["id"], r) for c in plan["cases"] for r in range(1, plan["repetitions"] + 1)]
    missing = [row for row in expected if (row["caseId"], row["repetition"], row["arm"]) not in found]
    quality = {}
    for arm in ARMS:
        values = [r for k, r in found.items() if k[2] == arm]
        quality[arm] = {"expected": len(groups), "recorded": len(values), "accepted": sum(map(accepted, values)),
                        "notAccepted": sum(not accepted(r) for r in values)}
    comparisons = {}
    for baseline in ("A", "B"):
        rows = [(found.get((*g, baseline)), found.get((*g, "C"))) for g in groups]
        pairs = [(a, c) for a, c in rows if a is not None and c is not None]
        matched = [(a, c) for a, c in pairs if accepted(a) and accepted(c)]
        stats = {}
        for name, unit in METRICS.items():
            if baseline == "A" and name in CLI_METRICS:
                continue
            measurements = []
            for a, c in matched:
                x, y = a["metrics"].get(name), c["metrics"].get(name)
                if x is None or y is None or (x["kind"], x["source"]) != (y["kind"], y["source"]):
                    continue
                measurements.append((x["value"], y["value"]))
            relative = [100 * (y - x) / x for x, y in measurements if x > 0]
            absolute = [y - x for x, y in measurements]
            stats[name] = {"unit": unit, "comparablePairs": len(measurements),
                           "missingOrIncompatiblePairs": len(matched) - len(measurements),
                           "relativePairs": len(relative),
                           "baselineMedian": statistics.median(x for x, _ in measurements) if measurements else None,
                           "candidateMedian": statistics.median(y for _, y in measurements) if measurements else None,
                           "medianChange": statistics.median(absolute) if absolute else None,
                           "medianChangePercent": statistics.median(relative) if relative else None}
        comparisons[f"C-vs-{baseline}"] = {"recordedPairs": len(pairs), "bothAcceptedPairs": len(matched),
                                          "candidateRegressions": sum(accepted(a) and not accepted(c) for a,c in pairs),
                                          "candidateImprovements": sum(not accepted(a) and accepted(c) for a,c in pairs),
                                          "metrics": stats}
    return {"format": "agent-devtools-abc-report", "formatVersion": 1, "planFingerprint": digest(plan),
            "expectedRuns": len(expected), "recordedRuns": len(found), "missingRuns": missing,
            "quality": quality, "comparisons": comparisons,
            "status": "incomplete" if missing else ("quality-regression" if any(
                v["candidateRegressions"] for v in comparisons.values()) else (
                "quality-unmet" if quality["C"]["notAccepted"] else "evaluated")),
            "measurementScope": "recorded-and-both-accepted-pairs-only",
            "certification": "not-automatic; inspect evidence, coverage and uncertainty"}


def collect_cli(path: Path, runtime_version: str) -> dict:
    """A fresh, run-scoped JSONL file only. Missing fields are not zero."""
    raw = path.read_bytes()
    rows = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    require(bool(rows), "empty CLI log; missing measurement is not zero")
    for row in rows:
        require(isinstance(row, dict) and row.get("format") == "agent-devtools-cli-overhead"
                and row.get("formatVersion") == 1 and row.get("toolVersion") == runtime_version,
                "CLI log format or runtime mismatch; isolate each run and disable updates")
    evidence = f"sha256:{hashlib.sha256(raw).hexdigest()}"
    def measurement(value):
        return {"value": value, "kind": "devtools-cli-log", "source": "cli-overhead-v1-text-streams", "evidence": evidence}
    result = {"cliCalls": measurement(len(rows))}
    for name, field in (("cliStdoutBytes", "stdoutBytes"), ("cliStderrBytes", "stderrBytes"), ("cliDurationMs", "durationMs")):
        values = [r.get(field) for r in rows]
        if any(v is None for v in values):
            result[name] = None
        else:
            for value in values:
                metric(measurement(value), name)
            result[name] = measurement(sum(values))
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("schedule"); p.add_argument("plan", type=Path)
    p = sub.add_parser("compare"); p.add_argument("plan", type=Path); p.add_argument("runs", type=Path)
    p = sub.add_parser("collect-cli"); p.add_argument("log", type=Path); p.add_argument("--runtime-version", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "collect-cli":
            result = collect_cli(args.log, args.runtime_version)
        else:
            plan = json.loads(args.plan.read_text(encoding="utf-8"))
            if args.command == "schedule":
                validate_plan(plan)
                result = {"planFingerprint": digest(plan), "caseFingerprints": {c["id"]: digest(c) for c in plan["cases"]},
                          "schedule": schedule(plan)}
            else:
                result = compare(plan, json.loads(args.runs.read_text(encoding="utf-8")))
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 1 if result.get("status") in ("incomplete", "quality-regression", "quality-unmet") else 0
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        print(f"benchmark: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
