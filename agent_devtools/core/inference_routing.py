"""Opt-in ordered failover. A route never grants access to a provider."""
from __future__ import annotations

import errno
import hashlib
import json
import math
import time

from .. import inference, projects
from .inference_client import Unavailable
from .inference_history import observe, reason
from .io import atomic_json_write
from .local_embeddings import Starting


def settings(root):
    home = projects.home()
    routes, limit, delay = _settings(root, home / "inference-routing.json", 1)
    extension = home / "extensions" / "inference-routing.v2.json"
    if extension.exists() or extension.is_symlink():
        extra, limit, delay = _settings(root, extension, 2, limit, delay)
        routes.update(extra)
    return routes, limit, delay


def _read(root, path):
    check = inference._check
    check(path.resolve() == path and root.resolve() not in path.parents and path.is_file()
          and path.stat().st_size <= 16384, "invalid routing file")
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=inference._unique)
    except (RecursionError, ValueError):
        raise ValueError("invalid routing JSON") from None


def _settings(root, path, version, limit=2, delay=60):
    if not path.exists() and not path.is_symlink():
        return {}, limit, delay
    check = inference._check
    data = _read(root, path)
    field = "schemaVersion" if version == 2 else "version"
    check(isinstance(data, dict) and set(data) - {"health"} == {field, "routes"}
          and type(data[field]) is int and data[field] == version, f"expected routing version {version}")
    routes, health = data["routes"], data.get("health", {})
    check(isinstance(routes, dict) and set(routes) <= {"embed", "generate", "embed-query", "embed-refresh"}, "invalid operations")
    check(isinstance(health, dict) and set(health) <= {"failureThreshold", "cooldownSeconds"},
          "invalid routing health settings")
    limit, delay = health.get("failureThreshold", limit), health.get("cooldownSeconds", delay)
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
    if "localRuntime" in provider:
        raw.append(json.dumps(provider["localRuntime"], sort_keys=True))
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


def _observation(root, route, data, names, anchor):
    # Provider health is shared. Evidence of returning to a primary is not.
    scope = [str(root.resolve()), route, data, names, anchor]
    key = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
    path = projects.home() / "inference-health" / ("route-" + key + ".json")
    try:
        if (not path.parent.is_symlink() and not path.is_symlink() and path.is_file()
                and path.stat().st_size <= 1024):
            row = json.loads(path.read_text(encoding="utf-8"))
            if (isinstance(row, dict) and set(row) == {"index", "at", "returnedAt"}
                    and all(type(v) is int and 0 <= v < 10**13 for v in row.values())
                    and row["index"] < len(names)):
                return path, row
    except (OSError, ValueError, RecursionError):
        pass
    return path, {}


def _record(key, limit, delay, success, backup, observation=None):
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
            if success and observation:
                scope, index = observation
                target, previous = _observation(*scope)
                if target.is_symlink() or target.with_suffix(".json.tmp").is_symlink():
                    return
                returned = not index and previous.get("index", 0) > 0
                atomic_json_write(target, dict(index=index, at=row["lastSuccess"],
                    returnedAt=row["lastSuccess"] if returned else previous.get("returnedAt", 0)))
    except OSError:
        pass  # Disposable state must not turn a successful call into a retry.


def _resolve(root, op, name, data, automatic):
    if op == "generate":
        from ..maiden import route_for
        return route_for(root, name)
    return inference._authorized(root, name, op, data, automatic=automatic)


def _downgrade(primary, candidate):
    return (("ssh" in primary or primary["url"].startswith("https://"))
            and candidate["zone"] == "lan" and candidate["url"].startswith("http://"))


def _compatible(root, op, anchor, primary, candidate):
    if op == "generate":
        return True
    model = primary["models"]["embed"]
    if model != candidate["models"]["embed"] or not candidate.get("embeddingSpace"):
        return False
    if primary.get("embeddingSpace"):
        return primary["embeddingSpace"] == candidate["embeddingSpace"]
    # Pin legacy anchors without changing their identity in the embedding cache.
    path = projects.home() / "extensions" / "embedding-spaces.v1.json"
    if "localRuntime" not in candidate or not (path.exists() or path.is_symlink()):
        return False
    pins = _read(root, path)
    inference._check(isinstance(pins, dict) and set(pins) == {"version", "providers"}
                     and type(pins["version"]) is int and pins["version"] == 1
                     and isinstance(pins["providers"], dict), "invalid embedding space pins")
    return pins["providers"].get(anchor) == dict(url=primary["url"], model=model,
                                                 embeddingSpace=candidate["embeddingSpace"])


def _route_key(routes, op, data):
    if op == "embed":
        key = "embed-query" if data == "task-query" else "embed-refresh"
        if key in routes:
            return key
    return op


def invoke(target, candidate, call, trace):
    if trace is None:
        return call(candidate)
    backend = candidate.get("localRuntime", {}).get("backend", "cpu") if "localRuntime" in candidate else candidate["zone"]
    attempt = dict(provider=target, backend=backend, status="attempted")
    if "ssh" in candidate:
        attempt.update(transport="ssh", zone="lan")
    trace.append(attempt)
    try:
        result = call(candidate)
    except (ValueError, OSError) as exc:
        if isinstance(exc, Starting):
            attempt["status"] = "starting"
        elif errno.EROFS in (getattr(exc, "errno", None), getattr(exc.__context__, "errno", None)):
            attempt["status"] = "read-only"
        elif isinstance(exc, PermissionError) or isinstance(exc.__context__, PermissionError):
            attempt["status"] = "permission-denied"
        else:
            attempt["status"] = "failed"
        raise
    attempt["status"] = "ok"
    return result


def execute(root, op, name, primary, call, *, data="knowledge", automatic=True, deadline=None, trace=None):
    """Call only for normal MAIDEN jobs, cache refreshes and task queries."""
    routes, limit, delay = settings(root)
    route_key = _route_key(routes, op, data) if automatic else op
    names = routes.get(route_key, [])
    if name not in names or (route_key == op and names[0] != name):
        with observe(root, name, primary, op, data):
            return invoke(name, primary, call, trace)
    failure = None
    switch = None
    for index, target in enumerate(names):
        candidate = primary
        if target != name or index:
            if deadline is not None and time.monotonic() >= deadline:
                break
            current = settings(root)[0]
            current_key = _route_key(current, op, data) if automatic else op
            if (current_key != route_key or current.get(route_key) != names
                    or _resolve(root, op, name, data, automatic) != primary):
                raise ValueError("provider changed during failover")
            if target != name:
                try:
                    candidate = _resolve(root, op, target, data, automatic)
                except (ValueError, OSError):
                    switch = "blocked"
                    continue
                if _downgrade(primary, candidate):
                    switch = "downgrade-blocked"
                    continue
                if not _compatible(root, op, name, primary, candidate):
                    switch = "incompatible"
                    continue
        key = _identity(op, target, candidate)
        if _health(key)[1]["until"] > time.time():
            switch = "cooldown"
            continue
        if deadline is not None and time.monotonic() >= deadline:
            break
        try:
            with observe(root, target, candidate, op, data, switch):
                result = invoke(target, candidate, call, trace)
        except Starting as exc:
            failure = exc
            switch = reason(exc)
            continue
        except Unavailable as exc:
            _record(key, limit, delay, False, index > 0)
            failure = exc
            switch = reason(exc)
            continue
        scope = (root, route_key, data, names, _identity(op, name, primary))
        _record(key, limit, delay, True, index > 0, (scope, index) if automatic else None)
        return result
    if failure:
        raise failure
    raise Unavailable("probe providers in cooldown")


def describe(root):
    routes, limit, delay = settings(root)
    rows = []
    for op in ("embed", "generate"):
        if not any(k.split("-")[0] == op for k in routes):
            continue
        if op == "generate":
            from ..maiden import selection
            selected = selection(root)
        else:
            conf = inference._retrieval_settings(root, inference.read_config(root))
            selected = conf.get("provider") if conf else None
        for data in (("knowledge", "task-query") if op == "embed" else ("knowledge",)):
            key = _route_key(routes, op, data)
            names = routes.get(key, [])
            if not names:
                continue
            active = selected in names if key != op else names[0] == selected
            anchor = selected if active else names[0]
            try:
                primary = _resolve(root, op, anchor, data, True)
            except (ValueError, OSError):
                primary = None
            observed = (_observation(root, key, data, names, _identity(op, anchor, primary))[1]
                        if primary and active else {})
            for index, name in enumerate(names):
                row = dict(operation=op, data=data, provider=name, selected=active, route=key,
                           role="reserve" if index else "primary")
                rows.append(row)
                try:
                    candidate = _resolve(root, op, name, data, True)
                except (ValueError, OSError):
                    row.update(status="blocked")
                    continue
                _, state = _health(_identity(op, name, candidate))
                wait = max(0, math.ceil(state["until"] - time.time()))
                status = "cooldown" if wait else "eligible"
                if not primary:
                    status = "primary-blocked"
                elif name != anchor and _downgrade(primary, candidate):
                    status = "blocked"
                elif name != anchor and not _compatible(root, op, anchor, primary, candidate):
                    status = "incompatible"
                if observed.get("index") == index:
                    row["lastRouteSuccess"] = observed["at"]
                if not index and observed.get("returnedAt"):
                    row["returnedToPrimaryAt"] = observed["returnedAt"]
                row.update(status=status, cooldownSeconds=wait, failures=state["failures"],
                           failovers=state["failovers"], lastSuccess=state["lastSuccess"])
    return dict(offline=True, failureThreshold=limit, cooldownSeconds=delay, routes=rows)
