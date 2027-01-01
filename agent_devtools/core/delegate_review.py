"""Task-scoped knowledge review. No new model inputs, permissions or decisions."""
from functools import lru_cache


def _signal(reason):
    kind = reason["kind"]
    if kind == "source-unavailable":
        return 0, "check-link"
    if kind == "source-changed":
        if reason.get("granularity") in ("symbol", "section"):
            return 1, "compare-" + reason["granularity"]
        return 2, "inspect-file"
    return (3, "component") if kind == "component-overlap" else (4, "dependency")


def priority(row):
    level = min((_signal(r)[0] for r in row["reasons"]), default=5)
    return level, row.get("revisionChange") != "unchanged"


@lru_cache(maxsize=16)
def _focus(root, task_id, pulse_time):
    # Only IDs and ranks survive this call. Never run Git in the model worker.
    from ..work.guidance import maintenance_preview
    from ..work.state import load_task_state
    task = load_task_state(root)
    if not task or task["taskId"] != task_id:
        return {}
    maintenance = maintenance_preview(root, task, git={})
    return {r["knowledgeId"]: priority(r) for r in maintenance.get("candidates", [])}


def prioritize(root, pulse_time, todo):
    """Stable order within tiers. Never extend or filter the authorized queue."""
    if len(todo) < 2:
        return
    from ..work.state import load_task_state
    from .workspace import default_work_root
    try:
        if not (default_work_root(root, create=False) / "task.json").is_file():
            return
        task = load_task_state(root)
        if task:
            focus = _focus(root, task["taskId"], pulse_time)
            todo.sort(key=lambda job: min(focus.get(k, (6, True)) for k in job[1:3]))
    except Exception:
        return  # Missing task metadata must not disable ordinary MAIDEN work.


def attach(payload, root, maintenance, *, full=False):
    from . import maiden_findings
    candidates = maintenance.get("candidates", [])
    ids = {row["knowledgeId"] for row in candidates}
    status = "no-matches"
    findings = []
    if ids:
        try:
            from .. import maiden
            if maiden.selection(root):
                findings = maiden_findings.current(root, ids=ids, scoped=True)
                status = "available" if findings else "no-current-findings"
            else:
                status = "disabled"
        except Exception:
            status = "unavailable"
    ranks = {row["knowledgeId"]: priority(row) for row in candidates}
    findings.sort(key=lambda f: (f["suggestion"] != "conflict",
                                 min(ranks.get(k, (6, True)) for k in f["records"])))
    if findings:
        payload["maidenFindings"] = [{k: f[k] for k in ("id", "suggestion", "records")}
                                     for f in findings[:3]]
    conflicts = {k: f["id"] for f in findings if f["suggestion"] == "conflict" for k in f["records"]}
    ordered = sorted(candidates, key=lambda row: (row["knowledgeId"] not in conflicts, priority(row)))
    items = []
    for row in (ordered if full else ordered[:4]):
        ident = row["knowledgeId"]
        reason = min(row["reasons"], key=_signal)
        item = dict(knowledgeId=ident, action=_signal(reason)[1],
                    revisionChange=row["revisionChange"], evidence=reason)
        if ident in conflicts:
            item.update(action="compare-rules", finding=conflicts[ident])
        items.append(item)
    count = maintenance.get("candidateCount", len(candidates))
    payload["delegateReview"] = dict(
        status=maintenance.get("status", "not-observed"), candidateCount=count,
        omitted=count - len(items), maiden=status, findingCount=len(findings),
        items=items, advisory=True,
    )


def preview(root):
    from ..work.guidance import maintenance_preview
    from ..work.state import load_task_state, TaskStateError
    task = load_task_state(root)
    if not task:
        raise TaskStateError("begin a task before delegate review")
    payload = {}
    attach(payload, root, maintenance_preview(root, task), full=True)
    if (load_task_state(root) or {}).get("taskId") != task["taskId"]:
        raise TaskStateError("task changed during review")
    return payload


def display(payload):
    from .maiden_findings import display as display_findings
    review = payload["delegateReview"]
    print("REVIEW · {status} · {candidateCount} candidates · MAIDEN {maiden} · advisory".format(**review))
    if review["status"] != "observed":
        print("  No comparison available. Check the task baseline and knowledge sources.")
    for item in review["items"][:4]:
        evidence = item["evidence"]
        print("  {knowledgeId} · {action} · {revisionChange} · ".format(**item)
              + evidence.get("anchor", evidence["kind"])
              + (" · maiden read " + item["finding"] if "finding" in item else ""))
    if len(review["items"]) > 4:
        print(f"  +{len(review['items']) - 4} more · delegate review --json")
    if review["omitted"]:
        print(f"  {review['omitted']} outside source observation limit")
    display_findings(payload)
