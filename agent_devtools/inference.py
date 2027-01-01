"""Offline plans, synthetic probes and opt-in knowledge retrieval experiments."""
from __future__ import annotations

import argparse
import ipaddress
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from . import projects
from .core.configuration import read_config, require_locks

OPERATIONS = ("embed", "rerank", "generate")
EMBED_DATA = ("task-query", "knowledge", "comparison-query")
DATA = (*EMBED_DATA, "code", "logs", "synthetic")
ZONES = ("local", "lan", "cloud")


def configure(parser):
    sub = parser.add_subparsers(dest="inference_command", required=True)
    index = sub.add_parser("index", help="inspect, build, activate or roll back independent indexes")
    index.add_argument("action", choices=("status","build","evaluate","activate","rollback"))
    index.add_argument("profile", nargs="?")
    index.add_argument("--cases", help="local JSON file of labelled comparison questions")
    index.add_argument("--apply", action="store_true")
    index.add_argument("--background", action="store_true")
    index.add_argument("--maintenance", action="store_true", help=argparse.SUPPRESS)
    index.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    index.add_argument("--json", action="store_true", dest="json_output")
    history = sub.add_parser("history", help="recent model attempts in this project, no prompt or response text")
    history.add_argument("--limit", type=int, default=10)
    history.add_argument("--json", dest="json_output", action="store_true")
    routes = sub.add_parser("routes", aliases=["health", "status"], help="offline automatic routes and cooldowns")
    routes.add_argument("--json", action="store_true", dest="json_output")
    doctor = sub.add_parser("doctor", help="check HTTPS trust without HTTP requests or model calls")
    target = doctor.add_mutually_exclusive_group(required=True)
    target.add_argument("--maiden", action="store_true", help="use the selected MAIDEN route")
    target.add_argument("--provider", help="embedding provider for knowledge")
    doctor.add_argument("--json", action="store_true", dest="json_output")
    probe = sub.add_parser("probe", help="send one fixed synthetic request to an allowed local or LAN model")
    probe.add_argument("--provider", required=True)
    probe.add_argument("--operation", choices=("generate", "embed"), required=True)
    probe.add_argument("--json", action="store_true", dest="json_output")
    bench = sub.add_parser("benchmark", help="compare retrieval on a fixed synthetic RU/EN corpus")
    bench.add_argument("--provider", required=True)
    bench.add_argument("--prefix", choices=("none", "nomic", "qwen3"), default="none")
    bench.add_argument("--json", action="store_true", dest="json_output")
    compare = sub.add_parser("compare", help="send active knowledge excerpts and queries for embedding comparison")
    compare.add_argument("--provider", required=True)
    compare.add_argument("--query", required=True, action="append")
    compare.add_argument("--prefix", choices=("none", "nomic", "qwen3"), default="none")
    compare.add_argument("--cached", action="store_true", help="require cached document vectors and embed only queries")
    compare.add_argument("--preview", action="store_true", help="show exact inputs locally without contacting the provider")
    compare.add_argument("--json", action="store_true", dest="json_output")
    refresh = sub.add_parser("refresh", help="embed only missing and changed active knowledge excerpts")
    refresh.add_argument("--provider", required=True)
    refresh.add_argument("--prefix", choices=("none", "nomic", "qwen3"), default="none")
    refresh.add_argument("--background", action="store_true", help="launch one automatic refresh and return")
    refresh.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    refresh.add_argument("--json", action="store_true", dest="json_output")
    plan = sub.add_parser(
        "plan", help="inspect policy and model candidates offline, without reading credentials")
    plan.add_argument("--operation", choices=OPERATIONS, required=True)
    plan.add_argument("--data", choices=DATA, required=True)
    plan.add_argument("--json", action="store_true", dest="json_output")
    for command in (plan, probe, bench):
        command.add_argument("--infra", action="store_true", help="use user-authorized built-in fixtures only")


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _check(key not in result, "duplicate key in inference.json")
        result[key] = value
    return result


def _provider(provider, *, ssh=False):
    extra = {"ssh"} if ssh else set()
    _check(isinstance(provider, dict) and set(provider) - extra <= {"zone", "url", "models", "apiKeyEnv", "apiKeyFile", "httpSyntheticIP", "thinking", "autoTrustLan", "reasoning_effort", "embeddingSpace", "localRuntime"},
           "invalid provider fields, use apiKeyEnv or apiKeyFile for credentials")
    zone = provider.get("zone")
    _check(zone in ZONES, "invalid provider zone")
    url = provider.get("url")
    _check(isinstance(url, str) and url.isascii() and not re.search(r"[\s\\?#@\x00-\x1f\x7f]", url),
           "invalid provider URL")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise ValueError("invalid provider URL") from None
    _check(host and port != 0 and parts.scheme in (("ssh",) if ssh else ("https", "http")), "invalid provider URL")
    _check(provider.get("thinking", "default") in ("default", "qwen-no-think"), "invalid thinking mode")
    if "reasoning_effort" in provider:
        _check(provider["reasoning_effort"] in ("none", "low", "medium", "high")
               and provider.get("thinking", "default") == "default", "invalid reasoning_effort")
    if "embeddingSpace" in provider:
        _check(isinstance(provider["embeddingSpace"], str) and projects.ID.fullmatch(provider["embeddingSpace"]),
               "invalid embeddingSpace")
    _check(type(provider.get("autoTrustLan", False)) is bool, "autoTrustLan must be boolean")
    if ssh:
        from .core.inference_ssh import validate
        validate(provider)
    elif "httpSyntheticIP" in provider or provider.get("autoTrustLan"):
        from .core.inference_client import http_pin
        http_pin(provider)
    elif zone == "local":
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = host == "localhost"
        _check(loopback, "local requires a loopback address")
    else:
        _check(parts.scheme == "https", "lan and cloud require HTTPS")
    if "apiKeyFile" in provider:
        from .core.inference_client import key_filename
        key_filename(provider)
    elif (zone != "local" and parts.scheme == "https") or "apiKeyEnv" in provider:
        key = provider.get("apiKeyEnv")
        _check(isinstance(key, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key),
               "expected apiKeyEnv variable name")
    models = provider.get("models")
    _check(isinstance(models, dict) and models and set(models) <= set(OPERATIONS)
           and all(isinstance(m, str) and re.fullmatch(r"[a-zA-Z0-9._:/+-]{1,160}", m) for m in models.values()),
           "invalid models mapping")
    if "localRuntime" in provider:
        from .core.local_embeddings import validate
        validate(provider)


def _load(path, *, ssh=False):
    if not path.exists():
        return {}, []
    try:
        with path.open("rb") as stream:
            raw = stream.read(262145)
        _check(len(raw) <= 262144, "inference.json exceeds 256 KiB")
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("cannot read inference.json") from None
    _check(isinstance(data, dict) and set(data) == {"version", "providers", "grants"}
           and type(data["version"]) is int and data["version"] == 1, "invalid inference.json v1")
    providers, grants = data["providers"], data["grants"]
    _check(isinstance(providers, dict) and isinstance(grants, list), "expected provider map and grants list")
    for name, provider in providers.items():
        _check(projects.ID.fullmatch(name), "invalid provider ID")
        _provider(provider, ssh=ssh)
    for grant in grants:
        _check(isinstance(grant, dict) and set(grant) - {"automatic"} == {"root", "provider", "operation", "data"}
               and type(grant.get("automatic", False)) is bool
               and isinstance(grant["root"], str) and Path(grant["root"]).is_absolute()
               and isinstance(grant["provider"], str) and grant["provider"] in providers
               and grant["operation"] in OPERATIONS
               and grant["operation"] in providers[grant["provider"]]["models"]
               and grant["data"] in DATA, "invalid grant or missing provider model")
    return providers, grants


def _directory_match(rule, checkout, *, legacy=False):
    _check(isinstance(rule, dict) and set(rule) == {"version", "directories", "provider", "url",
           "zone", "automatic", "prefix", "minScore"} and type(rule["version"]) is int and rule["version"] == 1
           and isinstance(rule["provider"], str) and projects.ID.fullmatch(rule["provider"])
           and rule["zone"] in ("local", "lan") and isinstance(rule["url"], str)
           and type(rule["automatic"]) is bool and (not legacy or rule["automatic"])
           and rule["prefix"] in ("none", "qwen3", "nomic")
           and type(rule["minScore"]) in (int, float) and 0 <= rule["minScore"] <= 1,
           "invalid trusted directory rule")
    directories = rule["directories"]
    _check(isinstance(directories, list) and 1 <= len(directories) <= 64,
           "expected 1..64 trusted directories")
    for value in directories:
        _check(isinstance(value, str) and Path(value).is_absolute() and Path(value).parent != Path(value)
               and ".." not in Path(value).parts, "expected absolute non-root trusted directory")
    return any(Path(value) in checkout.parents for value in directories)


def _trusted_rules(root: Path) -> dict:
    """Prefer the provider policy. Never merge it with legacy grants."""
    home = projects.home()
    path = home / "trusted-providers.json"
    legacy = not (path.exists() or path.is_symlink())
    if legacy:
        path = home / "trusted-local.json"
        if not path.exists():
            return {}
    checkout = root.resolve()
    _check(not path.is_symlink() and checkout not in path.resolve().parents and path.is_file(),
           "expected user trust file outside checkout")
    with path.open("rb") as stream:
        raw = stream.read(16385)
    _check(len(raw) <= 16384, "trust file exceeds 16 KiB")
    try:
        config = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    except (UnicodeError, RecursionError, ValueError):
        raise ValueError("cannot read trust file") from None
    if legacy:
        if _directory_match(config, checkout, legacy=True):
            return {config["provider"]: dict(config, allowData=["knowledge", "task-query"])}
        return {}
    _check(isinstance(config, dict) and set(config) == {"version", "rules"}
           and type(config["version"]) is int and config["version"] == 1
           and isinstance(config["rules"], list), "invalid trusted-providers.json v1")
    matches = {}
    for entry in config["rules"]:
        _check(isinstance(entry, dict) and "version" not in entry, "invalid provider rule")
        rule = dict(entry, version=1)
        _check(rule.pop("ranking", "supplemental") in ("supplemental", "hybrid"), "invalid ranking")
        classes = rule.pop("allowData", None)
        auto = rule.get("automatic")
        _check(isinstance(classes, list) and classes and all(k in EMBED_DATA for k in classes)
               and len(set(classes)) == len(classes) and type(auto) is bool
               and (not auto or {"knowledge", "task-query"} <= set(classes)),
               "invalid embedding data policy")
        if _directory_match(rule, checkout):
            name = rule["provider"]
            _check(name not in matches, "overlapping directory grants for provider")
            matches[name] = entry
    _check(sum(r["automatic"] for r in matches.values()) <= 1, "ambiguous automatic provider")
    return matches


def _retrieval_settings(root, config):
    if "inference" in config:
        policy = config["inference"]
        return policy.get("retrieval") if isinstance(policy, dict) else None
    rule = next((r for r in _trusted_rules(root).values() if r["automatic"]), None)
    if rule:
        return {key: rule[key] for key in ("provider", "prefix", "minScore")} | {"background": True, "ranking": rule.get("ranking", "supplemental")}
    return None


def _routes(root, operation, data, *, automatic=False):
    config = read_config(root)
    require_locks(root, config)
    rules = _trusted_rules(root) if operation == "embed" and data in EMBED_DATA else {}
    maiden_routes = {}
    if automatic and operation == "generate" and data == "knowledge":
        from .maiden import trusted_generation
        if "maiden" in config:
            _check(isinstance(config["maiden"], dict) and config["maiden"].get("enabled") is True,
                   "project disabled MAIDEN")
        maiden_routes = trusted_generation(root)
    policy = config.get("inference", {})
    if maiden_routes and "inference" not in config:
        policy = {"allowZones":["lan"], "allowData":["knowledge"], "allowHttpKnowledge":True}
    if rules and "inference" not in config:
        policy = {"allowZones": [r["zone"] for r in rules.values()], "allowData": list(EMBED_DATA),
                  "allowHttpKnowledge": True}
    _check(isinstance(policy, dict) and set(policy) <= {"allowZones", "allowData", "allowHttpSynthetic", "allowHttpKnowledge", "retrieval"},
           "invalid project inference policy")
    _check(type(policy.get("allowHttpSynthetic", False)) is bool, "expected boolean allowHttpSynthetic")
    _check(type(policy.get("allowHttpKnowledge", False)) is bool, "expected boolean allowHttpKnowledge")
    zones, classes = policy.get("allowZones", []), policy.get("allowData", [])
    _check(isinstance(zones, list) and all(z in ZONES for z in zones)
           and isinstance(classes, list) and all(c in DATA for c in classes), "invalid project allow lists")
    checkout = root.resolve()
    path = projects.home() / "inference.json"
    _check(not path.is_symlink() and checkout not in path.parents, "expected user inference.json outside checkout")
    providers, grants = _load(path)
    if operation == "embed":
        extension = path.parent / "extensions" / "local-runtime.v1.json"
        if extension.exists() or extension.is_symlink():
            _check(extension.resolve() == extension and extension.is_file(), "invalid local runtime extension")
            extra, permissions = _load(extension)
            _check(not providers.keys() & extra.keys() and all("localRuntime" in row for row in extra.values()),
                   "local runtime extension requires new managed provider IDs")
            providers.update(extra)
            grants.extend(permissions)
    transport = path.parent / "extensions/inference-ssh.v1.json"
    if transport.exists() or transport.is_symlink():
        try:
            _check(transport.resolve() == transport and transport.is_file(), "invalid SSH registry")
            extra, permissions = _load(transport, ssh=True)
        except (OSError, ValueError):
            # A malformed optional extension cannot disable standalone providers.
            extra, permissions = {}, []
        _check(not providers.keys() & extra.keys() and all(maiden_routes[n].get("useRegistry")
               for n in maiden_routes.keys() & extra.keys()),
               "SSH requires dedicated provider IDs")
        providers.update(extra)
        grants.extend(permissions)
    for name, route in maiden_routes.items():
        if route.get("useRegistry"):
            registered = providers.get(name, {})
            _check(registered.get("zone") == "lan" and registered["url"] == route["url"]
                   and "generate" in registered["models"]
                   and registered["models"]["generate"] == route["models"]["generate"]
                   and (registered["url"].startswith(("https://", "ssh://")) or registered.get("autoTrustLan") is True),
                   "MAIDEN registry pin mismatch")
        else:
            _check(name not in providers, "MAIDEN provider ID already in inference.json")
            providers[name] = route
    allowed = {g["provider"] for g in grants if g["operation"] == operation and g["data"] == data
               and Path(g["root"]) == checkout and (not automatic or g.get("automatic"))}
    rows = []
    for name, provider in providers.items():
        zone = provider["zone"]
        model = provider["models"].get(operation)
        reasons = []
        if "httpSyntheticIP" in provider or provider.get("autoTrustLan"):
            synthetic = data == "synthetic" and policy.get("allowHttpSynthetic")
            knowledge = (data in EMBED_DATA and operation == "embed"
                         and provider.get("autoTrustLan") and policy.get("allowHttpKnowledge"))
            if not (synthetic or knowledge or (name in maiden_routes and policy.get("allowHttpKnowledge"))):
                reasons.append("http-lan-policy-denied" if provider.get("autoTrustLan") else "http-synthetic-only-opt-in")
        if not model:
            reasons.append("unsupported-operation")
        rule = rules.get(name)
        inherited = bool(rule and data in rule["allowData"] and zone == rule["zone"]
                         and (not automatic or (rule["automatic"] and data != "comparison-query"))
                         and provider["url"] == rule["url"] and model
                         and (zone == "local" or provider.get("autoTrustLan") is True
                              or provider["url"].startswith(("https://", "ssh://"))))
        if name in maiden_routes:
            inherited = True
        managed = ("inference" not in config and name in allowed and zone == "local"
                   and "localRuntime" in provider and data in ("knowledge", "task-query")
                   and any(r["automatic"] and r["zone"] == "lan" for r in rules.values()))
        if not managed and (rules or maiden_routes) and "inference" not in config and not inherited:
            reasons.append("outside-default-route")
        if name not in allowed and not inherited:
            reasons.append("no-user-grant")
        if zone not in zones and not managed:
            reasons.append("project-zone-denied")
        if data not in classes:
            reasons.append("project-data-denied")
        rows.append(dict(provider=name, zone=zone, model=model, reasons=reasons,
                         status="blocked" if reasons else "candidate"))
        if inherited:
            rows[-1]["trustedDirectory"] = True
    return providers, rows


def plan(root, operation, data):
    _, rows = _routes(root, operation, data)
    return dict(format="agent-devtools-inference-plan", formatVersion=1, operation=operation,
                data=data, offline=True, executionEnabled=False, providers=rows)


def _authorized(root, name, operation, data="synthetic", *, automatic=False):
    providers, rows = _routes(root, operation, data, automatic=automatic)
    row = next((r for r in rows if r["provider"] == name), None)
    _check(row is not None, "unknown provider")
    _check(not row["reasons"], "request blocked: " + ", ".join(row["reasons"]))
    _check(row["zone"] != "cloud", "cloud probes disabled until cost controls are available")
    return providers[name]


def probe(root, name, operation):
    from .core.inference_client import probe as request
    provider = _authorized(root, name, operation)
    result = request(provider, operation)
    return dict(format="agent-devtools-inference-probe", formatVersion=1, provider=name, operation=operation,
                model=provider["models"][operation], data="synthetic", status="pass", **result)


def main(root, args):
    if args.inference_command == "index":
        from .core.embedding_indexes import command
        return command(root, args)
    checking = args.inference_command == "probe"
    try:
        if args.inference_command == "history":
            from .core.inference_history import history
            _check(1 <= args.limit <= 128, "expected --limit 1..128")
            rows = history(root, args.limit)
            if args.json_output:
                print(json.dumps(dict(attempts=rows)))
            elif not rows:
                print("No recorded model attempts.")
            else:
                for row in rows:
                    print(row["at"], row["operation"], row["data"], row["provider"], row["model"],
                          str(row["elapsedMs"])+"ms", row.get("reason",row["status"]),
                          *([f"after={row['switchReason']}"] if "switchReason" in row else []))
            return 0
        if args.inference_command in ("routes", "health", "status"):
            from .core.inference_routing import describe
            report = describe(root)
            if args.json_output:
                print(json.dumps(report))
            else:
                print("Offline automatic routes. Eligibility does not imply availability.")
                if not report["routes"]:
                    print("No failover configured.")
                for row in report["routes"]:
                    print(" ".join(f"{key}={value}" for key, value in row.items()))
            return 0
        if args.inference_command == "doctor":
            from .core.inference_client import tls_report
            if args.maiden:
                from . import maiden
                name = maiden.selection(root)
                _check(name, "MAIDEN disabled or unconfigured")
                provider = maiden.route_for(root, name)
            else:
                name = args.provider
                provider = _authorized(root, name, "embed", "knowledge")
            report = dict(provider=name, **tls_report(provider))
            print(json.dumps(report) if args.json_output else " ".join(f"{k}={v}" for k, v in report.items()))
            return 0 if report["status"] == "pass" else 1
        if args.inference_command == "refresh":
            from .core.embedding_cache import refresh, launch
            from contextlib import nullcontext
            from .core.inference_history import refresh_worker
            _check(not (args.worker and args.background), "worker cannot launch another worker")
            with refresh_worker(root, args.provider) if args.worker else nullcontext() as worker:
                provider = _authorized(root, args.provider, "embed", "knowledge", automatic=args.worker or args.background)
                if worker is not None:
                    worker["model"] = provider["models"]["embed"]
                if args.background:
                    report = launch(root, args.provider, args.prefix)
                else:
                    report = refresh(root, provider, args.prefix, name=args.provider, automatic=args.worker)
        elif args.inference_command == "compare":
            from .core.inference_benchmark import compare_knowledge
            provider = _authorized(root, args.provider, "embed", "comparison-query")
            if not args.cached:
                _check(provider == _authorized(root, args.provider, "embed", "knowledge"),
                       "provider changed during authorization")
            report = compare_knowledge(root, provider, args.query, args.prefix, preview=args.preview, cached=args.cached)
        elif getattr(args, "infra", False):
            from .core import inference_fixtures
            if args.inference_command == "benchmark":
                report = inference_fixtures.embeddings(root, args.provider, args.prefix)
            elif checking:
                report = inference_fixtures.probe(root, args.provider, args.operation)
            else:
                report = inference_fixtures.plan(root, args.operation, args.data)
        elif args.inference_command == "benchmark":
            from .core.inference_benchmark import benchmark
            report = benchmark(_authorized(root, args.provider, "embed"), args.prefix)
        elif checking:
            report = probe(root, args.provider, args.operation)
        else:
            report = plan(root, args.operation, args.data)
    except (OSError, ValueError) as exc:
        print("agent inference:", str(exc) if isinstance(exc, ValueError) else "configuration unavailable",
              file=sys.stderr)
        return 2
    if args.json_output or (args.inference_command == "compare" and args.preview):
        print(json.dumps(report, ensure_ascii=False))
    elif args.inference_command == "refresh":
        print("Embedding cache:", report)
    elif args.inference_command == "compare":
        print(report["model"], report["records"], "records. Candidates only, no relevance threshold.")
        for item in report["results"]:
            print(item["query"])
            for key in ("lexical", "vector", "hybrid"):
                print(" ", key, *item[key])
    elif args.inference_command == "benchmark":
        print("Synthetic top-1 hits (six positive prompts per language, no abstention threshold for vectors)")
        for lang, row in report["hits"].items():
            print(lang, "lexical", row["lexical"], "vector", row["vector"])
        print("Unrelated controls: inspect nearest scores in --json before selecting a threshold.")
    elif checking:
        print("PASS synthetic probe:", report["provider"], report["operation"], report["model"])
    else:
        print("Offline plan only. Availability, credentials and costs unchecked. Execution disabled.")
        if not report["providers"]:
            filename = "extensions/inference-fixtures.v1.json" if report.get("infrastructure") else "inference.json"
            print("No providers configured. Optional user file: AGENT_DEVTOOLS_HOME/" + filename)
        for row in report["providers"]:
            print(row["provider"], row["zone"], row["model"] or "-", row["status"], *row["reasons"], *(["trusted-directory"] if row.get("trustedDirectory") else []))
    return 0
