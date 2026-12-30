"""User-local advisory memory. Never part of project knowledge or embedding inputs."""
from __future__ import annotations

import json
import re
import secrets
import sys
from datetime import datetime, timezone

from . import projects
from .core.configuration import read_config
from .core import shared_settings
from .core.io import atomic_json_write

KINDS = ("preference", "practice", "configuration")
STATES = ("pending", "confirmed", "superseded", "deprecated")
RESULTS = ("useful", "limited", "unsuitable")
LIMIT = 2 * 1024 * 1024


def _check(condition, reason):
    if not condition:
        raise ValueError(reason)


def _line(value, limit):
    _check(isinstance(value, str) and value.strip() and len(value) <= limit and value.isprintable(),
           f"expected printable text on one line (max {limit})")
    return value.strip()


def _names(values):
    _check(isinstance(values, list) and len(values) <= 32 and
           all(isinstance(s, str) and projects.ID.fullmatch(s) for s in values),
           "use up to 32 lowercase IDs")
    return sorted(set(values))


def _path(root):
    directory = projects.home() / "knowledge"
    path = directory / "shared.json"
    _check(root.resolve() not in path.parents and not directory.is_symlink() and not path.is_symlink(),
           "shared memory must be a regular user file outside this checkout")
    return path


def _draft(kind, subject, statement, evidence, project, *, tags=(), targets=(), observed=False):
    _check(kind in KINDS, "unknown kind")
    _check(project or kind == "preference", "configure projectId for experience and configuration")
    return dict(kind=kind, subject=_names([subject])[0], statement=_line(statement, 240),
                evidence=_line(evidence, 600), origin=project, source="observed" if observed else "suggested",
                tags=_names(list(tags)), targets=_names(list(targets)))


def _load(path):
    if not path.exists():
        return []
    _check(path.is_file(), "not a regular file")
    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    _check(len(raw) <= LIMIT, "shared memory exceeds 2 MiB")
    data = json.loads(raw)
    _check(isinstance(data, dict) and set(data) == {"version", "records"} and type(data["version"]) is int
           and data["version"] == 1 and isinstance(data["records"], list),
           "invalid shared memory format")
    seen = set()
    for r in data["records"]:
        key = (r["id"], r["revision"])
        _check(re.fullmatch(r"S-[0-9a-f]{16}", r["id"]) and type(r["revision"]) is int
               and r["revision"] > 0 and key not in seen and r["status"] in STATES
               and r["source"] in ("observed", "suggested"), "invalid shared revision")
        seen.add(key)
        if r["status"] in ("confirmed", "superseded"):
            _line(r["confirmedAt"], 64)
        _check(isinstance(r["tags"], list) and isinstance(r["targets"], list), "invalid applicability")
        if r["origin"] is not None:
            _names([r["origin"]])
        _draft(r["kind"], r["subject"], r["statement"], r["evidence"], r["origin"],
               tags=r["tags"], targets=r["targets"])
        if "trial" in r:
            _check(r["kind"] == "configuration", "expected configuration trial")
            shared_settings.validate(r["trial"])
        for name, note in r["feedback"].items():
            _names([name])
            _check(note["result"] in RESULTS, "invalid feedback")
            _line(note["evidence"], 600)
    return data["records"]


def _save(path, records):
    payload = {"version": 1, "records": records}
    _check(len((json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode()) <= LIMIT,
           "shared memory exceeds 2 MiB")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check(not path.with_suffix(".json.tmp").is_symlink(), "invalid temporary path")
    atomic_json_write(path, payload)


def _summary(r):
    return {k: r[k] for k in ("id", "revision", "status", "kind", "subject", "statement",
                              "origin", "tags", "targets", "source")}


def _match(r, project, tags):
    return (not r["targets"] or project in r["targets"]) and set(r["tags"]).issubset(tags)


def _current(records, ident, revision):
    for r in reversed(records):
        if r["id"] == ident and (revision is None or r["revision"] == revision):
            return r
    raise ValueError("unknown shared ID or revision")


def _new(records, draft, previous=None):
    for r in records:
        if r["status"] not in ("pending", "confirmed"):
            continue
        if "trial" in draft or "trial" in r:
            if all(r.get(k) == draft.get(k) for k in ("trial", "origin", "targets", "tags")):
                return dict(_summary(r), duplicate=True)
            continue
        if all(r[k] == draft[k] for k in ("kind", "tags", "targets")):
            if r["statement"].casefold() == draft["statement"].casefold() and not previous:
                return dict(_summary(r), duplicate=True)
            if r["subject"] == draft["subject"] and (not previous or r["status"] == "pending"):
                raise ValueError(f"review existing {r['id']} r{r['revision']} before proposing another version")
    ident = previous["id"] if previous else "S-" + secrets.token_hex(8)
    rev = 1 if not previous else _current(records, ident, None)["revision"] + 1
    row = dict(draft, id=ident, revision=rev, status="pending", feedback={},
               created=datetime.now(timezone.utc).isoformat())
    records.append(row)
    return _summary(row)


def _transition(records, project, args):
    op = args.action
    if op == "propose":
        return _new(records, _draft(args.kind, args.subject, args.statement, args.evidence, project,
                                    tags=args.tag, targets=args.target, observed=args.observed))
    row = _current(records, args.id, args.revision)
    if op == "revise":
        _check("trial" not in row, "rerun shared benchmark to propose new measurements")
        _check(row["status"] == "confirmed", "revise a confirmed record")
        draft = _draft(row["kind"], row["subject"], args.statement, args.evidence, project,
                       tags=row["tags"], targets=row["targets"])
        return _new(records, draft, row)
    if op == "feedback":
        _check(project and row["status"] == "confirmed", "feedback requires projectId and confirmed revision")
        row["feedback"][project] = dict(result=args.result, evidence=_line(args.evidence, 600))
    elif op == "confirm":
        _check(args.user_approved and row["status"] == "pending", "explicit approval of a pending revision required")
        for r in records:
            if r["id"] == row["id"] and r["status"] == "confirmed":
                r["status"] = "superseded"
        row["status"] = "confirmed"
        row["confirmedAt"] = datetime.now(timezone.utc).isoformat()
    elif op == "deprecate":
        _check(args.user_approved and row["status"] in ("confirmed", "pending"), "approval and live revision required")
        row["status"] = "deprecated"
    else:
        raise ValueError("unsupported operation")
    return _summary(row)


def _settings(root):
    config = read_config(root)
    policy = config.get("sharedKnowledge", {})
    _check(isinstance(policy, dict) and set(policy) <= {"enabled", "tags"}
           and type(policy.get("enabled", True)) is bool, "invalid sharedKnowledge policy")
    return policy.get("enabled", True), set(_names(policy.get("tags", [])))


def _applicable(root, r):
    if "trial" not in r:
        return True
    try:
        result = shared_settings.compare(root, r["trial"])
        return result["compatible"] and not result["alreadySet"]
    except _ERRORS:
        return False


def _rank(root, records, project, tags, goal):
    terms = set(re.findall(r"\w+", goal.casefold()))
    ranked = []
    for r in records:
        if r["status"] != "confirmed" or not _match(r, project, tags):
            continue
        feedback = r["feedback"].get(project, {}).get("result")
        if feedback == "unsuitable":
            continue
        text = r["subject"] + " " + r["statement"]
        if "trial" in r:
            text = r["trial"]["setting"] + " " + str(r["trial"]["value"])
        words = re.findall(r"\w+", text.casefold())
        overlap = len({w for w in words if len(w) >= 3} & terms)
        if "trial" in r and not _applicable(root, r):
            continue
        if r["kind"] != "preference" and not (overlap or r["tags"] or r["targets"]):
            continue
        rank = (r["kind"] != "preference", not r["targets"], -overlap, -len(r["tags"]),
                feedback != "useful", r["id"])
        ranked.append((rank, r))
    return [r for _, r in sorted(ranked, key=lambda pair: pair[0])]


_ERRORS = (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError, RuntimeError)


def entry(root, project, goal):
    try:
        path = _path(root)
        if not path.exists():
            return {}
        enabled, tags = _settings(root)
        if not enabled:
            return {}
        ranked = _rank(root, _load(path), project, tags, goal)
        if not ranked:
            return {}
        items = [{k: r[k] for k in ("id", "revision", "kind", "statement", "origin", "subject")}
                 for r in ranked[:3]]
        return {"advisory": True, "items": items, "omitted": max(0, len(ranked)-3)}
    except _ERRORS:
        return {"warning": "Shared memory unavailable. Check shared list."}


def display(result):
    if "warning" in result:
        print("  " + result["warning"])
    if result.get("items"):
        print("  Shared advice · current request and project rules take priority · shared read ID --revision N")
        for row in result["items"]:
            origin = f" from {row['origin']}" if row["origin"] else ""
            print(f"    {row['id']} r{row['revision']} · {row['kind']}{origin} · {row['statement']}")
        if result["omitted"]:
            print(f"    {result['omitted']} more · shared list --applicable")


def completion_draft(root, values):
    return _draft("practice", *values, projects.config(root)[0])


def capture(root, draft):
    try:
        with projects.locked():
            path = _path(root)
            records = _load(path)
            result = _new(records, draft)
            if not result.get("duplicate"):
                _save(path, records)
            return result
    except _ERRORS:
        return {"warning": "Practice not saved. Review shared search and retry with shared propose."}


def configure(parser):
    commands = parser.add_subparsers(dest="action", required=True)
    shared_settings.configure(commands)
    for name, description in {
        "list": "list confirmed records or filter by status",
        "search": "search statements, subjects and evidence, including pending records",
        "read": "inspect a revision, evidence, applicability and project feedback",
        "propose": "record an observation or suggestion for user review",
        "revise": "draft a replacement while the approved revision stays active",
        "confirm": "activate an explicitly user-approved revision",
        "deprecate": "retire a revision with user approval",
        "feedback": "record a local project's experience with this revision",
    }.items():
        cmd = commands.add_parser(name, help=description)
        cmd.add_argument("--json", action="store_true", dest="json_output")
        if name in ("list", "search"):
            if name == "search":
                cmd.add_argument("query")
            cmd.add_argument("--status", choices=(*STATES, "all"), default="all" if name == "search" else "confirmed")
            cmd.add_argument("--applicable", action="store_true", help="filter by project ID and configured tags")
            cmd.add_argument("--offset", type=int, default=0)
        elif name == "propose":
            cmd.add_argument("kind", choices=KINDS)
            cmd.add_argument("subject", help="stable lowercase topic ID")
            cmd.add_argument("--observed", action="store_true")
            cmd.add_argument("--tag", action="append", default=[], help="required project tag, repeatable")
            cmd.add_argument("--target", action="append", default=[], help="recipient project ID, repeatable")
        else:
            cmd.add_argument("id")
            cmd.add_argument("--revision", type=int, required=name != "read")
        if name in ("propose", "revise"):
            cmd.add_argument("statement")
        if name in ("propose", "revise", "feedback"):
            cmd.add_argument("--evidence", required=True)
        if name in ("confirm", "deprecate"):
            cmd.add_argument("--user-approved", action="store_true", required=True)
        if name == "feedback":
            cmd.add_argument("--result", choices=RESULTS, required=True)


def execute(root, args):
    project, _ = projects.config(root)
    path = _path(root)
    if args.action == "benchmark":
        if args.save:
            _check(project, "configure projectId to save measured settings")
            _names(args.tag)
            _names(args.target)
        value = args.value if args.setting in (shared_settings.RANKING, shared_settings.VERBOSITY) else json.loads(args.value)
        report = shared_settings.benchmark(root, args.setting, value, args.cases, args.send_queries,
                                           [json.loads(v) for v in args.also])
        if args.save:
            if not report["eligible"]:
                return dict(report, skipped="no measured improvement without regressions")
            statement, evidence = shared_settings.proposal(report["trial"])
            draft = _draft("configuration", args.setting.lower(), statement, evidence, project,
                           tags=args.tag, targets=args.target)
            draft["trial"] = report["trial"]
            draft["source"] = "observed"
            with projects.locked():
                records = _load(path)
                report["proposal"] = _new(records, draft)
                if not report["proposal"].get("duplicate"):
                    _save(path, records)
        return report
    if args.action == "compare":
        row = _current(_load(path), args.id, args.revision)
        _check("trial" in row, "expected a measured configuration")
        trial = row["trial"]
        result = shared_settings.compare(root, trial)
        enabled, tags = _settings(root)
        result["inScope"] = enabled and _match(row, project, tags)
        result["origin"] = row["origin"]
        result["status"] = row["status"]
        result["sourceEvaluation"] = trial["evaluation"]
        if args.cases:
            _check(result["compatible"] and result["inScope"], "incompatible settings or outside scope")
            result["local"] = shared_settings.benchmark(root, trial["setting"], trial["value"],
                                                       args.cases, args.send_queries)
        return result
    if args.action == "read":
        return _current(_load(path), args.id, args.revision)
    if args.action in ("list", "search"):
        _check(args.offset >= 0, "negative offset")
        query = _line(args.query, 200).casefold() if args.action == "search" else ""
        enabled, tags = _settings(root) if args.applicable else (True, set())
        items = []
        for r in reversed(_load(path)):
            if args.status not in ("all", r["status"]):
                continue
            if args.applicable and not (enabled and _match(r, project, tags) and _applicable(root, r)):
                continue
            if query in " ".join((r["subject"], r["statement"], r["evidence"], *r["tags"])).casefold():
                items.append(_summary(r))
        return {"total": len(items), "items": items[args.offset:args.offset+30]}
    with projects.locked():
        records = _load(path)
        result = _transition(records, project, args)
        if not result.get("duplicate"):
            _save(path, records)
        return result


def main(root, args):
    try:
        result = execute(root, args)
    except _ERRORS as exc:
        print("agent shared:", exc, file=sys.stderr)
        return 2
    if args.json_output:
        print(json.dumps(result, ensure_ascii=False))
    elif args.action in ("benchmark", "compare"):
        shared_settings.display(result)
    elif "items" in result:
        print(f"Shared · {result['total']} records")
        for r in result["items"]:
            print(f"{r['id']} r{r['revision']} · {r['status']} · {r['kind']} · {r['subject']} · {r['statement']}")
    else:
        for name, value in result.items():
            print(f"{name}: {value}")
    return 0
