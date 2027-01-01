"""User-owned profiles exclusively for built-in fixtures. No project input or routing."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from urllib.parse import urlsplit

from .. import inference, projects
from .inference_client import _peer_ok
from .io import atomic_json_write


def _profiles(root):
    path = projects.home() / "extensions/inference-fixtures.v1.json"
    if not path.exists() and not path.is_symlink():
        return {}
    check = inference._check
    check(path.resolve() == path and root.resolve() not in path.parents
          and path.is_file() and path.stat().st_size <= 32768, "invalid infrastructure registry")
    try:
        config = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=inference._unique)
    except (ValueError, RecursionError):
        raise ValueError("invalid infrastructure registry") from None
    check(isinstance(config, dict) and set(config) == {"version", "providers"}
          and type(config["version"]) is int and config["version"] == 1
          and isinstance(config["providers"], dict), "expected fixture registry v1")
    for name, profile in config["providers"].items():
        check(projects.ID.fullmatch(name) and isinstance(profile, dict), "invalid fixture profile")
        check("apiKeyEnv" not in profile and "httpSyntheticIP" not in profile and "autoTrustLan" not in profile,
              "fixture credentials must use a user key file")
        inference._provider(profile, ssh="ssh" in profile)
        url = urlsplit(profile["url"])
        check(set(profile["models"]) <= {"embed", "generate"} and
              ("localRuntime" in profile or
               (profile["zone"] == "lan" and url.path == "/v1" and url.scheme in ("https", "ssh")
                and _peer_ok("lan", url.hostname))), "expected managed local runtime or private HTTPS/SSH")
    return config["providers"]


def plan(root, operation, data):
    inference._check(data == "synthetic" and operation in ("embed", "generate"),
                     "infrastructure only supports fixed synthetic fixtures")
    rows = [dict(provider=name, zone=p["zone"], model=p["models"][operation],
                 status="candidate", reasons=[], infrastructure=True)
            for name, p in _profiles(root).items() if operation in p["models"]]
    return dict(format="agent-devtools-inference-plan", formatVersion=1, operation=operation,
                data=data, offline=True, executionEnabled=False, providers=rows, infrastructure=True)


def _start(root, name, operation, *, probe=False):
    profile = _profiles(root).get(name)
    inference._check(profile and operation in profile["models"], "untrusted infrastructure fixture")
    # Keep manual probes independent of longer benchmark runs.
    key = hashlib.sha256(json.dumps([name, operation, probe]).encode()).hexdigest()
    path = projects.home() / "fixture-rate" / (key + ".json")
    with projects.locked():
        inference._check(not path.parent.is_symlink() and not path.is_symlink()
                         and not path.with_suffix(".json.tmp").is_symlink(), "invalid fixture rate path")
        if path.exists():
            inference._check(path.is_file() and time.time()-path.stat().st_mtime >= (5 if probe else 60),
                             "infrastructure fixture cooldown")
        atomic_json_write(path, {"version": 1})

    def before_request():
        from .. import maiden
        deadline = time.monotonic() + 120
        while (maiden.directory() / "queue.sqlite").exists():
            try:
                with maiden.read_database() as db:
                    row = db.execute("SELECT cooldown FROM control").fetchone()
                    inference._check(row and type(row[0]) in (int, float), "invalid foreground state")
                    until = row[0]
            except sqlite3.Error:
                raise ValueError("cannot verify foreground activity") from None
            if until <= time.time():
                break
            if time.monotonic() >= deadline:
                raise ValueError("foreground workload active")
            time.sleep(1)
        inference._check(_profiles(root).get(name) == profile, "infrastructure profile changed")
    return profile, before_request


def probe(root, name, operation):
    from .inference_client import probe as request
    profile, guard = _start(root, name, operation, probe=True)
    guard()
    return dict(format="agent-devtools-inference-probe", formatVersion=1, provider=name,
                operation=operation, model=profile["models"][operation], data="synthetic",
                infrastructure=True, status="pass", **request(profile, operation, background=True))


def embeddings(root, name, prefix):
    from .inference_benchmark import benchmark
    profile, guard = _start(root, name, "embed")
    result = benchmark(profile, prefix, before_request=guard)
    return dict(result, infrastructure=True, provider=name)


def generation(root, name, stability):
    from .maiden_benchmark import run, compare_runs
    profile, guard = _start(root, name, "generate")
    route = dict(profile, generation=dict(maxTokens=512, ttlSeconds=60))
    result = run(route, before_request=guard)
    if stability:
        result["stability"] = compare_runs(result, run(route, before_request=guard))
    return dict(result, infrastructure=True, provider=name)
