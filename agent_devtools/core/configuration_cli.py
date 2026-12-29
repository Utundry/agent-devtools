"""Optional configuration inspection/comparison; no new routine gate or editor."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys

from .configuration import CONFIG, ConfigurationError, lock_status, pin, read_config, require_locks
from .best_practices import review, remember_review
from .hashing import stable_fingerprint
from .lexical import parse_profile, LexicalProfileError


def configure(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="config_command", required=True)
    inspect = sub.add_parser("review", help="compare current settings with local versioned best practices")
    inspect.add_argument("--json", action="store_true", dest="json_output")
    compare = sub.add_parser("compare", help="preview retrieval with a candidate language profile; no changes to project settings or projections")
    mode = compare.add_mutually_exclusive_group(required=True)
    mode.add_argument("--language-profile", type=Path, help="JSON file containing the languageProfile object")
    mode.add_argument("--current", action="store_true", help="measure current retrieval without a candidate or projection writes")
    mode.add_argument("--legacy", action="store_true", help="compare with languageProfile absent")
    prompts = compare.add_mutually_exclusive_group()
    prompts.add_argument("--cases", type=Path, help="JSON array of {query, expect: [primary IDs]}; [] expects no primary or related results")
    prompts.add_argument("--query", action="append", help="repeat for a control set; defaults to current task goal")
    compare.add_argument("--watch", action="append", default=[], metavar="ID",
                         help="track an expected knowledge ID in a concise comparison; repeat as needed")
    compare.add_argument("--stage", default="planning")
    compare.add_argument("--scope", action="append", default=[])
    compare.add_argument("--path", action="append", default=[])
    compare.add_argument("--budget", type=int, default=1400)
    compare.add_argument("--json", action="store_true", dest="json_output")
    lock = sub.add_parser("lock", help="explicitly pin the current value at an object-key JSON pointer")
    lock.add_argument("pointer")
    lock.add_argument("--file", default=CONFIG)
    lock.add_argument("--authority", choices=["project", "user"], default="project")
    lock.add_argument("--user-approved", action="store_true", help="attest user approval for a user lock")
    lock.add_argument("--reason", required=True)
    lock.add_argument("--json", action="store_true", dest="json_output")
    decide = sub.add_parser("decide", help="retain a version-bound disposition of a reviewed practice (optional)")
    decide.add_argument("id")
    decide.add_argument("--revision", required=True, type=int)
    decide.add_argument("--observation", required=True, help="observationFingerprint from current guidance or config review")
    decide.add_argument("--disposition", required=True, choices=["adopted", "exception", "deferred"])
    decide.add_argument("--reason", required=True)
    decide.add_argument("--json", action="store_true", dest="json_output")


def _policy_identity(root: Path, config: dict) -> str | None:
    from .configuration import _policy_name, _document
    name = _policy_name(config)
    if name is None:
        return None
    try:
        return stable_fingerprint(_document(root, config, name))
    except ConfigurationError:
        return None


def compare_profiles(root: Path, candidate: dict | None, *, query: str | None = None,
                     stage: str = "planning", scope=(), paths=(), budget: int = 1400, current_only=False) -> dict:
    from agent_devtools.work.context_projection import prepare_context, ContextProjectionError
    from agent_devtools.work.state import load_task_state
    if candidate is not None:
        parse_profile(candidate)
    current = read_config(root)
    require_locks(root, current)
    state = load_task_state(root)
    query = query if query is not None else (state or {}).get("goal")
    if not isinstance(query, str) or not query.strip():
        raise ConfigurationError("compare requires --query or an active task goal")
    policy_identity = _policy_identity(root, current)
    scope, paths = tuple(scope), tuple(paths)
    kwargs = dict(task=query, stage=stage, scope=scope, paths=paths, budget=budget, preview=True)
    before = prepare_context(root, **kwargs)
    if current_only:
        return {"query": before["query"], "current": before,
                **{k: before[k] for k in ("comparisonCorpusFingerprint", "stage", "scope", "paths", "budget")},
                "writesProjectConfiguration": False, "publishesProjection": False,
                "limitation": "Current retrieval only. Verify relevance, coverage and noise against project sources."}
    proposed = deepcopy(current)
    if candidate is None:
        proposed.pop("languageProfile", None)
    else:
        proposed["languageProfile"] = candidate
    after = prepare_context(root, language_profile_override=candidate, **kwargs)
    after_config = read_config(root)
    if (before["comparisonCorpusFingerprint"] != after["comparisonCorpusFingerprint"] or
            current != after_config or policy_identity != _policy_identity(root, after_config) or
            state != load_task_state(root) or any(before[k] != after[k] for k in ("query", "scope", "paths", "stage", "budget"))):
        raise ConfigurationError("comparison inputs changed during evaluation; retry with a stable corpus/configuration/task")
    candidate_locks = lock_status(root, current, candidate=proposed)
    def ids(p):
        return {r["id"] for k in ("knowledge", "possiblyRelated") for r in p.get(k, [])}
    return {"format": "agent-devtools-configuration-comparison", "formatVersion": 1,
            "comparisonCorpusFingerprint": before["comparisonCorpusFingerprint"],
            "query": before["query"], "stage": before["stage"], "scope": before["scope"], "paths": before["paths"], "budget": budget,
            "before": before, "after": after,
            "added": sorted(ids(after) - ids(before)), "removed": sorted(ids(before) - ids(after)),
            "candidateLockConflicts": [r for r in candidate_locks if r["status"] == "conflict"],
            "adoption": "agent-review-required", "writesProjectConfiguration": False,
            "publishesProjection": False,
            "limitation": "Same observed corpus/settings; agent must assess actual requirements, constraints and noise. No semantic optimum inferred."}


def _summary(projection: dict, watch: list[str]) -> dict:
    facts = projection["retrievalDiagnostics"]
    outcomes = {r["id"]: r for r in facts["candidateOutcomes"]}
    return {"primary": [r["id"] for r in projection["knowledge"]],
            "related": [r["id"] for r in projection["possiblyRelated"]],
            "estimatedTokens": projection["estimatedTokens"],
            "relatedEstimatedTokens": projection["relatedEstimatedTokens"],
            "diagnostics": projection.get("knowledgeDiagnostics", []),
            "watched": {key: outcomes.get(key, {"outcome": "unobserved"}) for key in watch},
            "omittedRows": facts["candidateOutcomesOmitted"]}


def _read_cases(path: Path) -> list[dict]:
    from agent_devtools.work.task_history import valid_id
    with path.open("rb") as stream:
        raw = stream.read(131073)
    if len(raw) > 131072:
        raise ConfigurationError("cases file exceeds 128 KiB")
    cases = json.loads(raw.decode("utf-8"))
    if not isinstance(cases, list) or not 1 <= len(cases) <= 32:
        raise ConfigurationError("provide 1 to 32 cases")
    for n, case in enumerate(cases, 1):
        if (not isinstance(case, dict) or set(case) != {"query", "expect"}
                or not isinstance(case["query"], str) or not case["query"].strip()):
            raise ConfigurationError(f"case {n}: provide query text and expect array")
        ids = case["expect"]
        if (not isinstance(ids, list) or len(ids) > 64 or not all(map(valid_id, ids))
                or len(set(ids)) != len(ids)):
            raise ConfigurationError(f"case {n}: expect must be an array of up to 64 distinct knowledge IDs")
    return cases


def _evaluate_cases(report: dict, cases: list[dict], sides: tuple[str, ...]) -> None:
    """Score only delivered IDs after selection. Never inject expectations into scope."""
    report["caseTotals"] = {}
    for side in sides:
        totals = {"positive": 0, "matched": 0, "negative": 0, "empty": 0}
        for row, case in zip(report["queries"], cases, strict=True):
            ids = case["expect"]
            row["expect"] = ids
            summary = row[side]
            missing = [key for key in ids if key not in summary["primary"]]
            if ids:
                totals["positive"] += 1
                passed = not missing
                totals["matched"] += int(passed)
            else:
                totals["negative"] += 1
                passed = not (summary["primary"] or summary["related"])
                totals["empty"] += int(passed)
            summary["expectationMet"] = passed
            summary["missingPrimary"] = missing
        report["caseTotals"][side] = totals
    if "after" in sides:
        for row in report["queries"]:
            row["lostExpected"] = [key for key in row["after"]["missingPrimary"]
                                   if key in row["before"]["primary"]]


def compare_queries(root: Path, candidate: dict | None, *, queries, watch, current_only=False, **kwargs) -> dict:
    """Compare controlled prompts without persisting the prompts or inferring relevance."""
    from agent_devtools.work.state import load_task_state
    if len(queries) > 32 or len(watch) > 64:
        raise ConfigurationError("use at most 32 queries and 64 watched IDs")

    def inputs():
        config = read_config(root)
        return config, _policy_identity(root, config), load_task_state(root)

    initial = inputs()
    results = []
    common = None
    fields = ("comparisonCorpusFingerprint", "stage", "scope", "paths", "budget",
              "writesProjectConfiguration", "publishesProjection", "limitation")
    if not current_only:
        fields += ("candidateLockConflicts", "adoption")
    for query in queries or [None]:
        report = compare_profiles(root, candidate, query=query, current_only=current_only, **kwargs)
        metadata = {k: report[k] for k in fields}
        if (common is not None and common != metadata) or inputs() != initial:
            raise ConfigurationError("comparison inputs changed across queries; retry with stable inputs")
        common = metadata
        if current_only:
            results.append({"query": report["query"], "current": _summary(report["current"], watch)})
            continue
        results.append({"query": report["query"], "added": report["added"], "removed": report["removed"],
                        "before": _summary(report["before"], watch), "after": _summary(report["after"], watch)})
    if current_only:
        return {"format": "agent-devtools-query-baseline", "formatVersion": 1, **common, "queries": results}
    return {"format": "agent-devtools-query-comparison", "formatVersion": 1, **common, "queries": results}


def main(root: Path, args: argparse.Namespace) -> int:
    from agent_devtools.work.context_projection import ContextProjectionError
    try:
        if args.config_command == "review":
            payload = review(root)
        elif args.config_command == "compare":
            candidate = None if args.legacy or args.current else json.loads(args.language_profile.read_text(encoding="utf-8"))
            if args.language_profile and not isinstance(candidate, dict):
                raise ConfigurationError("candidate languageProfile must be an object; use --legacy to compare absence")
            options = dict(stage=args.stage, scope=args.scope, paths=args.path, budget=args.budget)
            cases = _read_cases(args.cases) if args.cases else None
            queries = [case["query"] for case in cases] if cases else args.query or []
            if cases or args.current or args.watch or len(queries) > 1:
                payload = compare_queries(root, candidate, queries=queries, watch=args.watch, current_only=args.current, **options)
                if cases:
                    _evaluate_cases(payload, cases, ("current",) if args.current else ("before", "after"))
            else:
                payload = compare_profiles(root, candidate, query=queries[0] if queries else None, **options)
        elif args.config_command == "lock":
            payload = pin(root, file=args.file, pointer=args.pointer, authority=args.authority,
                          reason=args.reason, user_approved=args.user_approved)
        else:
            payload = remember_review(root, args.id, revision=args.revision, observation_fingerprint=args.observation,
                                      disposition=args.disposition, reason=args.reason)
    except (ConfigurationError, LexicalProfileError, ContextProjectionError, OSError, UnicodeError, ValueError, TypeError) as exc:
        print(f"agent config: {exc}", file=sys.stderr)
        return 2
    if args.config_command in ("review", "compare"):
        from ..instructions import cue, render
        instruction = cue("config")
        if args.json_output:
            payload = {**payload, "instructionCues": [instruction]}
        else:
            print(render(instruction))
    if args.json_output:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif args.config_command == "review":
        print(f"Best Practices catalogue revision {payload['catalogRevision']} · semantic optimality not inferred")
        for row in payload["practices"]:
            print(f"  {row['id']} r{row['revision']} · {row['status']} · {row['title']}")
            if row.get("reviewed"):
                print(f"    reviewed: {row['reviewed']['disposition']} (project attestation)")
            elif row["status"] in {"not_configured", "opportunity", "invalid"}:
                if row.get("file"):
                    print(f"    {row['file']}#{row['pointer']}")
                print(f"    {row['action']}")
                print(f"    verify: {row['verify']}")
                print(f"    observation: {row['observationFingerprint']}")
        for row in payload["locks"]:
            print(f"  {row['status']}: {row['file']}#{row['pointer']} ({row['authority']}) · {row['reason']}")
    elif payload.get("format") in ("agent-devtools-query-comparison", "agent-devtools-query-baseline"):
        for side, totals in payload.get("caseTotals", {}).items():
            print(f"{side}: expected primary {totals['matched']}/{totals['positive']} · "
                  f"empty controls {totals['empty']}/{totals['negative']}")
        for row in payload["queries"]:
            print(row["query"])
            for side in (("current",) if args.current else ("before", "after")):
                summary = row[side]
                if "expect" in row:
                    verdict = "OK" if summary["expectationMet"] else "MISS"
                    missing = ", ".join(summary["missingPrimary"])
                    print(f"  {side} {verdict} · primary: {', '.join(summary['primary']) or '-'}"
                          f" · related: {', '.join(summary['related']) or '-'}"
                          + (f" · missing: {missing}" if missing else ""))
                else:
                    print(f"  {side}: primary={len(summary['primary'])} related={len(summary['related'])} "
                          f"tokens={summary['estimatedTokens']}+{summary['relatedEstimatedTokens']}")
                    if args.current:
                        for group in ("primary", "related"):
                            if summary[group]:
                                print(f"    {group}: " + ", ".join(summary[group]))
                for key, outcome in summary["watched"].items():
                    print(f"    {key}: {outcome['outcome']}", *outcome.get("directReferences", []),
                          outcome.get("lexicalReason", ""))
                if "expect" in row and not args.watch:
                    continue
                for note in summary["diagnostics"]:
                    print("    " + note)
            if row.get("lostExpected"):
                print("  lost expected primary:", ", ".join(row["lostExpected"]))
            if args.current or "expect" in row:
                continue
            print("  added:", ", ".join(row["added"]) or "none")
            print("  removed:", ", ".join(row["removed"]) or "none")
        for lock in payload.get("candidateLockConflicts", []):
            print(f"  candidate conflicts with lock: {lock['file']}#{lock['pointer']}")
        print(payload["limitation"])
    elif args.config_command == "compare":
        print("Configuration comparison (preview only; review content before adoption)")
        from agent_devtools.work.agent_context_view import render_item
        for label in ("before", "after"):
            p = payload[label]
            print(f"  {label}: {p['estimatedTokens']} primary + {p['relatedEstimatedTokens']} related estimated tokens")
            for k in ("knowledge", "possiblyRelated"):
                for row in p[k]:
                    print(render_item(row))
            for note in p.get("knowledgeDiagnostics", []):
                print("  " + note)
        print("  added: " + (", ".join(payload["added"]) or "none"))
        print("  removed: " + (", ".join(payload["removed"]) or "none"))
        for row in payload["candidateLockConflicts"]:
            print(f"  candidate conflicts with lock: {row['file']}#{row['pointer']}")
        print("  " + payload["limitation"])
    else:
        print(json.dumps(payload, ensure_ascii=False))
    return 0
