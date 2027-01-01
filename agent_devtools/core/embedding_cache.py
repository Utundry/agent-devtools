"""Disposable, project-local knowledge vectors. Never persist task text or query vectors."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import threading
import time

from . import inference_routing

from .configuration import read_config
from .inference_benchmark import _excerpt, _prefixes, _vectors, active_records


def _namespace(root, provider, prefix):
    identity = [1, str(root.resolve()), provider["url"], provider["models"]["embed"], prefix]
    if "localRuntime" in provider:
        identity.append(provider["localRuntime"]["modelFile"])
    if "embeddingSpace" in provider:
        identity.append(provider["embeddingSpace"])
    return json.dumps(identity)


def _inputs(root, provider, prefix, records):
    doc, _ = _prefixes(prefix)
    namespace = _namespace(root, provider, prefix)
    inputs = {}
    for record in records:
        text = doc + _excerpt(record)
        digest = hashlib.sha256((namespace + "\0" + text).encode()).hexdigest()
        inputs[record["id"]] = (digest, text)
    return inputs


def _db(root):
    path = root / ".agent-cache" / "embeddings.sqlite3"
    if path.resolve() != path.absolute() or any(Path(str(path) + x).is_symlink() for x in ("-journal", "-wal", "-shm")):
        raise ValueError("linked embedding cache refused")
    return path


def _scoped_rows(conn, scope):
    # Pre-migration digests cannot be attributed without matching the original text.
    return conn.execute("SELECT digest, vector FROM scoped_embeddings WHERE scope=? OR scope IS NULL", (scope,))


def _read(conn, inputs, scope=None):
    found = {}
    rows = (_scoped_rows(conn, scope) if scope is not None
            else conn.execute("SELECT digest, vector FROM embeddings"))
    wanted = {key for key, _ in inputs.values()}
    for key, blob in rows:
        if key not in wanted:
            continue
        if not isinstance(blob, bytes) or not blob or len(blob) > 65536 or len(blob) % 4:
            continue
        vector = struct.unpack(f"<{len(blob)//4}f", blob)
        if math.isclose(math.hypot(*vector), 1.0, rel_tol=1e-5):
            found[key] = vector
    return {ident: found[key] for ident, (key, _) in inputs.items() if key in found}


def lookup(root, provider, prefix, records):
    path = _db(root)
    if not path.is_file():
        return {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.05)) as conn:
        inputs = _inputs(root, provider, prefix, records)
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scoped_embeddings'").fetchone():
            return _read(conn, inputs, _scope(root, provider, prefix))
        # A first refresh can roll back all DDL after a provider failure.
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='embeddings'").fetchone():
            return {}
        return _read(conn, inputs)


def _scope(root, provider, prefix):
    return hashlib.sha256(_namespace(root, provider, prefix).encode()).hexdigest()


def refresh(root, provider, prefix, *, name, automatic=False):
    from ..inference import _authorized
    from ..work.knowledge_inventory import project_records
    from ..work.knowledge import KnowledgeError
    path = _db(root)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with closing(sqlite3.connect(path, timeout=0.1)) as conn, conn:
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("BEGIN IMMEDIATE")
            scope = _scope(root, provider, prefix)
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scoped_embeddings'").fetchone():
                conn.execute("CREATE TABLE scoped_embeddings(digest TEXT PRIMARY KEY, vector BLOB NOT NULL, scope TEXT)")
                conn.execute("CREATE INDEX embedding_scope ON scoped_embeddings(scope)")
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='embeddings'").fetchone():
                    conn.execute("INSERT INTO scoped_embeddings(digest, vector) SELECT digest, vector FROM embeddings")
            records = active_records(project_records(root))
            inputs = _inputs(root, provider, prefix, records.values())
            cached = _read(conn, inputs, scope)
            missing = {key: text for ident, (key, text) in inputs.items() if ident not in cached}
            keys = list(missing)
            dimensions = {len(v) for v in cached.values()}
            if len(dimensions) > 1:
                raise ValueError("inconsistent cached dimensions")
            for start in range(0, len(keys), 5):
                if _authorized(root, name, "embed", "knowledge", automatic=automatic) != provider:
                    raise ValueError("provider changed during refresh")
                batch = keys[start:start + 5]
                vectors = inference_routing.execute(
                    root, "embed", name, provider, lambda target: _vectors(target, [missing[key] for key in batch]),
                    automatic=automatic)
                if len(vectors) != len(batch):
                    raise ValueError("incomplete embedding batch")
                dimensions.update(map(len, vectors))
                if len(dimensions) != 1 or max(dimensions) > 16384:
                    raise ValueError("embedding dimensions changed, rebuild the disposable cache")
                conn.executemany("INSERT OR REPLACE INTO scoped_embeddings VALUES (?,?,?)",
                                 [(k, struct.pack(f"<{len(v)}f", *v), scope) for k, v in zip(batch, vectors)])
            keep = {key for key, _ in inputs.values()}
            conn.executemany("UPDATE scoped_embeddings SET scope=? WHERE digest=? AND scope IS NULL",
                             ((scope, inputs[ident][0]) for ident in cached))
            owned = conn.execute("SELECT digest FROM scoped_embeddings WHERE scope=?", (scope,))
            obsolete = [(key,) for key, in owned if key not in keep]
            conn.executemany("DELETE FROM scoped_embeddings WHERE digest=?", obsolete)
            return dict(status="ready", records=len(inputs), reused=len(cached), embedded=len(keys), removed=len(obsolete))
    except (sqlite3.Error, KnowledgeError) as exc:
        raise ValueError("embedding cache busy, invalid or knowledge unavailable") from exc


def launch(root, name, prefix):
    script = Path(__file__).resolve().parents[2] / "agent.py"
    process = subprocess.Popen([sys.executable, str(script), "inference", "refresh", "--provider", name,
                                "--prefix", prefix, "--worker"], cwd=root, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return dict(status="started", pid=process.pid)


class QueryFailure(ValueError):
    """Fixed diagnostic codes only, never provider messages or query text."""


def _query(provider, text, *, root, name, trace=None, direct=False):
    # A socket timeout alone cannot bound DNS or a slow stream.
    results = []
    deadline = time.monotonic() + 0.95

    def request():
        try:
            def vector(target):
                return _vectors(target, [text], timeout=max(0.01, min(0.8, deadline - time.monotonic())))
            if direct:
                if provider["zone"] != "local":
                    raise ValueError("expected local provider")
                with inference_routing.observe(root, name, provider, "embed", "task-query"):
                    results.extend(inference_routing.invoke(name, provider, vector, trace))
                return
            results.extend(inference_routing.execute(root, "embed", name, provider, vector,
                                                     data="task-query", deadline=deadline, trace=trace))
        except (OSError, ValueError) as exc:
            if isinstance(exc, TimeoutError) or isinstance(exc.__context__, TimeoutError):
                reason = "query-timeout"
            elif isinstance(exc, inference_routing.Starting):
                reason = "local-starting"
            elif str(exc) == "probe providers in cooldown":
                reason = "provider-cooldown"
            elif str(exc).startswith("TLS certificate verification failed"):
                reason = "tls-certificate-failed"
            elif isinstance(exc, inference_routing.Unavailable):
                reason = "provider-unavailable"
            elif str(exc).startswith("probe returned HTTP "):
                reason = "provider-http"
            elif isinstance(exc, OSError) or str(exc).startswith("probe connection"):
                reason = "connection-failed"
            else:
                reason = inference_routing.reason(exc)
            results.append(QueryFailure(reason))

    worker = threading.Thread(target=request, daemon=True)
    worker.start()
    worker.join(1)
    if worker.is_alive():
        raise QueryFailure("query-timeout")
    if results and isinstance(results[0], QueryFailure):
        raise results[0]
    return results[0] if results else None


def entry_matches(root, records, query):
    """Return optional similarity leads only. Failure cannot block canonical selection."""
    from ..inference import _authorized, _retrieval_settings
    stage, facts = "configuration", {}
    try:
        settings = _retrieval_settings(root, read_config(root))
        if settings is None:
            return {}, None
        if not isinstance(settings, dict) or set(settings) - {"provider", "prefix", "minScore", "background", "ranking"}:
            raise ValueError
        name, prefix = settings["provider"], settings.get("prefix", "none")
        _, query_prefix = _prefixes(prefix)
        ranking = settings.get("ranking", "supplemental")
        if ranking not in ("supplemental", "hybrid"):
            raise ValueError
        threshold = settings["minScore"]
        if type(threshold) not in (int, float) or not 0 <= threshold <= 1:
            raise ValueError
        from . import embedding_indexes
        choice = embedding_indexes.selected(root)
        if choice:
            return embedding_indexes.matches(root, records, query, settings, choice)
        stage = "knowledge-authorization"
        provider = _authorized(root, name, "embed", "knowledge")
        stage = "cache-unavailable"
        cached = lookup(root, provider, prefix, records)
        facts = dict(records=len(records), cached=len(cached), status="cold")
        if len(cached) < len(records) and settings.get("background") is True:
            try:
                if _authorized(root, name, "embed", "knowledge", automatic=True) == provider:
                    facts["refresh"] = launch(root, name, prefix)["status"]
            except (ValueError, OSError):
                facts["refresh"] = "unavailable"
        if not cached or not query or len(query) > 512:
            return {}, dict(facts, reason="empty-cache" if not cached else "empty-query" if not query else "query-too-long")
        stage = "query-authorization"
        if _authorized(root, name, "embed", "task-query", automatic=True) != provider:
            raise ValueError
        stage = "query-failed"
        trace = []
        try:
            vector = _query(provider, query_prefix + query, root=root, name=name, trace=trace)
        finally:
            if trace:
                facts["queryRoute"] = [step.copy() for step in trace]
        if not vector or any(len(v) != len(vector) for v in cached.values()):
            return {}, dict(facts, status="fallback", reason="dimension-mismatch" if vector else "empty-response")
        scores = {key: math.fsum(a*b for a, b in zip(vector, v)) for key, v in cached.items()}
        return {k: v for k, v in scores.items() if v >= threshold}, dict(facts, status="ready", ranking=ranking)
    except QueryFailure as exc:
        return {}, dict(facts, status="fallback", reason=str(exc))
    except (OSError, ValueError, RuntimeError, sqlite3.Error, KeyError, TypeError):
        return {}, dict(facts, status="fallback", reason=stage)
