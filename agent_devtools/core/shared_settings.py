"""Measure one portable change on local control cases, never apply it."""
from __future__ import annotations

import hashlib
import io
import math
import re
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path

from .configuration import read_config, require_locks

THRESHOLD = "inference.retrieval.minScore"
RANKING = "inference.retrieval.ranking"
BUDGET = "begin.budget"
VERBOSITY = "ui.verbosity"
ALIASES = "languageProfile.overrides.lexicalAliases"
KEYS = (THRESHOLD, RANKING, BUDGET, VERBOSITY, ALIASES)
METRICS = ("matched", "first", "empty", "delivered", "characters")


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _value(key, value):
    if key == THRESHOLD:
        ok = type(value) in (float, int) and 0 <= value <= 1
    elif key == RANKING:
        ok = value in ("hybrid", "supplemental")
    elif key == BUDGET:
        ok = type(value) is int and 128 <= value <= 100000
    elif key == VERBOSITY:
        ok = value in ("compact", "verbose")
    elif key == ALIASES:
        # Only one intentionally supplied public word group. Never export the project profile.
        ok = (isinstance(value, dict) and len(value) == 1
              and re.fullmatch(r"[a-z][a-z-]{1,39}", next(iter(value)))
              and isinstance(words := next(iter(value.values())), list)
              and 2 <= len(words) <= 8
              and all(isinstance(w, str) and re.fullmatch(r"[a-zA-Zа-яА-ЯёЁ -]{2,48}", w) for w in words)
              and len(set(w.casefold() for w in words)) == len(words))
    else:
        ok = False
    _require(ok, "unsupported setting or invalid portable value")
    return value


def validate(trial):
    _require(isinstance(trial, dict) and set(trial) == {
        "setting", "previousValue", "value", "conditions", "evaluation"}, "invalid shared benchmark")
    key = trial["setting"]
    _value(key, trial["value"])
    if key == ALIASES:
        _require(trial["previousValue"] is None, "only new alias groups can be shared")
    else:
        _value(key, trial["previousValue"])
    conditions = trial["conditions"]
    _require(isinstance(conditions, dict) and type(conditions.get("knowledgeRecords")) is int
             and conditions["knowledgeRecords"] >= 0, "invalid corpus size")
    expected = {"knowledgeRecords"}
    if key in (THRESHOLD, RANKING):
        expected.update(("prefix", "modelFingerprint", "otherValue"))
        _require(conditions["prefix"] in ("qwen3", "nomic", "none")
                 and re.fullmatch("[0-9a-f]{64}", conditions["modelFingerprint"]), "invalid model identity")
        _value(RANKING if key == THRESHOLD else THRESHOLD, conditions["otherValue"])
    _require(set(conditions) == expected, "unknown benchmark condition")
    ev = trial["evaluation"]
    _require(set(ev) == {"queries", "negative", "before", "after"} and type(ev["queries"]) is int
             and 1 <= ev["queries"] <= 32 and type(ev["negative"]) is int
             and 0 <= ev["negative"] <= ev["queries"], "invalid case counts")
    for side in ("before", "after"):
        m = ev[side]
        _require(set(m) == set(METRICS) and all(type(m[k]) is int and m[k] >= 0 for k in METRICS)
                 and max(m["matched"], m["first"]) <= ev["queries"] - ev["negative"]
                 and m["empty"] <= ev["negative"], "invalid measurements")


def _local(root, key, value):
    from ..inference import _authorized, _retrieval_settings
    from ..ui import load_verbosity
    from .lexical import parse_profile
    _value(key, value)
    config = read_config(root)
    require_locks(root, config)
    candidate = deepcopy(config)
    conditions = {}
    if key in (THRESHOLD, RANKING):
        settings = _retrieval_settings(root, config)
        _require(isinstance(settings, dict), "no configured embedding retrieval")
        provider = _authorized(root, settings["provider"], "embed", "knowledge")
        prefix = settings.get("prefix", "none")
        _require(prefix in ("qwen3", "nomic", "none"), "invalid prefix")
        threshold = _value(THRESHOLD, settings["minScore"])
        ranking = _value(RANKING, settings.get("ranking", "supplemental"))
        previous = threshold if key == THRESHOLD else ranking
        conditions = dict(prefix=prefix, otherValue=ranking if key == THRESHOLD else threshold,
                          modelFingerprint=hashlib.sha256(provider["models"]["embed"].encode()).hexdigest())
        if "inference" in candidate:
            candidate["inference"]["retrieval"][key.split(".")[-1]] = value
    elif key == BUDGET:
        previous = 1400  # begin --budget default, not context.defaultBudget
    elif key == VERBOSITY:
        previous = load_verbosity(root)
        candidate.setdefault("ui", {})["verbosity"] = value
    else:
        previous = None
        profile = candidate.get("languageProfile")
        _require(isinstance(profile, dict), "configure languageProfile first")
        aliases = profile.setdefault("overrides", {}).setdefault("lexicalAliases", {})
        group, = value
        _require(group not in aliases or aliases[group] == value[group], "local alias group already differs")
        if group in aliases:
            previous = value
        aliases.update(value)
        parse_profile(profile)
    require_locks(root, config, candidate=candidate)
    return previous, conditions, config, candidate


def compare(root, trial):
    validate(trial)
    previous, conditions, _, _ = _local(root, trial["setting"], trial["value"])
    matches = all(trial["conditions"][k] == v for k, v in conditions.items())
    return dict(setting=trial["setting"], localValue=previous, proposedValue=trial["value"],
                compatible=matches, alreadySet=previous == trial["value"],
                baselineMatches=previous == trial["previousValue"], writesProjectConfiguration=False)


def _scores(root, config, active, cases):
    from ..inference import _authorized, _retrieval_settings
    from .inference_benchmark import _prefixes, cached_vectors
    settings = _retrieval_settings(root, config)
    name = settings["provider"]
    prefix = settings.get("prefix", "none")
    provider = _authorized(root, name, "embed", "comparison-query")
    _require(provider == _authorized(root, name, "embed", "knowledge"), "provider changed")
    _require(1 <= len(active) <= 256 and all(len(c["query"]) <= 512 for c in cases),
             "expected 1..256 active records and queries up to 512 characters")
    texts = [_prefixes(prefix)[1] + c["query"] for c in cases]
    vectors = cached_vectors(root, provider, prefix, active, texts)
    return [{ident: math.fsum(a*b for a, b in zip(vector, doc)) for ident, doc in zip(active, vectors)}
            for vector in vectors[len(active):]]


def _measure(root, cases, key, value, conditions, scores, profile, fingerprints):
    from ..work.context_projection import prepare_context
    from ..work.cli import _render_begin_knowledge
    totals = dict.fromkeys(METRICS, 0)
    outcomes = []
    for i, case in enumerate(cases):
        kwargs = {}
        if scores is not None:
            threshold, ranking = ((value, conditions["otherValue"]) if key == THRESHOLD
                                  else (conditions["otherValue"], value))
            kwargs["preview_embeddings"] = ({k: v for k, v in scores[i].items() if v >= threshold}, ranking)
        if profile is not None:
            kwargs["language_profile_override"] = profile
        p = prepare_context(root, task=case["query"], stage="orient", entry_catalogue=True, preview=True,
                            budget=value if key == BUDGET else 1400, **kwargs)
        fingerprints.add(p["comparisonCorpusFingerprint"])
        ids = [r["id"] for r in p["knowledge"] + p["possiblyRelated"]]
        order = p["retrievalDiagnostics"].get("embeddings", {}).get("readingOrder", ids)
        expected = set(case["expect"])
        passed = expected.issubset(ids) if expected else not ids
        outcomes.append(passed)
        totals["matched"] += int(bool(expected) and passed)
        totals["empty"] += int(not expected and passed)
        totals["first"] += int(bool(order) and order[0] in expected)
        totals["delivered"] += len(ids)
        text = io.StringIO()
        with redirect_stdout(text):
            _render_begin_knowledge(p, brief=key != VERBOSITY or value == "compact")
        totals["characters"] += len(text.getvalue())
    return totals, outcomes


def benchmark(root, key, value, case_path, send_queries, also=()):
    from .configuration_cli import _read_cases
    from .inference_benchmark import active_records
    from ..work.knowledge_inventory import project_records
    from ..work.state import load_task_state
    previous, conditions, config, candidate = _local(root, key, value)
    values = [value, *also]
    _require(len(values) <= 8 and (not also or key in (THRESHOLD, BUDGET)), "up to eight numeric candidates")
    for option in values:
        _value(key, option)
    _require(all(v != previous and v not in values[:i] for i, v in enumerate(values)),
             "each candidate must differ from the baseline and other candidates")
    if also and key == THRESHOLD:
        for option in also:
            _local(root, key, option)
    cases = _read_cases(Path(case_path))
    _require(len({c["query"].strip() for c in cases}) == len(cases), "duplicate control query")
    active = active_records(project_records(root))
    _require(all(set(c["expect"]) <= active.keys() for c in cases), "unknown or inactive expected record")
    state = load_task_state(root)
    scores = None
    if key in (THRESHOLD, RANKING):
        _require(send_queries, "embedding trials require --send-queries and comparison-query permission")
        scores = _scores(root, config, active, cases)
    fingerprints = set()
    before, base = _measure(root, cases, key, previous, conditions, scores, None, fingerprints)
    results = []
    for option in values:
        after, proposed = _measure(root, cases, key, option, conditions, scores,
                                   candidate["languageProfile"] if key == ALIASES else None, fingerprints)
        trial = dict(setting=key, previousValue=previous, value=option,
                     conditions=dict(conditions, knowledgeRecords=len(active)),
                     evaluation=dict(queries=len(cases), negative=sum(not c["expect"] for c in cases),
                                     before=before, after=after))
        validate(trial)
        lost = [i for i, (a, b) in enumerate(zip(base, proposed), 1) if a and not b]
        gained = [i for i, (a, b) in enumerate(zip(base, proposed), 1) if b and not a]
        benefit = bool(gained or after["first"] > before["first"] or
                       (after["first"] == before["first"] and after["characters"] < before["characters"]))
        results.append(dict(trial=trial, regressions=lost, improvements=gained, eligible=benefit and not lost))
    _require(len(fingerprints) == 1 and config == read_config(root) and state == load_task_state(root)
             and active == active_records(project_records(root))
             and (previous, conditions) == _local(root, key, value)[:2], "inputs changed during benchmark")

    def rank(row):
        m = row["trial"]["evaluation"]["after"]
        return row["eligible"], -len(row["regressions"]), len(row["improvements"]), m["first"], -m["characters"]

    best = max(results, key=rank)
    return dict(best, alternatives=[r for r in results if r is not best], writesProjectConfiguration=False)


def configure(commands):
    for name in ("benchmark", "compare"):
        cmd = commands.add_parser(name, help="evaluate an ADT setting" if name == "benchmark"
                                  else "compare a shared setting with this project and optionally retest")
        if name == "benchmark":
            cmd.add_argument("setting", choices=KEYS)
            cmd.add_argument("value", help="number, mode or JSON object containing one new public alias group")
            cmd.add_argument("--also", action="append", default=[], help="additional threshold or budget, repeatable")
            cmd.add_argument("--save", action="store_true", help="propose a measured improvement for user review")
            cmd.add_argument("--tag", action="append", default=[])
            cmd.add_argument("--target", action="append", default=[])
        else:
            cmd.add_argument("id")
            cmd.add_argument("--revision", type=int, required=True)
        cmd.add_argument("--cases", required=name == "benchmark", help="local config compare cases JSON file")
        cmd.add_argument("--send-queries", action="store_true",
                         help="allow sending control questions to the authorized embedding provider")
        cmd.add_argument("--json", action="store_true", dest="json_output")


def proposal(trial):
    key, value = trial["setting"], trial["value"]
    ev = trial["evaluation"]
    before, after = ev["before"], ev["after"]
    desc = f"add {next(iter(value))}" if key == ALIASES else f"{trial['previousValue']} -> {value}"
    summary = (f"Evaluate {key} {desc} locally. {trial['conditions']['knowledgeRecords']} records, "
               f"{ev['queries']} cases, passed {before['matched']+before['empty']} -> "
               f"{after['matched']+after['empty']}, top 1 {before['first']} -> {after['first']}, "
               f"rows {before['delivered']} -> {after['delivered']}, "
               f"chars {before['characters']} -> {after['characters']}.")
    return summary, "Measured with shared benchmark, orient stage. Review the structured trial before adoption."


def display(result):
    if "sourceEvaluation" in result:
        print(f"{result['setting']} · local={result['localValue']} · proposed={result['proposedValue']} "
              f"· compatible={result['compatible']} · inScope={result['inScope']} · {result['status']}")
        if "local" not in result:
            return
        result = result["local"]
    for row in [result, *result["alternatives"]]:
        trial = row["trial"]
        ev = trial["evaluation"]
        print(f"{trial['setting']} · {trial['previousValue']} -> {trial['value']} · {ev['queries']} cases")
        print("  " + " · ".join(f"{k} {ev['before'][k]} -> {ev['after'][k]}" for k in METRICS))
        print(f"  gained {row['improvements']} · lost {row['regressions']} · eligible={row['eligible']}")
    if result.get("proposal"):
        r = result["proposal"]
        print(f"  {r['status']} · shared read {r['id']} --revision {r['revision']}")
    if result.get("skipped"):
        print("  Not saved: " + result["skipped"])
