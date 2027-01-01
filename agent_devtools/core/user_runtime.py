"""User-owned shared runtime installations. Never use a project path as the registry."""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
from contextlib import nullcontext
from pathlib import Path
import tempfile

from .. import projects
from . import global_launcher as launcher
from .io import atomic_json_write


def configure(parser):
    parser.add_argument("action", choices=("status", "install", "attach", "detach", "rollback"))
    parser.add_argument("--apply", action="store_true", help="apply the displayed plan")
    parser.add_argument("--pin", action="store_true", help="attach to the current build without following updates")
    parser.add_argument("--json", action="store_true", dest="json_output")


def _configured(home):
    for name, keys in (("inference.json", ("providers",)), ("maiden.json", ("projects", "trustedGeneration")),
                       ("inference-routing.json", ("routes",)), ("trusted-providers.json", ("rules",)),
                       ("trusted-local.json", ("directories",)), ("extensions/local-runtime.v1.json", ("providers",)),
                       ("extensions/inference-routing.v2.json", ("routes",))):
        path = home / name
        if not path.is_file() or path.resolve() != path or path.stat().st_size > 262144:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (ValueError, RecursionError):
            continue
        if isinstance(data, dict) and any(isinstance(data.get(k), (dict, list)) and data[k] for k in keys):
            return True
    shared = home / "knowledge" / "shared.json"
    if shared.is_file() and shared.resolve() == shared and shared.stat().st_size <= 2 * 1024 * 1024:
        data = json.loads(shared.read_text(encoding="utf-8"))
        return isinstance(data, dict) and isinstance(data.get("records"), list) and any(
            isinstance(r, dict) and r.get("status") == "confirmed" and r.get("kind") == "configuration"
            for r in data["records"])
    return False


def _cleanup_marker(home, root):
    key = hashlib.sha256(os.fsencode(root.resolve())).hexdigest()
    return home / ("local-removal-offer.v1-" + key)


def _local_copy(root):
    path = root / "devtools/agent/agent.py"
    return path.is_file() and path.resolve() == path


def offer(root, advice):
    """Offer installation once per home, local removal once per attached checkout."""
    if os.name != "posix":
        return None
    try:
        home = projects.home()
        state = launcher._state(home)
        key = str(root.resolve())
        if key in state["roots"] and _local_copy(root):
            identity = state["roots"][key] or state["current"]
            if launcher._installed(home, identity) != Path(__file__).resolve().parents[2]:
                return None
            marker = _cleanup_marker(home, root)
            from .workspace import default_work_root
            if marker.exists() or (default_work_root(root) / marker.name).exists():
                return None
            try:
                marker.touch(mode=0o600, exist_ok=False)
            except OSError as exc:
                if exc.errno not in (errno.EROFS, errno.EACCES, errno.EPERM):
                    raise
                (default_work_root(root) / marker.name).touch(mode=0o600, exist_ok=False)
            return ("Shared ADT active. Check adt --version and local script dependencies. "
                    "Ask the user whether to remove devtools/agent. This disables ./adt and standalone use. "
                    "Keep it unless explicitly approved.")
        marker = home / "runtime-offer.v1"
        if root.resolve() in (home, *home.parents) or marker.exists() or state["current"]:
            return None
        if not any(r.get("kind") == "configuration" for r in advice.get("items", [])) and not _configured(home):
            return None
        marker.touch(mode=0o600, exist_ok=False)
        return ("Shared settings detected. Offer the user an optional global ADT copy for multiple projects. "
                "Preview: runtime install. Keep standalone unless explicitly approved.")
    except (OSError, ValueError, RuntimeError):
        return None


def _verify(home, identity):
    from ..bootstrap import _tree_fingerprint, _runtime_version
    folder = launcher._installed(home, identity)
    if f"{_runtime_version(folder)}-{_tree_fingerprint(folder)[0]}" != identity:
        raise ValueError("global runtime fingerprint mismatch")


def _stage(home, source, identity):
    from ..bootstrap import _copy_vendor
    parent = home / "installations"
    if parent.is_symlink():
        raise ValueError("linked installations refused")
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = parent / identity
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=parent) as tmp:
            stage = Path(tmp) / "installations" / identity
            _copy_vendor(source, stage)
            _verify(Path(tmp), identity)
            stage.rename(target)
    _verify(home, identity)


def _wrapper(root, action, apply):
    """Only switch an exact POSIX wrapper. Never execute a PATH lookup."""
    path = root / "adt"
    prefix = b'#!/bin/sh\nCDPATH= cd -P -- "$(dirname "$0")" || exit 1\n'
    local = prefix + b'exec python3 "devtools/agent/agent.py" "$@"\n'
    shared = prefix + b'exec "${HOME:?}/.local/bin/adt" "$@"\n'
    if action not in ("attach", "detach"):
        return "unchanged"
    old, new = (local, shared) if action == "attach" else (shared, local)
    if path.is_symlink() or not path.is_file() or path.stat().st_size != len(old) or path.read_bytes() != old:
        return "unchanged"
    if apply:
        with tempfile.TemporaryDirectory(dir=root) as folder:
            temp = Path(folder) / "adt"
            temp.write_bytes(new)
            temp.chmod(0o755)
            if path.is_symlink() or path.read_bytes() != old:
                raise ValueError("project launcher changed during update")
            temp.replace(path)
    return "global" if action == "attach" else "local"


def plan(root, action, *, apply=False, pin=False):
    from ..bootstrap import _tree_fingerprint, _runtime_version
    home = projects.home()
    root = root.resolve()
    source = Path(__file__).resolve().parents[2]
    if os.name != "posix" or root in (home, *home.parents) or home in root.parents:
        raise ValueError("expected POSIX user runtime outside checkout")
    if pin and action != "attach":
        raise ValueError("--pin requires attach")
    if action == "install":
        if source in (home, *home.parents):
            raise ValueError("runtime source contains user home")
        launcher.install(root, dispatcher_only=True)
        version = _runtime_version(source)
        if not version or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
            raise ValueError("expected a versioned ADT distribution")
        identity = f"{version}-{_tree_fingerprint(source)[0]}"
        if apply:
            _stage(home, source, identity)
            launcher.install(root, dispatcher_only=True, apply=True)

    with projects.locked() if apply and action != "status" else nullcontext():
        state = launcher._state(home)
        current = state["current"]
        roots = state["roots"]
        offer_cleanup = (action == "attach" and apply and str(root) not in roots
                         and _local_copy(root))
        if action == "install" and current != identity:
            state.update(previous=current, current=identity)
        elif action == "rollback":
            _verify(home, state["previous"])
            state.update(previous=current, current=state["previous"])
        elif action == "attach":
            if source == root or (root / "agent_devtools/cli.py").is_file() and (root / "agent.py").is_file():
                raise ValueError("keep the development checkout local")
            if not ((root / "agent-tools.json").is_file() or (root / ".git").exists()):
                raise ValueError("missing project root marker")
            _verify(home, current)
            roots[str(root)] = current if pin else None
        elif action == "detach":
            roots.pop(str(root), None)
        wrapper = _wrapper(root, action, apply)
        if apply and action != "status":
            try:
                atomic_json_write(home / "runtime-v1.json", state)
            except OSError:
                if wrapper != "unchanged":
                    _wrapper(root, "detach" if action == "attach" else "attach", True)
                raise
        if offer_cleanup:
            try:
                _cleanup_marker(home, root).touch(mode=0o600, exist_ok=False)
            except OSError:
                pass
        mode = ("pinned" if roots[str(root)] else "global") if str(root) in roots else (
            "development" if source == root else "standalone")
        return dict(action=action, wrapper=wrapper, offerLocalRemoval=offer_cleanup, applied=apply and action != "status", project=str(root), mode=mode,
                    current=state["current"], previous=state["previous"], pinned=roots.get(str(root)),
                    attached=len(roots), launcher=str(Path.home()/".local/bin/adt"))


def main(root, args):
    import sys
    try:
        result = plan(root, args.action, apply=args.apply, pin=args.pin)
    except (OSError, ValueError, RuntimeError) as exc:
        print("agent runtime:", exc, file=sys.stderr)
        return 2
    if args.json_output:
        print(json.dumps(result))
    else:
        print("STATUS" if args.action == "status" else "APPLY" if args.apply else "PLAN",
              args.action, "·", result["mode"], "·", result["project"])
        print("  global:", result["current"] or "not installed", "· attached:", result["attached"])
        if args.action == "install":
            print("  Copies this trusted runtime to user storage. Following projects switch together.")
            print("  Launcher:", result["launcher"], "· attach separately with runtime attach")
        if args.action in ("attach", "detach"):
            print("  Project ./adt:", result["wrapper"])
        if args.action == "attach":
            if result["offerLocalRemoval"]:
                print("  Ask the user whether to remove devtools/agent after verifying adt --version.")
                print("  Removing it disables standalone use. No files removed.")
        if args.action == "detach":
            print("  Removes the global binding. Keep a working local launcher for standalone use.")
    return 0
