"""Presentation-only verification contract. Never infer PASS or execute work."""


def check_result(report):
    checks = report.get("checks") or {}
    return {
        "status": report.get("status", "unknown"),
        "evidence": report.get("runDirectory"),
        "message": report.get("message"),
        "resumable": report.get("resumable"),
        "currentStage": report.get("currentStage"),
        "checks": {name: {
            **{k: row[k] for k in ("status", "exitCode", "diagnostics", "log",
                                  "declaredEvidenceTypes", "nestedReuse", "nestedFallback",
                                  "taskReuse", "crossTaskReuse", "taskReuseDiagnostic") if k in row},
            "cache": (row.get("cache") or {}).get("status")}
            for name, row in checks.items()},
    }


def suite_lines(report, selected, *, compact=True):
    """Group only successful equal outcomes, retaining all exceptional diagnostics."""
    status = str(report.get("status", "unknown")).upper()
    groups = {}
    lines = []
    for suite in selected:
        row = (report.get("checks") or {}).get(suite) or {}
        cache = (row.get("cache") or {}).get("status")
        suffix = " · reuse=task PASS" if row.get("taskReuse") else f" · cache={cache}" if cache else ""
        if row.get("nestedReuse"):
            suffix = " · nested PASS in " + row["nestedReuse"]["parent"]
        if row.get("nestedFallback"):
            suffix += " · nested fallback: " + row["nestedFallback"]["reason"]
        if row.get("crossTaskReuse"):
            suffix = " · reuse=previous task PASS"
        decision = row.get("taskReuseDiagnostic", {})
        reason = decision.get("reason")
        if reason == "cross-task-policy-disabled-same-key":
            suffix += " · repeated key: review reuseAcrossTasksSeconds for deterministic suites only"
        if reason and not reason.startswith("reused") and reason != "no-current-bound-prior-pass":
            suffix += " · " + reason
            if decision.get("changed"):
                suffix += " (" + ", ".join(decision["changed"]) + ")"
            elif reason == "key-changed":
                suffix += " (component unknown)"
        label = str(row.get("status", "not-run")) + suffix
        if compact and status == "PASS" and row.get("status") == "pass" and not row.get("diagnostics"):
            groups.setdefault(label, []).append(suite)
        else:
            lines.append(f"  {suite}: {label}")
    lines.extend(f"  {', '.join(names)}: {label}" for label, names in groups.items())
    return lines
