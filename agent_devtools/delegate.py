"""One native check at a time, short-lived workers and task-local receipts."""
from __future__ import annotations

from contextlib import closing, contextmanager
import json
import os
import re
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import uuid

from .core.delegate_activity import heartbeat, stats, track
from .core.configuration import read_config, require_locks
from .core.workspace import default_work_root
from .work.state import load_task_state, TaskStateError


def configure(parser):
    commands = parser.add_subparsers(dest="action", required=True)
    check = commands.add_parser("check", help="run native affected checks for this task")
    check.add_argument("--profile", choices=["affected"], default="affected")
    check.add_argument("--background", action="store_true")
    check.add_argument("--notify", choices=["silent", "summary", "escalate"])
    run = commands.add_parser("run", help="run a named check scenario from agent-tools.json")
    run.add_argument("scenario")
    status = commands.add_parser("status", help="inspect current task job and revalidate PASS")
    status.add_argument("job", nargs="?")
    review = commands.add_parser("review", help="rank affected knowledge and current MAIDEN findings before completion")
    metrics = commands.add_parser("stats", help="local historical delegate counters, without task or diagnostic text")
    bench = commands.add_parser("benchmark", help="compare triage against 24 fixed synthetic diagnostics")
    bench.add_argument("--provider", required=True, help="provider authorized for synthetic generation")
    bench.add_argument("--native", action="store_true", help="omit JSON Schema for comparison")
    release = commands.add_parser("release", help="preview the ADT source release. Publishing requires user approval")
    release.add_argument("version")
    release.add_argument("--publish", action="store_true")
    release.add_argument("--approved-head", help="exact source commit approved for publication")
    for command in (check, run, status, review, metrics, bench, release):
        command.add_argument("--json", action="store_true", dest="json_output")


def settings(root):
    options = read_config(root).get("delegate", {})
    if (not isinstance(options, dict) or set(options) - {"notify", "triage", "scenarios"}
            or options.get("notify", "summary") not in ("silent", "summary", "escalate")
            or type(options.get("triage", False)) is not bool):
        raise ValueError("invalid delegate settings")
    scenarios = options.get("scenarios", {})
    if not isinstance(scenarios, dict):
        raise ValueError("expected named delegate scenarios")
    for name, row in scenarios.items():
        if (not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", name) or not isinstance(row, dict)
                or set(row) - {"operation", "background", "notify"} or row.get("operation") != "check"
                or type(row.get("background", False)) is not bool
                or row.get("notify", "summary") not in ("silent", "summary", "escalate")):
            raise ValueError("invalid check scenario; executable commands and publication are not allowed")
    return options


def _directory(root):
    return default_work_root(root, create=False) / "delegate"


@contextmanager
def _store(root):
    directory = _directory(root)
    if directory.resolve() != directory:
        raise ValueError("linked job directory")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / "jobs.sqlite"
    if path.is_symlink():
        raise ValueError("linked job store")
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY, task TEXT, created REAL, notify TEXT,
            status TEXT, result TEXT DEFAULT '{}', delivered INTEGER DEFAULT 0)""")
        db.execute("BEGIN IMMEDIATE")
        yield db


@contextmanager
def _lease(root):
    # A separate OS-backed lock survives PID namespaces and is released on exit.
    path = _directory(root) / "worker.sqlite"
    if path.resolve() != path:
        raise ValueError("linked worker lock")
    with closing(sqlite3.connect(path, timeout=0)) as db:
        try:
            db.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY and "locked" not in str(exc):
                raise
            yield False
        else:
            yield True


def busy(root):
    if not (_directory(root) / "jobs.sqlite").exists():
        return False
    try:
        with _store(root) as db:
            return _pending(root, db)
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise TaskStateError("cannot verify delegated check status") from exc


def _pending(root, db):
    row = db.execute("SELECT * FROM jobs WHERE status IN ('queued','running')").fetchone()
    if not row:
        return False
    if row["status"] == "queued" and time.time() - row["created"] < 30:
        return True
    with _lease(root) as free:
        if not free:
            return True
    db.execute("UPDATE jobs SET status='interrupted' WHERE id=?", (row["id"],))
    return False


def _ready(root):
    from .profiles import load_profile
    from .work.completion import _require_ready_task
    require_locks(root)
    state = _require_ready_task(root)
    if state["status"] != "active" or load_profile(root).verification_mode != "check":
        raise TaskStateError("expected an active task with native checks")
    return state



def failure_excerpt(checks, failed):
    """Use native diagnostics only. No raw-log reads and no generated explanation."""
    from .core.delegate_triage import SENSITIVE
    from .core.diagnostics import normalize_diagnostic_line
    candidates = []
    for name in failed[:3]:
        for raw in (checks.get(name, {}).get("diagnostics") or [])[:8]:
            if isinstance(raw, str):
                text = normalize_diagnostic_line(raw)
                if text and not SENSITIVE.search(text):
                    candidates.append((name, text))
    cause = next((item for item in candidates if re.match(
        r"^[A-Za-z_][.\w]*(?:Error|Exception):", item[1])), None)
    if cause is None:
        cause = next((item for item in candidates if not item[1].startswith("Traceback")), None)
    if cause:
        name, text = cause
        return dict(suite=name, text=text[:240], truncated=len(text)>240,
                    basis="native-diagnostic")
    return None

def _run(root, task):
    from .work.completion import _run_development_verification
    from .check.freshness import validated_check_report
    from .core.delegate_triage import triage
    state = _ready(root)
    if state["taskId"] != task:
        return "stale", {}
    try:
        report = validated_check_report(root, state)
        reused = True
    except TaskStateError:
        reports = []
        code, _ = _run_development_verification(root, no_cache=False, resume=False, sink=reports.append)
        if not reports:
            return "blocked", {"reason": "native-check-unavailable"}
        report = reports[0]
        if code and report.get("status") == "pass":
            return "blocked", {"reason": "inconsistent-exit"}
        reused = False
    if (report.get("verificationBinding", {}).get("taskId") != task
            or (load_task_state(root) or {}).get("taskId") != task):
        return "stale", {}
    checks = report.get("checks", {})
    result = dict(report=str(Path(report["runDirectory"]) / "report.json"), checks=len(checks),
                  reused=len(checks) if reused else sum(bool(r.get("taskReuse") or r.get("crossTaskReuse")
                         or r.get("nestedReuse") or r.get("cache", {}).get("status") == "hit") for r in checks.values()))
    result.update(_stages=checks, _reusedReport=reused)
    if report["status"] != "pass":
        failed = [name for name, row in checks.items() if row.get("status") != "pass"]
        result["failed"] = failed
        if excerpt := failure_excerpt(checks, failed):
            result["failureExcerpt"] = excerpt
        else:
            result["diagnosticUnavailable"] = True
        if failed:
            diagnostics = checks[failed[0]].get("diagnostics") or []
            if diagnostics:
                match = re.match(r"^(?:FAIL|ERROR): (test[.A-Za-z0-9_]{0,100})(?: |$)", diagnostics[0])
                if match:
                    result["test"] = match[1]
        try:
            require_locks(root)
            if failed and settings(root).get("triage"):
                result["advice"] = triage(root, checks[failed[0]])
        except (ValueError, RuntimeError, OSError):
            result["advice"] = "unavailable"
        return "fail", result
    return "pass", result


def worker(root, job):
    with _lease(root) as free:
        if not free:
            return
        with _store(root) as db:
            row = db.execute("SELECT * FROM jobs WHERE id=? AND status='queued'", (job,)).fetchone()
            if not row:
                return
            if time.time() - row["created"] >= 30:
                db.execute("UPDATE jobs SET status='interrupted' WHERE id=?", (job,))
                return
            db.execute("UPDATE jobs SET status='running',result=? WHERE id=?",
                       (json.dumps({"heartbeat": time.time()}), job))
        try:
            with heartbeat(_store, root, job):
                status, result = _run(root, row["task"])
        except Exception as exc:
            status, result = "blocked", {"reason": type(exc).__name__}
        with _store(root) as db:
            track(db, row["task"], status, result)
            db.execute("UPDATE jobs SET status=?, result=? WHERE id=?", (status, json.dumps(result), job))


def _start(root, args):
    state = _ready(root)
    options = settings(root)
    if getattr(args, "action", "check") == "run":
        scenario = options.get("scenarios", {}).get(args.scenario)
        if not scenario:
            raise ValueError("unknown check scenario")
        args.background = scenario.get("background", False)
        args.notify = scenario.get("notify")
    if (default_work_root(root) / "active.json").exists():
        raise TaskStateError("native run marker found; inspect check status first")
    job = uuid.uuid4().hex[:16]
    with _store(root) as db:
        if _pending(root, db):
            raise TaskStateError("delegated check in progress; use delegate status")
        db.execute("INSERT INTO jobs(id,task,created,notify,status) VALUES(?,?,?,?,'queued')",
                   (job, state["taskId"], time.time(), args.notify or options.get("notify", "summary")))
    if args.background:
        # Resolve imports from the invoking installation even in globally attached projects.
        source = Path(__file__).resolve().parents[1]
        entry = ("import sys,pathlib; sys.path.insert(0,sys.argv[1]); "
                 "from agent_devtools.delegate import worker; worker(pathlib.Path.cwd(),sys.argv[2])")
        try:
            subprocess.Popen([sys.executable, "-I", "-B", "-c", entry, str(source), job], cwd=root,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=os.name == "posix", close_fds=True)
        except OSError:
            with _store(root) as db:
                db.execute("UPDATE jobs SET status='interrupted' WHERE id=?", (job,))
            raise
        return dict(job=job, status="queued")
    worker(root, job)
    return _result(root, job, consume=True)


def _result(root, job=None, *, consume=False, pending_only=False):
    from .check.freshness import validated_check_report
    state = load_task_state(root)
    if not state or not (_directory(root) / "jobs.sqlite").is_file():
        return None
    with _store(root) as db:
        _pending(root, db)
        row = db.execute("""SELECT * FROM jobs WHERE task=? AND (? IS NULL OR id=?)
            AND (?=0 OR (delivered=0 AND status NOT IN ('queued','running')))
            ORDER BY created DESC LIMIT 1""", (state["taskId"], job, job, pending_only)).fetchone()
        if not row:
            return None
        if pending_only and row["notify"] == "silent":
            db.execute("UPDATE jobs SET delivered=1 WHERE id=?", (row["id"],))
            return None
    result = dict(job=row["id"], status=row["status"], **json.loads(row["result"]))
    result.pop("_pending", None)
    if "heartbeat" in result:
        age = max(0, int(time.time() - result.pop("heartbeat")))
        if result["status"] == "running":
            result["heartbeatAgeSeconds"] = age
    if result["status"] == "pass":
        try:
            require_locks(root)
            latest = validated_check_report(root, state)
            if str(Path(latest["runDirectory"]) / "report.json") != result["report"]:
                result["status"] = "superseded"
        except (TaskStateError, ValueError, OSError):
            result["status"] = "stale"
    if (load_task_state(root) or {}).get("taskId") != state["taskId"]:
        return None
    if consume and row["status"] not in ("queued", "running"):
        with _store(root) as db:
            updated = db.execute("UPDATE jobs SET delivered=1 WHERE id=? AND delivered=0", (row["id"],))
            if pending_only and (not updated.rowcount
                                 or (row["notify"] == "escalate" and result["status"] == "pass")):
                return None
    return result



def wait_for_check(root, task, *, timeout=60):
    """Wait for one current-task receipt without starting or retrying any work."""
    deadline = time.monotonic() + timeout
    watched = None
    delay = .05
    while True:
        if (load_task_state(root) or {}).get("taskId") != task:
            raise TaskStateError("task changed while waiting for delegated check")
        result = _result(root)
        if result is None:
            raise TaskStateError("delegated check receipt unavailable; task remains open")
        if watched is None:
            watched = result["job"]
        if result["job"] != watched:
            raise TaskStateError("delegated check replaced while waiting; task remains open")
        status = result["status"]
        if status not in ("queued", "running"):
            if status in ("fail", "blocked", "interrupted"):
                raise TaskStateError("delegated check did not pass: " + summary(result) +
                                     "; review or fix the cause before retrying complete")
            return result
        remaining = deadline-time.monotonic()
        if remaining <= 0:
            raise TaskStateError("delegated check still running: " + watched +
                                 "; task remains open; retry complete later")
        time.sleep(min(delay, remaining))
        delay = min(delay*2, 1)

def summary(result, *, notification=False):
    fields = [result["status"].upper(), "check " + result["job"]]
    if "checks" in result:
        fields.append(f"{result['checks']} checks, {result['reused']} reused")
    if "heartbeatAgeSeconds" in result:
        age = result["heartbeatAgeSeconds"]
        fields.append(f"heartbeat {age}s" + (" (delayed)" if age >= 15 else ""))
    if result.get("timeouts"):
        attempts = max(result["timeouts"].values())
        fields.append(f"timeout ×{attempts}" + (" · stop retries" if attempts >= 2 else ""))
    if result.get("recovered") and result["status"] == "pass":
        fields.append(f"timeout recovered ×{len(result['recovered'])}")
    if result.get("failed"):
        failed = result["failed"]
        extra = f" (+{len(failed)-3})" if len(failed) > 3 else ""
        fields.append("failed " + ", ".join(failed[:3])[:120] + extra)
    if result.get("test"):
        fields.append(result["test"])
    if result.get("failureExcerpt"):
        fields.append(result["failureExcerpt"]["text"])
    elif result.get("diagnosticUnavailable"):
        fields.append("no safe diagnostic excerpt; inspect evidence")
    if result.get("advice"):
        fields.append("advisory " + result["advice"])
    if result.get("reason"):
        fields.append(result["reason"])
    if result.get("report") and result["status"] != "pass":
        fields.append("delegate status " + result["job"] if notification else result["report"])
    return " · ".join(fields)


def notify(root, *, completed=False):
    if (_directory(root) / "jobs.sqlite").is_file():
        result = _result(root, consume=True, pending_only=True)
        if result and not (completed and result["status"] == "pass"):
            print("Background:", summary(result, notification=True), file=sys.stderr)


def main(root, args):
    try:
        if args.action == "review":
            from .core.delegate_review import preview, display
            result = preview(root)
            if args.json_output:
                print(json.dumps(result, ensure_ascii=False))
            else:
                display(result)
            return 0 if result["delegateReview"]["status"] == "observed" else 1
        if args.action == "stats":
            path = _directory(root) / "jobs.sqlite"
            if path.resolve() != path:
                raise ValueError("linked job store")
            counts = stats(None)
            if path.is_file():
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
                    counts = stats(db)
            print(json.dumps(counts) if args.json_output else " · ".join(f"{k} {v}" for k, v in counts.items()))
            return 0
        if args.action == "benchmark":
            from .core.delegate_benchmark import benchmark
            result = benchmark(root, args.provider, schema=not args.native)
            print(json.dumps(result) if args.json_output else
                  "{model} · {mode} · valid {valid}/{total} · category {category}/{total} · "
                  "exact {exact}/{total} · median {medianMs} ms".format(**result))
            return 0
        if args.action == "release":
            from .core.delegate_release import release
            result = release(root, args)
        elif args.action in ("check", "run"):
            result = _start(root, args)
        else:
            result = _result(root, args.job, consume=True)
            if not result:
                raise ValueError("no matching job in this task")
        if not result:
            raise TaskStateError("task changed during delegated check")
        print(json.dumps(result) if args.json_output or args.action == "release" else summary(result))
        return 0 if result["status"] in ("pass", "queued", "running", "plan") else 1
    except (ValueError, RuntimeError, OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print("agent delegate:", exc, file=sys.stderr)
        return 2
