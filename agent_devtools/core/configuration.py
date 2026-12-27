"""Project-owned configuration decisions and explicit value locks.

These are integrity checks for a cooperative agent, not an access-control
boundary. Advice never changes effective configuration or verification gates.
"""
from __future__ import annotations

from copy import deepcopy
import json
from agent_devtools.core.config_view import config_text
from pathlib import Path
import re
from typing import Any

from .hashing import stable_fingerprint
from .io import atomic_json_write

CONFIG = "agent-tools.json"
MAX_LOCKS = 128
MAX_DECISIONS = 128
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_MISSING = object()


class ConfigurationError(ValueError):
    pass


def read_config(root: Path) -> dict:
    path = root / CONFIG
    if not path.exists():
        return {}
    try:
        raw = json.loads(config_text(path, encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise ConfigurationError("cannot read project configuration") from exc
    if not isinstance(raw, dict):
        raise ConfigurationError("agent-tools.json must be an object")
    return raw


def _pointer(pointer: Any) -> tuple[str, ...]:
    # Object keys only: positional array locks would silently change meaning
    # after insertion/reordering. Lock an array as a whole instead.
    if (not isinstance(pointer, str) or not pointer.startswith("/") or
            len(pointer) > 512 or re.search(r"~(?![01])", pointer)):
        raise ConfigurationError("lock pointer must be a non-root JSON pointer")
    parts = tuple(p.replace("~1", "/").replace("~0", "~") for p in pointer[1:].split("/"))
    if any(not p or any(ord(c) < 32 for c in p) for p in parts):
        raise ConfigurationError("invalid lock pointer")
    if parts[0] in {"configurationLocks", "practiceDecisions"}:
        raise ConfigurationError("lock/review metadata cannot itself be locked")
    return parts


def _at(data: Any, parts: tuple[str, ...]) -> Any:
    for key in parts:
        if not isinstance(data, dict):
            return _MISSING
        if key not in data:
            return _MISSING
        data = data[key]
    return data


def _value_fingerprint(value: Any) -> str:
    return stable_fingerprint({"present": False} if value is _MISSING else {"present": True, "value": value})


def _policy_name(config: dict) -> str | None:
    check = config.get("check")
    value = check.get("policy") if isinstance(check, dict) else None
    if not isinstance(value, str) or not value or "\\" in value:
        return None
    path = Path(value)
    if path.is_absolute() or any(p in {"..", "."} for p in value.split("/")):
        return None
    return path.as_posix()


def _document(root: Path, config: dict, file: str, replacements: dict | None = None) -> Any:
    if file == CONFIG:
        return config
    if file != _policy_name(config):
        raise ConfigurationError("lock file must be agent-tools.json or the configured project-relative check policy")
    path = root / file
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise ConfigurationError("lock file escapes the project") from exc
    if replacements is not None and file in replacements:
        return replacements[file]
    try:
        return json.loads(config_text(path, encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise ConfigurationError("locked policy is missing or unreadable") from exc


def _lock_rows(config: dict) -> list[dict]:
    rows = config.get("configurationLocks", [])
    if not isinstance(rows, list) or len(rows) > MAX_LOCKS:
        raise ConfigurationError("configurationLocks must be a bounded array")
    seen = set()
    for lock in rows:
        if (not isinstance(lock, dict) or set(lock) != {"file", "pointer", "valueFingerprint", "authority", "reason"}
                or not isinstance(lock["file"], str) or not lock["file"]
                or not isinstance(lock["valueFingerprint"], str) or not _DIGEST.fullmatch(lock["valueFingerprint"])
                or lock["authority"] not in ("user", "project")
                or not isinstance(lock["reason"], str) or not lock["reason"].strip() or len(lock["reason"]) > 500):
            raise ConfigurationError("invalid configuration lock declaration")
        key = (lock["file"], _pointer(lock["pointer"]))
        if key in seen:
            raise ConfigurationError("duplicate configuration lock")
        seen.add(key)
    return rows


def lock_status(root: Path, config: dict | None = None, *, candidate: dict | None = None,
                replacements: dict | None = None) -> list[dict]:
    """Check pins from the original config against an optional proposed config.

    Never return pinned values, raw env, or value digests in diagnostics.
    A missing value is distinct from null. A changed policy path conflicts.
    """
    config = read_config(root) if config is None else config
    effective = config if candidate is None else candidate
    results = []
    for lock in _lock_rows(config):
        try:
            value = _at(_document(root, effective, lock["file"], replacements), _pointer(lock["pointer"]))
            matches = _value_fingerprint(value) == lock["valueFingerprint"]
        except ConfigurationError:
            matches = False
        results.append({"file": lock["file"], "pointer": lock["pointer"], "authority": lock["authority"],
                        "reason": lock["reason"], "status": "locked" if matches else "conflict"})
    return results


def require_locks(root: Path, config: dict | None = None, *, candidate: dict | None = None,
                  replacements: dict | None = None) -> None:
    conflicts = [r for r in lock_status(root, config, candidate=candidate, replacements=replacements)
                 if r["status"] == "conflict"]
    if conflicts:
        addresses = ", ".join(f"{r['file']}#{r['pointer']} ({r['authority']})" for r in conflicts[:8])
        raise ConfigurationError("locked configuration changed: " + addresses +
                                 "; restore the value or explicitly review the lock (user approval for user locks)")


def pin(root: Path, *, file: str, pointer: str, authority: str, reason: str,
        user_approved: bool = False) -> dict:
    config = read_config(root)
    if not (root / CONFIG).is_file():
        raise ConfigurationError("bootstrap the project before creating a configuration lock")
    require_locks(root, config)
    if authority not in ("user", "project") or (authority == "user" and not user_approved):
        raise ConfigurationError("a user lock requires explicit user approval")
    parts = _pointer(pointer)
    document = _document(root, config, file)
    # No traversing arrays, including a request to pin an absent child of one.
    parent = document
    for key in parts[:-1]:
        if not isinstance(parent, dict):
            raise ConfigurationError("lock an array as a whole, not a positional member")
        parent = parent.get(key, {})
    if not isinstance(parent, dict):
        raise ConfigurationError("lock an array as a whole, not a positional member")
    lock = {"file": file, "pointer": pointer, "valueFingerprint": _value_fingerprint(_at(document, parts)),
            "authority": authority, "reason": reason}
    updated = deepcopy(config)
    updated.setdefault("configurationLocks", []).append(lock)
    _lock_rows(updated)
    atomic_json_write(root / CONFIG, updated)
    return {"file": file, "pointer": pointer, "authority": authority, "status": "locked"}


def preserve_for_replacement(root: Path, rendered: dict) -> dict:
    """Preserve project decisions and prohibit preset/force from erasing pins."""
    current = read_config(root)
    require_locks(root, current)
    if CONFIG not in rendered:
        require_locks(root, current, replacements=rendered)
        return rendered
    result = deepcopy(rendered)
    new = result[CONFIG]
    for name in ("configurationLocks", "practiceDecisions", "languageProfile"):
        if name in current:
            new[name] = deepcopy(current[name])
    require_locks(root, current, candidate=new, replacements=result)
    return result


def lock_scope(locks: list[dict], file: str, pointer: str) -> str:
    target = _pointer(pointer)
    scope = "none"
    for row in locks:
        if row["file"] != file or row["status"] != "locked":
            continue
        parts = _pointer(row["pointer"])
        if target[:len(parts)] == parts:
            return "full"
        if parts[:len(target)] == target:
            scope = "partial"
    return scope
