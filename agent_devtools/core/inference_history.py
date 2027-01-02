"""Bounded project-local attempt journal. Never serialize requests, responses or errors."""
from contextlib import contextmanager
from contextvars import ContextVar
import errno
import hashlib
import json
import os
import re
import secrets
import time

from .workspace import default_work_root

_LIMIT = 128
_manual = ContextVar("manual_model_call", default=None)
_NAME = re.compile(r"[0-9]{20}-[0-9a-f]{12}\.json")
_REASONS = {
    "embedding cache busy, invalid or knowledge unavailable": "cache-unavailable",
    "incomplete embedding batch": "incomplete",
    "SSH transport unavailable": "ssh-unavailable",
    "SSH channel failed": "ssh-channel",
    "invalid SSH inference profile": "ssh-profile",
    "invalid SSH credential path": "ssh-credential",
    "invalid verdict": "verdict-schema",
    "invalid verdict JSON": "verdict-json",
    "incomplete response": "incomplete",
    "invalid probe response or unexpected model": "response-or-model",
    "probe providers in cooldown": "provider-cooldown",
    "probe connection denied": "permission-denied",
}


def reason(exc):
    from .local_embeddings import Starting
    from .inference_client import Unavailable
    if isinstance(exc, Starting):
        return "starting"
    for err in (exc, exc.__context__):
        if isinstance(err, TimeoutError):
            return "timeout"
        if isinstance(err, PermissionError):
            return "permission-denied"
        if getattr(err, "errno", None) == errno.EROFS:
            return "read-only"
    text = str(exc)
    if text.startswith("request blocked:"):
        return "policy-denied"
    if text.startswith("invalid verdict: "):
        detail = text.removeprefix("invalid verdict: ")
        if re.fullmatch(r"(?:problem|action|fragmentA|fragmentB|quotes|quote\[[01]\])\.[a-z-]+", detail):
            return "verdict-" + detail.replace("[", "").replace("]", "")
    if text in _REASONS:
        return _REASONS[text]
    if re.fullmatch(r"probe returned HTTP [0-9]{3}", text):
        return "http-" + text[-3:]
    if text.startswith("TLS certificate"):
        return "tls-certificate"
    if text.startswith("invalid batch embeddings: "):
        subtype = text.split(": ")[-1]
        if subtype in ("json", "model", "indices", "shape", "values", "norm"):
            return "embedding-" + subtype
    if isinstance(exc, Unavailable):
        return "unavailable"
    if isinstance(exc, OSError):
        return "connection"
    return "invalid-response"


def _directory(root):
    key = hashlib.sha256(os.fsencode(root.resolve())).hexdigest()[:16]
    path = default_work_root(root, create=False) / "inference-history" / key
    if path.resolve() != path:
        raise ValueError("linked history directory")
    return path


def _files(path):
    return sorted((p for p in path.iterdir() if _NAME.fullmatch(p.name)
                   and not p.is_symlink() and p.is_file()), reverse=True)


def _save(root, row):
    try:
        path = _directory(root)
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = path / f"{time.time_ns():020d}-{secrets.token_hex(6)}.json"
        with target.open("x", encoding="utf-8") as file:
            json.dump(row, file)
        for old in _files(path)[_LIMIT:]:
            old.unlink(missing_ok=True)
    except (OSError, ValueError, RuntimeError):
        pass


@contextmanager
def observe(root, provider, config, operation, data, switch=None):
    if root is None:
        yield
        return
    row = dict(at=int(time.time()), operation=operation, data=data, provider=provider,
               model=config["models"][operation], status="ok",
               transport="ssh" if "ssh" in config else config.get("localRuntime", {}).get("backend")
               or config["url"].split(":",1)[0])
    if switch:
        row["switchReason"] = switch
    started = time.monotonic()
    try:
        yield
    except Exception as exc:
        row.update(status="failed", reason=reason(exc))
        raise
    finally:
        row["elapsedMs"] = round((time.monotonic()-started)*1000)
        _save(root, row)


@contextmanager
def refresh_worker(root, name):
    """Distinguish worker completion from the individual routed model requests."""
    started = time.monotonic()
    row = dict(at=int(time.time()), operation="refresh", data="knowledge", provider=name,
               model="unknown", transport="worker", status="failed", reason="worker-error")
    try:
        yield row
    except Exception as exc:
        row["reason"] = reason(exc)
        raise
    else:
        row.pop("reason")
        row["status"] = "ok"
    finally:
        row["elapsedMs"] = round((time.monotonic()-started)*1000)
        _save(root, row)


@contextmanager
def manual(root, name, data):
    token = _manual.set((root, name, data))
    try:
        yield
    finally:
        _manual.reset(token)


def manual_attempt(config, operation):
    root, name, data = _manual.get() or (None, None, None)
    return observe(root, name, config, operation, data)


def history(root, limit):
    rows = []
    try:
        files = _files(_directory(root))[:limit]
    except (OSError, RuntimeError, ValueError):
        return rows
    for file in files:
        try:
            if file.stat().st_size > 1024:
                continue
            row = json.loads(file.read_text(encoding="utf-8"))
            required = {"at","provider","model","operation","status","transport","data","elapsedMs"}
            if (isinstance(row, dict) and set(row) - {"reason","switchReason"} == required
                    and all(type(row[k]) is int for k in ("at","elapsedMs"))
                    and all(isinstance(v,str) and re.fullmatch(r"[a-zA-Z0-9._:/+-]{1,160}",v)
                            for k,v in row.items() if k not in ("at","elapsedMs"))):
                rows.append(row)
        except (ValueError, RecursionError, OSError):
            continue
    return rows
