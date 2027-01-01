"""Read-only local coverage and worker diagnostics. No network or raw model output."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import statistics
import time
from collections import Counter


def _writable(path):
    while not path.exists() and path.parent != path:
        path = path.parent
    return os.access(path, os.W_OK)


def deliveries(root, now):
    from .workspace import default_work_root
    path = default_work_root(root, create=False) / "cli-overhead.jsonl"
    count = 0
    if path.is_symlink() or not path.is_file():
        return None
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            offset = max(0, size - 2*1024*1024)
            stream.seek(offset)
            rows = stream.read(size-offset).splitlines()[int(bool(offset)):]
    except OSError:
        return None
    for line in rows:
        try:
            row = json.loads(line)
            if (isinstance(row, dict) and row.get("format") == "agent-devtools-cli-overhead"
                    and row.get("exitCode") == 0 and type(row.get("maidenDisplayed")) is int
                    and (now-7*86400)*1e9 <= row.get("recordedAtUnixNs",0) <= now*1e9):
                count += row["maidenDisplayed"]
        except (ValueError,TypeError,RecursionError):
            continue
    return count


def snapshot(root):
    from .. import maiden as m
    path = str(root.resolve())
    queue = m.directory() / "queue.sqlite"
    now = time.time()
    facts = dict(authorized=False, writableHere=_writable(queue) and _writable(queue.parent),
                 worker="sleeping", lastScan="never", eventsAvailable=False, recordedDisplays7d=deliveries(root,now))
    issues = []
    route = None
    try:
        if m.selection(root):
            route = m.provider(root)
            facts["authorized"] = True
        else:
            issues.append("disabled")
    except (ValueError, OSError, RuntimeError):
        issues.append("authorization-unavailable")
    keys = {key for key, *_ in m.candidates(root,route,diagnostics=facts)}
    facts["candidates"] = len(keys)
    facts["possiblePairs"] = facts["active"]*(facts["active"]-1)//2
    if not facts["writableHere"]:
        issues.append("heartbeat-read-only")
    if facts["semantic"] != "ready":
        issues.append(facts["semantic"] if facts["semantic"] != "disabled" else "embeddings-disabled")
    results = {}
    seen = set()
    feedback = {}
    if queue.is_file():
        try:
            with m.read_database() as db:
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                paused, until = db.execute("SELECT paused,cooldown FROM control").fetchone()
                if paused:
                    facts["worker"] = "paused"
                    issues.append("paused")
                elif m.worker_active():
                    facts["worker"] = "yielding" if until>now else "running"
                row = db.execute("SELECT state,pulse,scanned,retry FROM projects WHERE root=?", (path,)).fetchone()
                if row:
                    state, pulse, scanned, retry = row
                    facts.update(lastScan=state, pulseAgeSeconds=max(0,int(now-pulse)), scanDue=pulse>scanned,
                                 retrySeconds=max(0,int(retry-now)))
                    if state == "blocked":
                        issues.append("last-scan-blocked")
                if route:
                    results = {k:v for k,v in db.execute("SELECT key,verdict FROM results WHERE root=?", (path,))
                               if k in keys and v in m.VERDICTS}
                    seen = {k for k, in db.execute("SELECT key FROM details WHERE root=? AND seen=1", (path,))}
                    if "feedback" in tables:
                        feedback = {k:a for k,a,t in db.execute("SELECT key,action,stamp FROM feedback WHERE root=?", (path,))
                                    if k in results and (a in ("dismiss","accept") or a=="defer" and t+86400>now)}
                if "events" in tables:
                    history = db.execute("SELECT outcome,duration,stamp FROM events WHERE root=? AND stamp>=? ORDER BY stamp DESC,rowid DESC",
                                         (path, now-7*86400)).fetchall()
                    durations = [d for v,d,_ in history if v in m.VERDICTS and d is not None]
                    errors = Counter(v for v,_,_ in history if v in ("provider-error","response-error",
                                                                  "analysis-error","authorization-error","profile-error"))
                    if history and (history[0][0] in m.VERDICTS or history[0][0] in errors):
                        facts["lastOutcome7d"] = history[0][0]
                        if "last_worker" in tables:
                            worker = db.execute("SELECT build FROM last_worker WHERE root=? AND stamp=?",
                                                (path, history[0][2])).fetchone()
                            if worker and isinstance(worker[0], str) and re.fullmatch(
                                    r"(?:source|local|global)/[0-9]{1,6}(?:[.][0-9]{1,6}){2}(?:-[a-f0-9]{12})?", worker[0]):
                                facts["lastWorker"] = worker[0]
                    facts.update(eventsAvailable=True, evaluations7d=len(durations), errors7d=dict(errors),
                                 medianSeconds7d=round(statistics.median(durations),3) if durations else None)
        except (sqlite3.Error, OSError, TypeError):
            issues.append("queue-unavailable")
    findings = {k for k,v in results.items() if v != "distinct"}
    pending = len(keys)-len(results)
    facts.update(evaluated=len(results), pending=pending, findings=len(findings),
                 open=len(findings-feedback.keys()), unread=len(findings-feedback.keys()-seen),
                 feedback=dict(Counter(feedback.values())), verdicts=dict(Counter(results.values())))
    if keys and route and not pending and facts["lastScan"] == "blocked" and "queue-unavailable" not in issues:
        issues.append("current-pairs-already-evaluated")
    if not keys:
        issues.append("no-candidates")
    elif not route or "queue-unavailable" in issues:
        facts.update(evaluated=None, pending=None, findings=None, open=None, unread=None)
    elif pending and facts["worker"]=="sleeping":
        issues.append("waiting-for-activity")
    elif not pending and not findings:
        issues.append("all-distinct")
    elif findings and not facts["open"]:
        issues.append("all-reviewed-or-deferred")
    return dict(facts,diagnostics=issues)


def show(root, as_json):
    data = snapshot(root)
    if as_json:
        print(json.dumps(data, sort_keys=True))
        return
    print("MAIDEN · {worker} · authorized={authorized} · last scan={lastScan}".format(**data))
    print("  embeddings: {cached}/{active} · compared {compared}/{possiblePairs} pairs".format(**data))
    print("  candidates={candidates} · evaluated={evaluated} · pending={pending} · findings={findings} · open={open} · unread={unread}".format(**data))
    if data["verdicts"]:
        print("  verdicts:", data["verdicts"], "· feedback:", data["feedback"])
    if data["eventsAvailable"]:
        if data.get("lastOutcome7d"):
            print("  latest event (7d):", data["lastOutcome7d"], "· worker:", data.get("lastWorker", "unknown"))
        print("  7d recorded: {evaluations7d} evaluations · median seconds={medianSeconds7d} · errors={errors7d}".format(**data))
    else:
        print("  7d history unavailable")
    if data["recordedDisplays7d"] is not None:
        print("  recorded displays (7d log tail):",data["recordedDisplays7d"])
    if data["diagnostics"]:
        print("  diagnostics:", " · ".join(data["diagnostics"]))


def source_review(maintenance):
    """Call out changed symbols with unchanged knowledge. No semantic conclusion."""
    groups = {}
    for item in maintenance.get("candidates", []):
        if item.get("revisionChange") != "unchanged":
            continue
        for reason in item.get("reasons", []):
            if "#symbol:" not in reason.get("anchor", ""):
                continue
            if reason["kind"] == "source-unavailable":
                label = "check missing links"
            elif reason["kind"] == "source-changed" and reason.get("granularity") == "symbol":
                label = "compare unchanged rules with changed symbols"
            else:
                continue
            ids = groups.setdefault(label, [])
            if item["knowledgeId"] not in ids:
                ids.append(item["knowledgeId"])
    return groups
