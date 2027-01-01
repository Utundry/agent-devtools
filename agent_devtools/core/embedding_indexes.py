"""Opt-in, independent embedding spaces. Only the user store selects a profile."""
from contextlib import closing, contextmanager, ExitStack
import hashlib
import json
import math
import time
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys

from .. import inference, projects
from . import embedding_cache as cache, inference_routing
from .inference_benchmark import active_records, _vectors, _prefixes
from ..work.knowledge_inventory import project_records


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def settings(root):
    path = projects.home() / "extensions/embedding-indexes.v1.json"
    if not path.exists() and not path.is_symlink():
        return None
    data = inference_routing._read(root, path)
    check = inference._check
    check(isinstance(data, dict) and set(data) == {"version", "projects"}
          and type(data["version"]) is int and data["version"] == 1
          and isinstance(data["projects"], dict), "invalid index registry")
    spec = data["projects"].get(str(root.resolve()))
    if spec is None:
        return None
    check(isinstance(spec, dict) and set(spec) <= {"profiles", "fallback", "localOnly"}
          and type(spec.get("localOnly", False)) is bool, "invalid index settings")
    profiles = spec.get("profiles")
    check(isinstance(profiles, dict) and 1 <= len(profiles) <= 8, "expected 1-8 profiles")
    for name, row in profiles.items():
        check(projects.ID.fullmatch(name) and isinstance(row, dict)
              and set(row) - {"background"} == {"provider", "revision", "prefix", "minScore"}
              and all(isinstance(row[k], str) and projects.ID.fullmatch(row[k]) for k in ("provider","revision"))
              and row["prefix"] in ("qwen3", "nomic", "none")
              and type(row["minScore"]) in (int,float) and 0 <= row["minScore"] <= 1
              and type(row.get("background", False)) is bool, "invalid index profile")
    check("fallback" not in spec or (isinstance(spec["fallback"], str) and spec["fallback"] in profiles),
          "unknown fallback index")
    return spec


def resolve(root, name, *, automatic=False):
    spec = settings(root)
    if not spec or name not in spec["profiles"]:
        raise ValueError("unknown index profile")
    row = spec["profiles"][name]
    provider = inference._authorized(root, row["provider"], "embed", "knowledge", automatic=automatic)
    if spec.get("localOnly") and provider["zone"] != "local":
        raise ValueError("local-only index requires local provider")
    identity = _digest([1, str(root.resolve()), name, row["provider"], row["prefix"],
                        row["revision"], provider])
    folder = root / ".agent-cache/embedding-indexes/v1" / identity
    return row, provider, folder


def _safe(path):
    if path.resolve() != path.absolute() or any(Path(str(path)+s).is_symlink() for s in ("-journal","-wal","-shm")):
        raise ValueError("linked index path refused")
    return path


@contextmanager
def _lock(folder):
    _safe(folder).mkdir(mode=0o700, parents=True, exist_ok=True)
    with _safe(folder / "writer.lock").open("a+b") as handle:
        if os.name == "posix":
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        yield


def _inventory(root, resolved):
    row, provider, _ = resolved
    records = active_records(project_records(root))
    return cache._inputs(root, provider, row["prefix"], records.values())


def _read(path, inputs):
    if not _safe(path).is_file():
        return {}
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.05)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        return cache._read(db, inputs)


def lookup(root, resolved, records):
    row, provider, folder = resolved
    return _read(folder / "ready.sqlite3", cache._inputs(root, provider, row["prefix"], records))


def _maintenance_open(root):
    from .. import maiden
    if not maiden.selection(root):
        return False
    with maiden.read_database() as db:
        return bool(db.execute("""SELECT 1 FROM control, maintenance
            WHERE paused=0 AND epoch=0 AND root=? AND until>?""",
            (str(root.resolve()), time.time())).fetchone())


def build(root, name, *, worker=False, maintenance=False):
    resolved = resolve(root, name, automatic=worker)
    row, provider, folder = resolved
    spec = settings(root)
    def guard():
        if maintenance and not _maintenance_open(root):
            raise ValueError("maintenance window closed")
        if (settings(root) != spec or resolve(root, name, automatic=worker) != resolved
                or (worker and not row.get("background"))):
            raise ValueError("index profile changed or background disabled")
    guard()
    with _lock(folder):
        inputs = _inventory(root, resolved)
        if not inputs:
            raise ValueError("no active knowledge")
        ready = _safe(folder / "ready.sqlite3")
        draft = _safe(folder / "building.sqlite3")
        saved = _read(ready, inputs)
        if len(saved) == len(inputs) and len({len(v) for v in saved.values()}) == 1:
            return dict(status="ready", records=len(inputs), embedded=0)
        with closing(sqlite3.connect(draft, timeout=.1)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("CREATE TABLE IF NOT EXISTS embeddings(digest TEXT PRIMARY KEY, vector BLOB NOT NULL)")
            saved.update(cache._read(db, inputs))
            keys = {key: text for key,text in inputs.values()}
            with db:
                db.execute("DELETE FROM embeddings")
                db.executemany("INSERT OR REPLACE INTO embeddings VALUES (?,?)",
                    [(inputs[k][0], struct.pack(f"<{len(v)}f", *v)) for k,v in saved.items()])
            missing = sorted(keys.keys() - {inputs[k][0] for k in saved})
            dimensions = {len(v) for v in saved.values()}
            for offset in range(0, len(missing), 5):
                guard()
                batch = missing[offset:offset+5]
                def fetch(target):
                    return _vectors(target, [keys[k] for k in batch])
                if spec.get("localOnly"):
                    with inference_routing.observe(root, row["provider"], provider, "embed", "knowledge"):
                        vectors = fetch(provider)
                else:
                    vectors = inference_routing.execute(root, "embed", row["provider"], provider, fetch, automatic=worker)
                dimensions.update(map(len, vectors))
                if len(vectors) != len(batch) or len(dimensions) != 1 or not 1 <= max(dimensions) <= 16384:
                    raise ValueError("index dimension changed; use a new revision")
                guard()
                with db:
                    db.executemany("INSERT INTO embeddings VALUES (?,?)",
                        [(k, struct.pack(f"<{len(v)}f", *v)) for k,v in zip(batch,vectors)])
            if len(dimensions) != 1 or len(cache._read(db, inputs)) != len(inputs):
                raise ValueError("incomplete or invalid index")
        guard()
        if _inventory(root, resolved) != inputs:
            raise ValueError("knowledge changed; resume index build")
        guard()
        draft.replace(ready)
        return dict(status="ready", records=len(inputs), embedded=len(missing))


def _control(root):
    return _safe(projects.home() / "embedding-indexes" / _digest(str(root.resolve())))


def selection(root):
    path = _safe(_control(root) / "selection.json")
    if not path.exists():
        return {}
    result = inference_routing._read(root, path)
    if not isinstance(result, dict) or set(result) != {"active","previous"}:
        raise ValueError("invalid index selection")
    for value in result.values():
        if value is not None and (not isinstance(value, list) or len(value)!=2
                                  or not all(isinstance(v,str) for v in value)):
            raise ValueError("invalid index identity")
    return result


def switch(root, name, *, rollback=False, apply=False):
    folder = _control(root)
    with ExitStack() as stack:
        if apply:
            stack.enter_context(_lock(folder))
        current = selection(root)
        if rollback:
            if "previous" not in current:
                raise ValueError("no previous selection")
            previous = current["previous"]
            name = previous[0] if previous else None
        target = None
        if name:
            resolved = resolve(root, name)
            row, provider, location = resolved
            target = [name, location.name]
            if rollback and target != previous:
                raise ValueError("previous profile changed")
            if apply:
                stack.enter_context(_lock(location))
            inputs = _inventory(root, resolved)
            vectors = _read(location / "ready.sqlite3", inputs)
            if not inputs or len(vectors)!=len(inputs) or len({len(v) for v in vectors.values()})!=1:
                raise ValueError("index not current; build first")
            if inference._authorized(root, row["provider"], "embed", "task-query", automatic=True) != provider:
                raise ValueError("query provider changed")
            if resolve(root, name) != resolved or _inventory(root, resolved) != inputs:
                raise ValueError("index changed during activation")
        elif not rollback:
            raise ValueError("expected index name")
        if apply and target != current.get("active"):
            if not name and (settings(root) or {}).get("localOnly"):
                raise ValueError("legacy rollback requires disabling localOnly explicitly")
            from .io import atomic_json_write
            _safe(folder / "selection.json.tmp")
            atomic_json_write(folder / "selection.json", dict(active=target, previous=current.get("active")))
        return dict(status="applied" if apply else "plan", profile=name or "legacy")


def launch(root, name, *, maintenance=False):
    script = Path(__file__).resolve().parents[2] / "agent.py"
    subprocess.Popen([sys.executable, str(script), "inference", "index", "build", name, "--maintenance" if maintenance else "--worker"],
                     cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    return dict(status="started", profile=name)


def schedule(root):
    spec = settings(root)
    if not spec:
        return
    from .configuration import read_config
    retrieval = inference._retrieval_settings(root, read_config(root))
    if not retrieval or retrieval.get("background") is False:
        return
    for name,row in spec["profiles"].items():
        if row.get("background"):
            try:
                resolved = resolve(root, name, automatic=True)
                inputs = _inventory(root, resolved)
                if inputs and len(_read(resolved[2]/"ready.sqlite3", inputs)) < len(inputs):
                    return launch(root, name, maintenance=True)
            except (ValueError, OSError, sqlite3.Error):
                continue


def selected(root):
    spec = settings(root)
    if not spec:
        return None
    active = selection(root).get("active")
    if not active and not spec.get("localOnly"):
        return None
    return spec, active


def matches(root, records, query, config, choice):
    spec, active = choice
    names = [active[0]] if active else []
    protected = False
    fallback = spec.get("fallback")
    if active and fallback and fallback not in names:
        names.append(fallback)
    trace, attempts = [], []
    facts = dict(records=len(records), cached=0, status="fallback", reason="no-ready-profile",
                 indexAttempts=attempts, queryRoute=trace)
    for name in names:
        step = dict(profile=name, status="authorization")
        attempts.append(step)
        try:
            resolved = resolve(root, name)
            row, provider, folder = resolved
            if protected and provider["zone"] == "lan" and provider["url"].startswith("http://"):
                step["status"] = "transport-downgrade"
                break
            protected = provider["url"].startswith(("ssh://", "https://"))
            if active and name == active[0] and folder.name != active[1]:
                step["status"] = "profile-changed"
                break
            if inference._authorized(root, row["provider"], "embed", "task-query", automatic=True) != provider:
                break
        except (OSError, ValueError):
            if spec.get("localOnly"):
                continue
            break
        try:
            vectors = lookup(root, resolved, records)
            facts.update(profile=name, cached=len(vectors))
            if len(vectors) < len(records) and row.get("background") and config.get("background", True):
                try:
                    if resolve(root, name, automatic=True) == resolved:
                        launch(root,name)
                except (OSError, ValueError):
                    pass
            if not vectors:
                step["status"]="cold"
                continue
            if not query or len(query)>512:
                step["status"]="invalid-query"
                break
            if settings(root) != spec or resolve(root, name) != resolved:
                step["status"] = "profile-changed"
                break
            _, prefix = _prefixes(row["prefix"])
            vector = cache._query(provider, prefix+query, root=root, name=row["provider"],
                                  trace=trace, direct=spec.get("localOnly",False))
            if not vector or any(len(v)!=len(vector) for v in vectors.values()):
                step["status"]="dimension-mismatch"
                continue
            scores = {k:math.fsum(a*b for a,b in zip(vector,v)) for k,v in vectors.items()}
            step["status"]="ready"
            facts.update(status="ready", ranking=config.get("ranking","supplemental"))
            facts.pop("reason")
            return {k:v for k,v in scores.items() if v>=row["minScore"]}, facts
        except cache.QueryFailure as exc:
            step["status"]=str(exc)
            if str(exc) not in ("connection-failed","provider-cooldown","local-starting","query-timeout","provider-unavailable"):
                break
        except (OSError,sqlite3.Error):
            step["status"]="cache-unavailable"
    if attempts:
        facts["reason"]=attempts[-1]["status"]
    return {}, facts


def evaluate(root, name, path, *, apply=False):
    """One expected record per question. Never persist questions or answers."""
    resolved = resolve(root, name)
    row, provider, folder = resolved
    with Path(path).open("rb") as stream:
        raw = stream.read(131073)
    if len(raw) > 131072:
        raise ValueError("comparison set exceeds 128 KiB")
    try:
        cases = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=inference._unique)
    except (ValueError, RecursionError):
        raise ValueError("invalid comparison set") from None
    inputs = _inventory(root, resolved)
    vectors = _read(folder / "ready.sqlite3", inputs)
    if not inputs or len(vectors) != len(inputs) or len({len(v) for v in vectors.values()}) != 1:
        raise ValueError("build a complete index before comparison")
    if not isinstance(cases, list) or not 1 <= len(cases) <= 32:
        raise ValueError("expected 1..32 comparison cases")
    for item in cases:
        if (not isinstance(item, dict) or set(item) != {"query", "expected"}
                or not isinstance(item["query"], str) or not item["query"].strip()
                or len(item["query"]) > 512 or not isinstance(item["expected"], str)
                or item["expected"] not in vectors):
            raise ValueError("expected nonempty query up to 512 characters and one active expected ID")
    doc, prefix = _prefixes(row["prefix"])
    inventory = sorted((key, text[len(doc):]) for key, (_, text) in inputs.items())
    report = dict(profile=name, cases=len(cases), records=len(inputs), coverage=1.0,
                  caseSet=_digest(cases), inventory=_digest(inventory))
    if not apply:
        return dict(report, status="plan")
    ranks = []
    started = time.monotonic()
    for item in cases:
        if (resolve(root, name) != resolved or
                inference._authorized(root, row["provider"], "embed", "comparison-query") != provider):
            raise ValueError("comparison authorization changed")
        vector, = _vectors(provider, [prefix + item["query"]])
        if len(vector) != len(next(iter(vectors.values()))):
            raise ValueError("comparison dimension mismatch")
        scores = {k: math.fsum(a*b for a,b in zip(vector,v)) for k,v in vectors.items()}
        order = sorted(scores, key=lambda k: (-scores[k], k))
        ranks.append(order.index(item["expected"]) + 1)
    if _inventory(root, resolved) != inputs or resolve(root, name) != resolved:
        raise ValueError("index changed during evaluation")
    return dict(report, status="evaluated", recallAt5=sum(r <= 5 for r in ranks)/len(ranks),
                mrr=sum(1/r for r in ranks)/len(ranks),
                meanMs=round((time.monotonic()-started)*1000/len(ranks)))


def command(root, args):
    from ..work.knowledge import KnowledgeError
    try:
        spec = settings(root)
        if not spec:
            raise ValueError("no index profiles for this project")
        action, name = args.action, args.profile
        worker = args.worker or args.maintenance
        if (action in ("status","rollback")) != (name is None):
            raise ValueError("build, evaluate and activate require a profile; status and rollback take none")
        if (args.background or worker) and (action != "build" or args.background and worker):
            raise ValueError("background is for build only")
        if (action == "evaluate") != bool(args.cases):
            raise ValueError("--cases is required for evaluate only")
        if args.apply and action not in ("activate","rollback","evaluate"):
            raise ValueError("apply is for evaluate, activate and rollback only")
        if action == "status":
            state = selection(root)
            profiles = {}
            for ident in spec["profiles"]:
                try:
                    resolved = resolve(root, ident)
                    inputs = _inventory(root, resolved)
                    folder = resolved[2]
                    cached = _read(folder/"ready.sqlite3", inputs)
                    profiles[ident] = dict(records=len(inputs), cached=len(cached),
                        ready=bool(inputs) and len(cached)==len(inputs) and len({len(v) for v in cached.values()})==1,
                        building=(folder/"building.sqlite3").exists(),
                        active=state.get("active")==[ident,folder.name],
                        previous=state.get("previous")==[ident,folder.name])
                except (ValueError, OSError, sqlite3.Error):
                    profiles[ident] = dict(status="unavailable")
            result = dict(profiles=profiles, localOnly=spec.get("localOnly", False))
        elif action == "evaluate":
            result = evaluate(root, name, args.cases, apply=args.apply)
        elif action == "build":
            if args.background:
                row, _, _ = resolve(root, name, automatic=True)
                if not row.get("background"):
                    raise ValueError("background disabled")
                result = launch(root, name)
            else:
                result = build(root, name, worker=worker, maintenance=args.maintenance)
        else:
            result = switch(root, name, rollback=action=="rollback", apply=args.apply)
        print(json.dumps(result, indent=None if args.json_output else 2))
        return 0
    except (OSError, ValueError, sqlite3.Error, KnowledgeError, RuntimeError) as exc:
        print("agent index:", str(exc) if isinstance(exc, ValueError) else "index unavailable", file=sys.stderr)
        return 2
