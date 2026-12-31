"""Opt-in ordered failover. A route never grants access to a provider."""
from __future__ import annotations

import hashlib
import json
import math
import time

from .. import inference, projects
from .inference_client import Unavailable
from .io import atomic_json_write


def settings(root):
    path = projects.home() / "inference-routing.json"
    if not path.exists() and not path.is_symlink():
        return {}, 2, 60
    check = inference._check
    check(not path.is_symlink() and root.resolve() not in path.parents and path.is_file()
          and path.stat().st_size <= 16384, "invalid routing file")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=inference._unique)
    except (RecursionError, ValueError):
        raise ValueError("invalid inference-routing.json") from None
    check(isinstance(data, dict) and set(data) - {"health"} == {"version", "routes"}
          and type(data["version"]) is int and data["version"] == 1, "expected routing version 1")
    routes, health = data["routes"], data.get("health", {})
    check(isinstance(routes, dict) and set(routes) <= {"embed", "generate"}, "invalid operations")
    check(isinstance(health, dict) and set(health) <= {"failureThreshold", "cooldownSeconds"},
          "invalid routing health settings")
    limit, delay = health.get("failureThreshold", 2), health.get("cooldownSeconds", 60)
    check(type(limit) is int and 1 <= limit <= 20 and type(delay) is int and 1 <= delay <= 3600,
          "invalid routing threshold or cooldown")
    for route in routes.values():
        check(isinstance(route, dict) and set(route) == {"strategy", "providers"}
              and route["strategy"] == "failover", "expected failover strategy")
        names = route["providers"]
        check(isinstance(names, list) and 2 <= len(names) <= 4
              and all(isinstance(n, str) and projects.ID.fullmatch(n) for n in names)
              and len(set(names)) == len(names), "expected 2-4 distinct provider IDs")
    return {op: r["providers"] for op, r in routes.items()}, limit, delay


def _identity(op, name, provider):
    raw = [op, name, provider["url"], provider["models"][op]]
    return hashlib.sha256(json.dumps(raw).encode()).hexdigest()


def _health(key):
    path = projects.home() / "inference-health" / (key + ".json")
    try:
        if (not path.parent.is_symlink() and path.is_file() and not path.is_symlink()
                and path.stat().st_size <= 2048):
            row = json.loads(path.read_text(encoding="utf-8"))
            if (isinstance(row, dict) and set(row) == {"failures", "until", "failovers", "lastSuccess"}
                    and all(type(v) in (float, int) and 0 <= v < 1e13 for v in row.values())):
                return path, row
    except (OSError, ValueError, RecursionError):
        pass
    return path, dict(failures=0, until=0, failovers=0, lastSuccess=0)


def _record(key, limit, delay, success, backup):
    try:
        with projects.locked():
            path, row = _health(key)
            if path.parent.is_symlink() or path.with_suffix(".json.tmp").is_symlink():
                return
            if success:
                row.update(failures=0, until=0, lastSuccess=int(time.time()))
                row["failovers"] += int(backup)
            else:
                row["failures"] += 1
                if row["failures"] >= limit:
                    row["until"] = time.time() + delay
            atomic_json_write(path, row)
    except OSError:
        pass  # Disposable state must not turn a successful call into a retry.


def _resolve(root, op, name, data, automatic):
    if op == "generate":
        from ..maiden import route_for
        return route_for(root, name)
    return inference._authorized(root, name, op, data, automatic=automatic)


def _compatible(op, primary, candidate):
    return op == "generate" or (primary.get("embeddingSpace") is not None
            and primary["embeddingSpace"] == candidate.get("embeddingSpace")
            and primary["models"]["embed"] == candidate["models"]["embed"])


def execute(root, op, name, primary, call, *, data="knowledge", automatic=True, deadline=None):
    """Call only for normal MAIDEN jobs, cache refreshes and task queries."""
    routes, limit, delay = settings(root)
    names = routes.get(op, [])
    if not names or names[0] != name:
        return call(primary)
    failure = None
    for index, target in enumerate(names):
        candidate = primary
        if index:
            if deadline is not None and time.monotonic() >= deadline:
                break
            if settings(root)[0].get(op) != names or _resolve(root, op, name, data, automatic) != primary:
                raise ValueError("provider changed during failover")
            try:
                candidate = _resolve(root, op, target, data, automatic)
            except (ValueError, OSError):
                continue
            if not _compatible(op, primary, candidate):
                continue
        key = _identity(op, target, candidate)
        if _health(key)[1]["until"] > time.time():
            continue
        if deadline is not None and time.monotonic() >= deadline:
            break
        try:
            result = call(candidate)
        except Unavailable as exc:
            _record(key, limit, delay, False, index)
            failure = exc
            continue
        _record(key, limit, delay, True, index)
        return result
    if failure:
        raise failure
    raise Unavailable("probe providers in cooldown")


def describe(root):
    routes, limit, delay = settings(root)
    rows = []
    for op, names in routes.items():
        if op == "generate":
            from ..maiden import selection
            selected = selection(root)
        else:
            conf = inference._retrieval_settings(root, inference.read_config(root))
            selected = conf.get("provider") if conf else None
        for data in (("knowledge", "task-query") if op == "embed" else ("knowledge",)):
            primary = None
            for index, name in enumerate(names):
                row = dict(operation=op, data=data, provider=name, selected=names[0] == selected,
                           role="reserve" if index else "primary")
                rows.append(row)
                try:
                    candidate = _resolve(root, op, name, data, True)
                except (ValueError, OSError):
                    row.update(status="blocked")
                    continue
                if not index:
                    primary = candidate
                _, state = _health(_identity(op, name, candidate))
                wait = max(0, math.ceil(state["until"] - time.time()))
                status = "cooldown" if wait else "eligible"
                if not primary:
                    status = "primary-blocked"
                elif index and not _compatible(op, primary, candidate):
                    status = "incompatible"
                row.update(status=status, cooldownSeconds=wait, failures=state["failures"],
                           failovers=state["failovers"], lastSuccess=state["lastSuccess"])
    return dict(offline=True, failureThreshold=limit, cooldownSeconds=delay, routes=rows)
