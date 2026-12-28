"""Bounded bootstrap observations and validation of agent-reviewed contracts."""
import json
import os
import shutil
from pathlib import Path

from .instructions import AGENT_JUDGMENT
from .check.config import load_check_config
from .check.policy import load_policy
from .check.contracts import missing_required

SKIP = {"vendor", "node_modules", "dist", "build", "devtools", "coverage", "__pycache__"}
PRESETS = {"php-vue-vite", "php-phpunit", "vue-vite"}
SCOPE_REVIEW = AGENT_JUDGMENT + " " + (
    "Inspect manifest locations and project usage to determine the verification scope. "
    "Distinguish production components from examples and auxiliary projects. "
    "Choose --preset only if it covers that scope. Report gaps and ask only about material ambiguity."
)
REVIEW = AGENT_JUDGMENT + " " + (
    "Determine scope from actual usage. Inspect manifests, scripts, test entry points and build configuration. "
    "Treat preset commands and paths as proposals. Verify working directories, dependencies, "
    "inputs, outputs, adapters and policy coverage against actual project usage. "
    "Prepare agent-tools.json and agent-check.policy.json in a separate directory using the "
    "preset as a template. Preserve mandatory suites and project decisions. Report gaps, ask "
    "only about materially different choices. Retry with --reviewed-config DIR. "
    "After authorized installation run native checks and report observed results."
)


def inventory(root):
    found = {"php": [], "node": []}
    for count, (base, dirs, names) in enumerate(os.walk(root)):
        if count >= 512:
            found["truncated"] = True
            break
        folder = Path(base)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP
                         and len(folder.relative_to(root).parts) < 3)
        for kind, name in (("php", "composer.json"), ("node", "package.json")):
            path = folder / name
            if name in names and not path.is_symlink() and path.is_file():
                found[kind].append(folder)
    return found


def evidence(root):
    roots = inventory(root)
    rows = []
    for kind, manifest in (("php", "composer.json"), ("node", "package.json")):
        for folder in roots[kind]:
            path = folder / manifest
            row = dict(manifest=path.relative_to(root).as_posix(), cwd=folder.relative_to(root).as_posix())
            rows.append(row)
            try:
                if path.stat().st_size > 1024 * 1024:
                    raise ValueError
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError
                # Script bodies may contain credentials. Expose only their names.
                scripts = data.get("scripts")
                row["scripts"] = sorted(scripts) if isinstance(scripts, dict) else []
                row["dependencies"] = sorted({name for key in ("require", "require-dev", "dependencies", "devDependencies")
                                              if isinstance(data.get(key), dict) for name in data[key]})
                paths = []
                for directory in (folder, folder / "test", folder / "tests"):
                    if not directory.is_dir() or directory.is_symlink():
                        continue
                    for item in directory.iterdir():
                        if item.is_symlink() or not item.is_file() or item.name.startswith("."):
                            continue
                        if directory == folder:
                            if ".config." not in item.name and item.suffix not in (".html", ".xml"):
                                continue
                        elif item.suffix not in (".php", ".ts", ".js", ".mjs", ".py", ".sh", ".tsx"):
                            continue
                        paths.append(item.relative_to(root).as_posix())
                row["files"] = sorted(paths)[:24]
                row["omittedFiles"] = max(0, len(paths) - 24)
            except (OSError, ValueError):
                row["diagnostic"] = "Incomplete manifest or file inventory"
    return {"components": rows, "truncated": bool(roots.get("truncated"))}


def reviewed(directory, template, target):
    """Read only the two known files. Never execute commands in a review."""
    directory = Path(directory).resolve()
    names = ("agent-tools.json", "agent-check.policy.json")
    files = {}
    for name in names:
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Expected regular file {name}")
        files[name] = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(files[name], dict):
            raise ValueError(f"Expected JSON object in {name}")
    spec = files[names[0]].get("check")
    if not isinstance(spec, dict) or spec.get("policy") != names[1]:
        raise ValueError("Expected check.policy = agent-check.policy.json")
    config = load_check_config(directory)
    policy = load_policy(config.policy_path)
    required = set(template[names[0]]["check"]["suiteOrder"])
    if not required <= set(config.suite_order) <= config.commands.keys() or not required <= policy.suites.keys():
        raise ValueError("Missing mandatory suite, command or policy")
    for profile, original in template[names[1]]["profiles"].items():
        if profile not in policy.profiles or not set(original["suites"]) <= set(policy.profiles[profile].suites):
            raise ValueError(f"Missing mandatory coverage in {profile}")
    checks = []
    for suite in config.suite_order:
        cmd = config.commands[suite]
        if not cmd.inputs or not cmd.argv[0].strip():
            raise ValueError(f"Missing inputs or executable for {suite}")
        if cmd.cwd and not (target / cmd.cwd).resolve().is_relative_to(target):
            raise ValueError(f"Invalid cwd for {suite}")
        expected = template[names[0]]["check"]["commands"].get(suite, {}).get("outputs", {})
        if any(expected.get(key) and not getattr(cmd.outputs, key) for key in ("required", "capture")):
            raise ValueError(f"Missing mandatory outputs for {suite}")
        missing = missing_required(target, cmd.requires)
        cwd = target / (cmd.cwd or ".")
        if not cwd.is_dir():
            missing.append("cwd")
        executable = cmd.argv[0]
        if "{" not in executable:
            if "/" in executable or "\\" in executable:
                available = (cwd / executable).is_file()
            else:
                available = shutil.which(executable) is not None
            if not available:
                missing.append("executable")
        checks.append(dict(suite=suite, cwd=cmd.cwd or ".", missing=missing,
                           status="missing-dependency" if missing else "reviewed", executed=False))
    return files, checks
