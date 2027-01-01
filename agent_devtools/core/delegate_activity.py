"""Local receipts only. Never infer verification success from an advisory."""
from contextlib import contextmanager
import json
import sqlite3
import threading
import time


@contextmanager
def heartbeat(store, root, job, interval=5):
    stopped = threading.Event()

    def pulse():
        while not stopped.wait(interval):
            try:
                with store(root) as db:
                    db.execute("UPDATE jobs SET result=? WHERE id=? AND status='running'",
                               (json.dumps({"heartbeat": time.time()}), job))
            except (OSError, sqlite3.Error, ValueError):
                # Liveness is determined by the worker lease, even when storage is busy.
                continue

    thread = threading.Thread(target=pulse, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        thread.join()


def track(db, task, status, result):
    """Fold native stage timeouts by task, stage and exact native input key."""
    stages = result.pop("_stages", {})
    reused = result.pop("_reusedReport", False)
    if not stages:
        return
    previous = db.execute("""SELECT result FROM jobs WHERE task=? AND status IN ('fail','pass')
                             ORDER BY created DESC, rowid DESC LIMIT 1""", (task,)).fetchone()
    pending = json.loads(previous[0]).get("_pending", {}) if previous else {}
    for name, row in stages.items():
        key = row.get("resumeKey")
        if not isinstance(key, str) or not key:
            continue
        if row.get("status") == "timeout":
            old = pending.get(name, {})
            attempts = old["attempts"] + 1 if old.get("key") == key else 1
            pending[name] = dict(key=key, attempts=attempts)
            result.setdefault("timeouts", {})[name] = attempts
        elif (status == "pass" and row.get("status") == "pass" and
              pending.get(name, {}).get("key") == key and not reused
              and not any(row.get(k) for k in ("taskReuse", "crossTaskReuse", "nestedReuse"))
              and (row.get("cache") or {}).get("status") != "hit" and row.get("exitCode") == 0):
            result.setdefault("recovered", []).append(name)
            del pending[name]
    if pending:
        result["_pending"] = pending


def stats(db):
    counters = dict(jobs=0, passed=0, failed=0, interrupted=0, blocked=0, stale=0,
                    checks=0, reused=0, timeouts=0, recovered=0, classified=0, unavailable=0)
    if db is None:
        return counters
    for status, raw in db.execute("SELECT status,result FROM jobs WHERE status NOT IN ('queued','running')"):
        row = json.loads(raw)
        counters["jobs"] += 1
        field = {"pass": "passed", "fail": "failed"}.get(status, status)
        if field in ("passed", "failed", "interrupted", "blocked", "stale"):
            counters[field] += 1
        for key in ("checks", "reused"):
            counters[key] += row.get(key, 0)
        for key in ("timeouts", "recovered"):
            counters[key] += len(row.get(key, ()))
        if row.get("advice") == "unavailable":
            counters["unavailable"] += 1
        elif " (diagnostic " in row.get("advice", ""):
            counters["classified"] += 1
    return counters
