"""Portable project references. Only this machine's registry contains paths."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from agent_devtools.core.config_view import config_text
from pathlib import Path
from urllib.parse import urlsplit

from .core.io import atomic_json_write
from .work.task_history import valid_digest, valid_id

ID = re.compile(r"[a-z0-9][a-z0-9_.-]{0,95}")


def parse_reference(value):
    prefix, project, kind, key = value.split(":", 3)
    ident, sep, revision = key.partition("@")
    if (prefix != "project" or kind != "knowledge" or not ID.fullmatch(project)
            or not valid_id(ident) or (sep and not valid_digest(revision))):
        raise ValueError(f"invalid project knowledge reference {value}")
    return project, ident, revision


def config(root):
    path = root / "agent-tools.json"
    data = json.loads(config_text(path, encoding="utf-8-sig")) if path.exists() else {}
    if not isinstance(data, dict):
        raise ValueError("invalid agent-tools.json")
    project = data.get("projectId")
    links = data.get("relatedProjects", [])
    if project is None and not links:
        return None, {}
    if not isinstance(project, str) or not ID.fullmatch(project) or not isinstance(links, list):
        raise ValueError("expected lowercase projectId and relatedProjects array")
    related = {}
    for link in links:
        if not isinstance(link, dict) or set(link) != {"id", "relation"}:
            raise ValueError("relatedProjects entries require only id and relation")
        name, relation = link["id"], link["relation"]
        if (not isinstance(name, str) or not ID.fullmatch(name) or name == project or name in related
                or not isinstance(relation, str) or not relation.strip()):
            raise ValueError("invalid or duplicate related project")
        related[name] = relation
    return project, related


def home():
    return Path(os.environ.get("AGENT_DEVTOOLS_HOME") or Path.home() / ".agent-devtools").expanduser().resolve()


@contextmanager
def locked():
    directory = home()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "projects.lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            if not handle.tell():
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        yield  # close releases the lock on both platforms


def registry():
    path = home() / "projects.json"
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("projects"), dict):
        projects = data["projects"]
        if all(isinstance(group, dict) and all(
                isinstance(row, dict) and isinstance(row.get("path"), str)
                and Path(row["path"]).is_absolute() and row.get("role") in ("development", "production")
                for row in group.values()) for group in projects.values()):
            return projects
    raise ValueError(f"invalid project registry {path}")


def register(root, project, role=None):
    path = str(root.resolve())
    key = hashlib.sha256(os.path.normcase(path).encode()).hexdigest()[:16]
    with locked():
        projects = registry()
        group = projects.setdefault(project, {})
        row = {"path": path, "role": role or group.get(key, {}).get("role", "development")}
        if group.get(key) != row:
            group[key] = row
            atomic_json_write(home() / "projects.json", {"version": 1, "projects": projects})
    return key


def git_info(root):
    def read(*args):
        try:
            return subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.DEVNULL,
                                           timeout=4, text=True).strip()
        except (OSError, subprocess.SubprocessError):
            return None
    if not (root / ".git").exists():
        return {}
    return {"branch": read("branch", "--show-current"), "commit": read("rev-parse", "--verify", "HEAD")}


def snapshot_path(project):
    return home() / "snapshots" / f"project-{project}.json"


def describe(project, group):
    copies = []
    for key, row in group.items():
        path = Path(row["path"])
        try:
            if config(path)[0] != project:
                continue
        except (ValueError, OSError):
            continue
        copies.append({"checkout": key, **row, **git_info(path)})
    if len(copies) > 1:
        status = "ambiguous"
    elif copies:
        row = copies[0]
        protected = row["role"] == "production" or row.get("branch") in ("prod", "production")
        status = "explicit-only" if protected else "available"
    else:
        status = "snapshot" if snapshot_path(project).is_file() else "unavailable"
    return {"status": status, "checkouts": copies}


def on_begin(root, project, related):
    try:
        key = register(root, project)
        groups = registry()
        return {"projectId": project, "checkout": key, "related": {
            name: {"relation": relation, "status": describe(name, groups.get(name, {}))["status"]}
            for name, relation in related.items()}}
    except (ValueError, OSError) as exc:
        return {"projectId": project, "warning": str(exc)}


def inventory(root, project):
    from .work.knowledge_inventory import read_inventory, require_project_inventory
    if config(root)[0] != project:
        raise ValueError(f"projectId mismatch for {project}")
    inv = require_project_inventory(root) or read_inventory(root)
    if not inv.validation["ok"]:
        raise ValueError(f"invalid knowledge inventory for {project}")
    return {"version": 1, "projectId": project, "records": list(inv.records), "sources": inv.sources}


def save_snapshot(root, project, origin):
    data = inventory(root, project)
    meta = {"createdAt": datetime.now(timezone.utc).isoformat(), **origin}
    path = snapshot_path(project)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with locked():
        atomic_json_write(path, {**data, "origin": meta})
    return meta


def expand(root, reference, checkout):
    from .work.knowledge import effective_lifecycle_statuses
    from .work.projection_delta import fingerprint
    project, ident, revision = parse_reference(reference)
    _, related = config(root)
    if project not in related:
        raise ValueError(f"undeclared related project {project}")
    info = describe(project, registry().get(project, {}))
    status = info["status"]
    if checkout or status == "available":
        row = next((r for r in info["checkouts"] if not checkout or r["checkout"] == checkout), None)
        if not row:
            raise ValueError(f"checkout unavailable for {project}")
        data = inventory(Path(row["path"]), project)
        origin = {"mode": "working-tree", **row}
    elif status == "snapshot":
        data = json.loads(snapshot_path(project).read_text(encoding="utf-8"))
        if data["version"] != 1 or data["projectId"] != project:
            raise ValueError("snapshot identity mismatch")
        origin = {**data["origin"], "mode": "snapshot", "warning": "offline snapshot, freshness unknown"}
    else:
        raise ValueError(f"{project} {status}. Run projects list and select --checkout or provide a local copy")
    record = next((r for r in data["records"] if r["id"] == ident), None)
    if record is None:
        raise ValueError(f"knowledge record unavailable: {reference}")
    source = data["sources"][ident]
    digest = fingerprint(record)
    if digest != source["revision"] or (revision and revision != digest):
        raise ValueError(f"knowledge revision unavailable: {reference}")
    return {"format": "agent-devtools-knowledge-explanation", "formatVersion": 1,
            "projectId": project, "origin": origin, "source": source, "record": record,
            "reference": f"project:{project}:knowledge:{ident}@{digest}",
            "effectiveLifecycleStatus": effective_lifecycle_statuses(data["records"])[ident],
            "scope": record.get("scope", []), "evidenceRefs": record.get("evidenceRefs", [])}


def fetch(project, url, branch):
    """Explicit HTTPS import only. Never check out or execute remote files."""
    import zipfile
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
        raise ValueError("use an HTTPS repository URL without credentials or query")
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        repo = base / "repo"
        tree = base / "tree"
        tree.mkdir()
        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always", *args],
                cwd=base, timeout=90, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        git("clone", "--bare", "--depth=1", "--single-branch", "--no-tags",
            *([f"--branch={branch}"] if branch else []), "--", url, str(repo))
        commit = git("-C", str(repo), "rev-parse", "HEAD").decode().strip()
        archive = base / "data.zip"
        git("-C", str(repo), "archive", "--format=zip", f"--output={archive}", "HEAD")
        remaining = 64 * 1024 * 1024
        with zipfile.ZipFile(archive) as files:
            for entry in files.infolist():
                name = entry.filename
                if not (name == "agent-tools.json" or name.endswith(".md")
                        or (name.startswith(".agent-knowledge/") and name.endswith(".json"))):
                    continue
                remaining -= entry.file_size
                dest = tree / name
                if (remaining < 0 or ":" in name or "\\" in name or ".." in name.split("/")
                        or tree not in dest.resolve().parents or (entry.external_attr >> 28) == 10):
                    raise ValueError("unsafe or oversized Git snapshot")
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(files.read(entry))
        return save_snapshot(tree, project, {"commit": commit, "branch": branch, "via": "git"})


def configure(parser):
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("list")
    register_cmd = commands.add_parser("register")
    register_cmd.add_argument("--role", choices=["development", "production"], required=True)
    commands.add_parser("snapshot")
    remote = commands.add_parser("fetch")
    remote.add_argument("project")
    remote.add_argument("--url", required=True)
    remote.add_argument("--branch")


def main(root, args):
    from .work.knowledge import KnowledgeError
    try:
        project, related = config(root)
        if not project:
            raise ValueError("configure projectId first")
        if args.action == "register":
            result = {"checkout": register(root, project, args.role), "role": args.role}
        elif args.action == "snapshot":
            result = save_snapshot(root, project, git_info(root))
        elif args.action == "fetch":
            if args.project not in related:
                raise ValueError("undeclared related project")
            result = fetch(args.project, args.url, args.branch)
        else:
            groups = registry()
            result = {key: describe(key, groups.get(key, {})) for key in [project, *related]}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KnowledgeError, subprocess.SubprocessError) as exc:
        print(f"agent projects: {exc}", file=sys.stderr)
        return 2
