"""Non-blocking workflow observations. Decisions are private history, never grants."""
from __future__ import annotations

from agent_devtools.operations import configure_output, emit

import json
import re
from datetime import datetime, timezone, date
from pathlib import Path

from . import projects, __version__
from .core.io import atomic_json_write
from .core.lexical import load_profile
from .core.workspace import default_work_root
from .instructions import AGENT_JUDGMENT, entry_cues, intents, render
from .work.projection_delta import fingerprint
from .work.task_history import valid_id

INIT = "project.devtools.initialize"
ACTIONS = {
    INIT: ("confirm", "Ask: install and configure, install only, defer, decline or suppress?"),
    "project.update": ("confirm", "Ask before updating the observed older runtime."),
    "knowledge.register": ("suggest", "Review marked Markdown outside the registered knowledge sources."),
    "verification.coverage": ("suggest", "Review unclassified paths against the native checks."),
    "failure.review": ("suggest", "Review repeated unresolved failures and capture a verified recovery rule."),
    "instructions.shorten": ("suggest", "Review lengthy project instructions for conditional disclosure."),
    "project.link": ("confirm", "Ask before adding a stable project link."),
    "database.rule": ("suggest", "Consider documenting the existing schema migration contract."),
    "knowledge.review": ("suggest", "Review affected knowledge before changing its status."),
    "config.review": ("suggest", "Review observed configuration improvements."),
    "project.checkout": ("manual", "Choose a checkout explicitly before inspecting this project."),
    "project.inspect": ("automatic", "Read project context before edits. Check its local verification policy."),
}
DECISIONS = ("accepted", "applied", "deferred", "declined", "suppressed", "obsolete")
EVENTS = ("offered", "expanded", "used", "irrelevant", "late")


def _memory():
    path = projects.home() / "opportunities-v1.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
        raise ValueError("invalid opportunity memory")
    return path, data


def decide(target, action, decision, *, choice=None, reconsider=None, confirmed=False):
    if not projects.ID.fullmatch(target) or action not in ACTIONS or decision not in DECISIONS:
        raise ValueError("unknown target, opportunity or decision")
    if decision in ("accepted", "declined", "suppressed") and not confirmed:
        raise ValueError("record the actual user response with --user-confirmed")
    if choice is not None and (action != INIT or decision != "accepted"):
        raise ValueError("--choice only applies to agreed initialization")
    if reconsider and (decision != "deferred" or date.fromisoformat(reconsider) <= datetime.now(timezone.utc).date()):
        raise ValueError("--reconsider requires a future UTC date and deferred")
    if decision == "accepted" and action == INIT and choice not in ("install", "configure"):
        raise ValueError("specify --choice install or configure")
    key = target + "/" + action
    with projects.locked():
        path, data = _memory()
        previous = data.get(key, {})
        if decision == "applied" and previous.get("decision") != "accepted":
            raise ValueError("record acceptance before reporting application")
        row = dict(target=target, opportunity=action, decision=decision,
                   choice=previous.get("choice") if decision == "applied" else choice,
                   reconsider=reconsider, recordedAt=datetime.now(timezone.utc).isoformat())
        data[key] = row
        atomic_json_write(path, data)
    return row


def _older(path):
    version_file = path / "devtools/agent/agent_devtools/__init__.py"
    if not version_file.is_file() or version_file.is_symlink() or version_file.stat().st_size > 8192:
        return None
    match = re.search(r'^__version__ = "(\d+\.\d+\.\d+)"$', version_file.read_text(encoding="utf-8"), re.M)
    if match and tuple(map(int, match[1].split("."))) < tuple(map(int, __version__.split("."))):
        return match[1]
    return None


def _inspect(path, target):
    if not path.is_dir() or not projects.ID.fullmatch(target):
        raise ValueError("expected an existing checkout and stable project id")
    identity, _ = projects.config(path)
    if identity and identity != target:
        raise ValueError("checkout projectId mismatch")
    runtime = (path / "devtools/agent/agent.py").is_file() or (
        (path / "agent.py").is_file() and (path / "agent_devtools/cli.py").is_file())
    markers = [name for name in (".git", "agent-tools.json", "AGENTS.md", "composer.json",
                                  "backend/composer.json", "package.json", "frontend/package.json",
                                  "pyproject.toml", "backend/database/migrations", "docs", "tests")
               if (path / name).exists()]
    if not markers and not runtime:
        raise ValueError("no project markers at checkout")
    return {"target": target, "runtime": runtime, "observed": markers, "olderVersion": _older(path)}


def opportunities(root, signals, guidance, linked=(), explicit=None, local_only=False, *, task=None, repeat=False):
    project, relations = projects.config(root)
    candidates, observations = [], []
    if explicit:
        target, path = explicit
        observations.append(_inspect(path, target))
    elif relations and not local_only:
        registry = projects.registry()
        for target in sorted(relations):
            info = projects.describe(target, registry.get(target, {}))
            if info["status"] == "available":
                observations.append(_inspect(Path(info["checkouts"][0]["path"]), target))
            elif info["status"] in ("ambiguous", "explicit-only"):
                candidates.append((target, "project.checkout", info["status"]))
    for obs in observations:
        target = obs["target"]
        if not obs["runtime"]:
            candidates.append((target, INIT, "runtime missing"))
        elif obs["olderVersion"]:
            candidates.append((target, "project.update", obs["olderVersion"]+" -> "+__version__))
        elif explicit:
            candidates.append((target, "project.inspect", "runtime present"))
        if obs["runtime"] and target != project and target not in relations:
            candidates.append((target, "project.link", "undeclared checkout"))
    for target in sorted(set(linked) - set(relations)):
        if projects.ID.fullmatch(target) and target != project:
            candidates.append((target, "project.link", "undeclared knowledge reference"))
    if project:
        if "docs" in signals:
            from .work.knowledge_inventory import project_inventory
            inv = project_inventory(root, audit_registration=True)
            if inv and any(d["code"] == "unregistered-markdown" for d in inv.diagnostics):
                candidates.append((project, "knowledge.register", "unregistered marker"))
            guide = root / "AGENTS.md"
            if guide.is_file() and guide.stat().st_size > 12000:
                candidates.append((project, "instructions.shorten", "AGENTS.md over 12 KB"))
        if "failure.repeated" in signals:
            candidates.append((project, "failure.review", "retry limit reached"))
        if any(h["id"] == "configuration.unknown-paths" for h in guidance.get("hints", [])):
            candidates.append((project, "verification.coverage", "unknown paths"))
        if (guidance.get("knowledgeMaintenance") or {}).get("candidateCount"):
            candidates.append((project, "knowledge.review", "affected records"))
        if any(h["id"].startswith("configuration.") for h in guidance.get("hints", [])):
            candidates.append((project, "config.review", "configuration guidance"))
    result = []
    memory = _memory()[1] if candidates else {}
    for target, action, reason in candidates:
        prior = memory.get(target + "/" + action, {})
        if prior.get("decision") == "deferred" and prior.get("reconsider"):
            if date.fromisoformat(prior["reconsider"]) <= datetime.now(timezone.utc).date():
                prior = {}
        if prior and action != "project.checkout":
            continue
        level, message = ACTIONS[action]
        result.append(dict(target=target, opportunity=action, level=level, reason=reason,
                           summary=message, **({"expandRef": "instruction:project-initialize"} if action == INIT else {})))
    if result and task and task.get("taskId"):
        result = _task_offers(root, task, result, repeat)
    return {"opportunities": result[:4], "projectsObserved": observations, "omittedOpportunities": max(0, len(result)-4)}


def _task_offers(root, task, offers, repeat):
    """Filter before pagination. Delivery never changes a user's decision."""
    try:
        path, history = _history(root, task)
        if not path:
            return offers
        seen = history.setdefault("offeredOpportunities", [])
        if not isinstance(seen, list) or not all(isinstance(key, str) for key in seen):
            return offers
        known = set(seen)
        initial_count = len(known)
        visible = []
        for offer in offers:
            if offer["level"] in ("suggest", "confirm"):
                key = fingerprint([offer["target"], offer["opportunity"], offer["reason"]])
                if not repeat and key in known:
                    continue
                if len(visible) < 4 and key not in known and len(seen) < 256:
                    seen.append(key)
                    known.add(key)
            visible.append(offer)
        if len(known) > initial_count:
            atomic_json_write(path, history)
        return visible
    except (OSError, ValueError, RuntimeError, TypeError, KeyError):
        return offers  # Missing history must never hide an actionable prompt.


def _history(root, task):
    key = (task or {}).get("taskId")
    if not valid_id(key):
        return None, {}
    path = default_work_root(root) / "cue-history-v1.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if not isinstance(data, dict):
        raise ValueError("invalid cue history")
    if data.get("taskId") != key:
        data = {"taskId": key, "events": {}}
    if not isinstance(data.get("events"), dict) or not all(isinstance(row, dict) for row in data["events"].values()):
        raise ValueError("invalid cue event history")
    return path, data


def event(root, reference, kind, task=None):
    from .work.state import load_task_state
    path, data = _history(root, task or load_task_state(root))
    if (not path or kind not in EVENTS or
            not re.fullmatch(r"(?:instruction|knowledge):[A-Za-z0-9._-]{1,128}(?:@[a-f0-9]{64})?", reference)):
        raise ValueError("expected active task and cue reference")
    rows = data["events"]
    if reference not in rows and len(rows) >= 256:
        return
    row = rows.setdefault(reference, {})
    row[kind] = row.get(kind, 0) + 1
    atomic_json_write(path, data)


def expanded(root, payload):
    try:
        record = payload["record"]
        if payload.get("format") == "agent-devtools-instruction":
            event(root, payload["reference"], "expanded")
        elif record.get("cue") and "origin" not in payload:
            event(root, "knowledge:" + record["id"] + "@" + fingerprint(record), "expanded")
    except (OSError, ValueError, RuntimeError, TypeError, KeyError):
        pass  # Telemetry cannot prevent reading a rule.


def _rules(root, signals):
    from .work.knowledge_inventory import require_project_inventory, read_inventory
    from .work.knowledge import effective_lifecycle_statuses, effective_statuses
    inv = require_project_inventory(root) or read_inventory(root)
    if not inv.validation["ok"]:
        raise ValueError("invalid knowledge inventory")
    records = list(inv.records)
    lifecycle, status = effective_lifecycle_statuses(records), effective_statuses(records)
    for record in records:
        meta, key = record.get("cue"), record["id"]
        if lifecycle[key] != "active" or status[key] != "active" or not valid_id(key):
            continue
        if not meta:
            subject = str(record.get("subject", "")).lower().split(".")
            domains = {"storage": {"storage", "database", "migration"},
                       "database.schema.change": {"migration", "schema"},
                       "config": {"configuration", "settings"}, "release": {"release"}}
            if not any(domains.get(signal, set()).intersection(subject) for signal in signals):
                continue
            meta = {"level": "advisory", "when": signals}
        if signals.intersection(meta["when"]) or ("storage" in signals and "database.schema.change" in meta["when"]):
            ref = "knowledge:" + key
            yield dict(level=meta["level"], expandRef=ref, revisionRef=ref+"@"+fingerprint(record),
                       summary="Review the project rule before this action.", source="project")


def scan(root, entry, profile, guidance, *, extra=(), linked=(), explicit=None, include_rules=True, repeat=False, domains=()):
    task = entry.get("task") or {}
    brief = entry.get("brief") or {}
    paths = brief.get("changedFiles") or (brief.get("git") or {}).get("changedFiles", [])
    language, diagnostic = load_profile(root)
    signals = intents(" ".join([task.get("goal") or "", *(task.get("scope") or [])]), paths, language)
    signals.update(extra)
    signals.update("domain." + item["domain"] for item in domains)
    rows = entry_cues(entry, profile, guidance, signals=signals)
    data = {"signals": sorted(signals), "instructionCues": rows, "diagnostics": []}
    if domains:
        data["domains"] = list(domains)
    if diagnostic:
        data["diagnostics"].append("Language profile unavailable. Using built-in terms.")
    try:
        if include_rules and signals:
            rules = sorted(_rules(root, signals), key=lambda r: (r["level"] != "conditional", r["expandRef"]))
            rows.extend(rules)
            from .discovery import discover, REVIEW
            data["architecture"] = discover(root, signals, data["diagnostics"])
            if data["architecture"]:
                data["architectureReview"] = REVIEW
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
        data["diagnostics"].append(str(exc))
    try:
        data.update(opportunities(root, signals, guidance, linked, explicit, task=task, repeat=repeat))
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
        if explicit:
            raise
        data["diagnostics"].append(str(exc))
    try:
        path, history = _history(root, task)
        if not repeat:
            rows[:] = [r for r in rows if not history.get("events", {}).get(r["revisionRef"], {}).get("expanded")]
        count = sum(r.get("source") == "project" for r in rows)
        if count > 5:
            data["omittedRules"] = count-5
            del rows[-(count-5):]
        if path and rows:
            for row in rows:
                events = history["events"]
                ref = row["revisionRef"]
                if ref in events or len(events) < 256:
                    counts = events.setdefault(ref, {})
                    if counts.get("offered") and not repeat and row.get("level") == "conditional" and ref.startswith("instruction:"):
                        row["repeatOffer"] = True
                    counts["offered"] = counts.get("offered", 0) + 1
            atomic_json_write(path, history)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
        data["diagnostics"].append(str(exc))
    return data


def display(data, *, rules=True):
    if data.get("agentJudgment"):
        print("  " + data["agentJudgment"])
    if rules:
        for row in data.get("instructionCues", []):
            print(render(row))
    if data.get("domains"):
        print("  Domain leads · " + ", ".join(f"{r['domain']} ({r['matches']})" for r in data["domains"]))
        for row in data["domains"]:
            if feedback := row.get("feedback"):
                print(f"  {row['domain']} · {feedback['term']} · {feedback['knowledge']} used in "
                      f"{feedback['tasks']} tasks · review alias relevance before tuning")
            suites = ", ".join(f"{link['suite']} ({link['basis']})" for link in row["checks"])
            print("  context expand", row["references"][0], "· candidates " + suites if suites else "")
        if any(row.get("scenarioPaths") for row in data["domains"]) and "scenarioReview" not in data:
            print("  Static test leads · cue scan --scenarios (reuse the same goal and paths)")
    if "scenarioReview" in data:
        print("  Static references only · verify execution and coverage separately")
        for file in data["scenarioReview"]["files"]:
            print("  ", file["path"], "· input of", ", ".join(file["inputOf"]) or "none")
            limit = 160 if len(data["scenarioReview"]["files"]) == 1 else 8
            for key in ("calls", "assertions"):
                print("    ", key, ", ".join(f"{r['name']}:{r['line']}" for r in file[key][:limit]) or "none")
            if file["truncated"] or len(file["calls"]) > limit:
                print("    Partial source summary")
    if data.get("architectureReview"):
        print("  " + data["architectureReview"])
    for hint in data.get("architecture", []):
        print("  " + hint["instruction"], *hint["references"])
    for row in data.get("opportunities", []):
        print(f"  {row['level']} · {row['target']} · {row['opportunity']} · {row['reason']} · {row['summary']}")
        if row.get("expandRef"):
            print("  context expand", row["expandRef"])
    for key in ("omittedRules", "omittedOpportunities"):
        if data.get(key):
            print(f"  {key}: {data[key]}")
    for msg in data.get("diagnostics", []):
        print("  cue diagnostic:", msg)


def current(root, **kwargs):
    from .work.state import load_task_state
    from .work.brief import git_state
    from .profiles import load_profile
    task = dict(load_task_state(root) or {})
    if kwargs.get("goal"):
        task["goal"] = kwargs["goal"]
    entry = {"task": task, "alignmentReady": True, "brief": git_state(root)}
    entry["brief"]["changedFiles"].extend(kwargs.get("paths") or [])
    domains = []
    warning = None
    if kwargs.get("review_domains") and (task.get("goal") or kwargs.get("paths") or task.get("scope")):
        from .work.context_projection import prepare_context
        try:
            preview = prepare_context(root, task=task.get("goal"), stage="orient", preview=True,
                                      paths=kwargs.get("paths", ()), include_domains=True,
                                      adapt_domains=not kwargs.get("no_adaptation"))
            domains = preview.get("domainCues", [])
        except (OSError, RuntimeError, ValueError) as exc:
            warning = f"Domain preview unavailable: {exc}"
    result = scan(root, entry, load_profile(root).profile_id, {}, extra=kwargs.get("extra", ()),
                  explicit=kwargs.get("explicit"), repeat=kwargs.get("repeat", False), domains=domains)
    if warning:
        result["diagnostics"].append(warning)
    return result


def configure(parser):
    commands = parser.add_subparsers(dest="cue_command", required=True)
    view = commands.add_parser("scan", help="reassess goal, files and project opportunities")
    view.add_argument("--goal")
    view.add_argument("--no-adaptation", action="store_true", help="compare domain order without local feedback")
    view.add_argument("--scenarios", action="store_true", help="inspect static test references in linked inputs or --path")
    view.add_argument("--path", action="append", default=[])
    view.add_argument("--trigger", action="append", default=[])
    view.add_argument("--project", nargs=2, metavar=("ID", "PATH"))
    view.add_argument("--repeat", action="store_true")
    pick = commands.add_parser("decide", help="record a response, never execute a change")
    pick.add_argument("target")
    pick.add_argument("opportunity", choices=ACTIONS)
    pick.add_argument("decision", choices=DECISIONS)
    pick.add_argument("--choice", choices=("install", "configure"))
    pick.add_argument("--user-confirmed", action="store_true")
    pick.add_argument("--reconsider")
    feedback = commands.add_parser("feedback")
    feedback.add_argument("reference")
    feedback.add_argument("outcome", choices=("used", "irrelevant", "late"))
    configure_output(view, "cue_scan")
    for p in (pick, feedback, commands.add_parser("report")):
        p.add_argument("--json", action="store_true", dest="json_output")


def main(root, args):
    from .work.state import load_task_state
    try:
        if args.cue_command == "scan":
            target = (args.project[0], Path(args.project[1]).resolve()) if args.project else None
            result = current(root, explicit=target, review_domains=True, no_adaptation=args.no_adaptation, paths=args.path, goal=args.goal, extra=args.trigger, repeat=args.repeat)
            if args.scenarios:
                from .work.scenario_cues import review
                try:
                    result["scenarioReview"] = review(root, result.get("domains", []), args.path)
                except (RuntimeError, ValueError, OSError) as exc:
                    result["diagnostics"].append(f"Scenario review unavailable: {exc}")
            result["agentJudgment"] = AGENT_JUDGMENT
            if not args.json_output:
                print("signals:", ", ".join(result["signals"]) or "none")
                display(result)
                return 0
        elif args.cue_command == "decide":
            result = decide(args.target, args.opportunity, args.decision, choice=args.choice,
                            confirmed=args.user_confirmed, reconsider=args.reconsider)
        elif args.cue_command == "feedback":
            ref = args.reference
            if "@" not in ref:
                matches = [r for r in _history(root, load_task_state(root))[1].get("events", {})
                           if r.startswith(ref+"@")]
                if len(matches) > 1:
                    raise ValueError("specify the revision from cue report")
                if matches:
                    ref = matches[0]
            event(root, ref, args.outcome)
            result = {"recorded": args.outcome}
        else:
            result = {"history": _history(root, load_task_state(root))[1], "decisions": _memory()[1]}
        emit(args, result)
        return 0
    except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        print("agent cue:", exc)
        return 2


def guidance_opportunities(root, guidance, signals=()):
    try:
        # Only the current project's observed facts belong to this stage.
        project = projects.config(root)[0]
        if not project:
            return []
        from .work.state import load_task_state
        rows = opportunities(root, set(signals), guidance, local_only=True, task=load_task_state(root))
        return rows["opportunities"]
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        return []


def dynamic(root):
    try:
        from .work.state import load_task_state
        task = load_task_state(root)
        if not task or task.get("status") == "completed":
            return {}
        return current(root)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        return {"diagnostics": [str(exc)]}
