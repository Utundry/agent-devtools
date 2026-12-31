"""Installable standalone dispatcher. Keep the executable path free of project imports."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
import sys


def _entry(root, rel):
    if rel not in ("agent.py", "devtools/agent/agent.py"):
        raise ValueError("untrusted runtime location")
    path = root / rel
    for candidate in (path, path.parent / "agent_devtools/cli.py"):
        if not candidate.is_file() or candidate.resolve() != candidate:
            raise ValueError("missing or linked runtime refused")
    return rel


def _registry(path):
    if path.is_symlink():
        raise ValueError("linked trust file refused")
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("roots"), dict):
        raise ValueError("invalid launcher trust file")
    return data["roots"]


def _state(home):
    path = home / "runtime-v1.json"
    if path.is_symlink():
        raise ValueError("linked runtime registry refused")
    if not path.exists():
        return dict(version=1, current=None, previous=None, roots={})
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or set(data) != {"version", "current", "previous", "roots"}
            or data["version"] != 1 or not isinstance(data["roots"], dict)):
        raise ValueError("invalid runtime registry")
    for value in (data["current"], data["previous"], *data["roots"].values()):
        if value is not None and (not isinstance(value, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+-[a-f0-9]{64}", value)):
            raise ValueError("invalid runtime identity")
    return data


def _installed(home, identity):
    if not identity:
        raise ValueError("no global runtime installed")
    folder = home / "installations" / identity
    _entry(folder, "agent.py")
    return folder


def _dispatch(trust_path):
    current = Path.cwd().resolve()
    root = next((p for p in (current, *current.parents)
                 if any(os.path.lexists(p / name) for name in ("agent-tools.json", ".git"))), None)
    if root is None:
        raise ValueError("no project root found")
    home = Path(trust_path).parent
    state = _state(home)
    # A legacy checkout cannot know the attach command. Only run this fixed
    # management operation from the user installation before enrollment.
    enroll = (state["current"] and sys.argv[1:3] == ["runtime", "attach"]
              and set(sys.argv[3:]) <= {"--pin", "--apply", "--json"})
    if str(root) in state["roots"] or enroll:
        runtime = _installed(home, state["roots"].get(str(root)) or state["current"])
        os.chdir(root)
        os.environ["AGENT_DEVTOOLS_HOME"] = str(home)
        os.environ["AGENT_DEVTOOLS_DISABLE_RUNTIME_FRESHNESS"] = "1"
        os.execv(sys.executable, [sys.executable, "-E", "-s", str(runtime / "agent.py"), *sys.argv[1:]])
    trusted = _registry(Path(trust_path)).get(str(root))
    if not trusted:
        raise ValueError("untrusted project or changed runtime location, use a trusted local launcher")
    _entry(root, trusted)
    os.chdir(root)
    os.execv(sys.executable, [sys.executable, str(root / trusted), *sys.argv[1:]])


def install(root, *, apply=False, dispatcher_only=False):
    from .. import projects
    from .io import atomic_json_write

    if os.name != "posix":
        raise ValueError("global launcher requires POSIX, use the local adt.cmd on Windows")
    target = Path.home() / ".local/bin/adt"
    trust = projects.home() / "trusted-launchers.json"
    root = root.resolve()
    if root in trust.parents or root in target.resolve().parents:
        raise ValueError("user launcher and trust file must be outside the project")
    if not ((root / "agent-tools.json").is_file() or (root / ".git").exists()):
        raise ValueError("missing project root marker")
    runtime = Path(__file__).resolve().parents[2]
    entry = None if dispatcher_only else _entry(root, (runtime / "agent.py").relative_to(root).as_posix())
    if any(c.isspace() for c in sys.executable):
        raise ValueError("interpreter path contains whitespace")
    source = Path(__file__).read_text(encoding="utf-8")
    content = (f"#!{sys.executable} -I\n" + source + f"\nrun({str(trust)!r})\n").encode()
    if target.is_symlink() or (target.exists() and
            (not target.is_file() or target.read_bytes() != content or not os.access(target, os.X_OK))):
        raise ValueError("existing ~/.local/bin/adt differs, left untouched")
    if apply:
        with projects.locked():
            roots = _registry(trust)
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    stream.write(content)
                target.chmod(0o700)
            if entry and roots.get(str(root)) != entry:
                roots[str(root)] = entry
                atomic_json_write(trust, {"version": 1, "roots": roots})
    if dispatcher_only:
        return str(target)
    return f"{target} -> trust {root} ({entry})"


def run(trust_path):
    try:
        _dispatch(trust_path)
    except (OSError, ValueError) as error:
        print("adt:", error, file=sys.stderr)
        raise SystemExit(2)
