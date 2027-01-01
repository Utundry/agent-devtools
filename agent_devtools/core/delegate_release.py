"""Explicit foreground adapter for this repository's native release builder."""
import json
from pathlib import Path
import re
import subprocess
import sys
import uuid

from .configuration import require_locks
from .workspace import default_work_root


def _git(root, *args):
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True,
                          timeout=30, check=True).stdout.strip()


def release(root, args):
    from ..delegate import busy
    require_locks(root)
    script = root / "scripts/update_release.py"
    if (not script.is_file() or script.resolve() != script or not (root / "agent_devtools/cli.py").is_file()
            or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.version)):
        raise ValueError("expected an ADT source checkout and X.Y.Z version")
    if _git(root, "branch", "--show-current") != "main":
        raise ValueError("release requires the main worktree")
    head = _git(root, "rev-parse", "HEAD")
    urls = _git(root, "remote", "get-url", "--push", "--all", "origin").splitlines()
    if len(urls) != 1 or urls[0].removesuffix(".git") not in (
            "https://github.com/Utundry/agent-devtools", "git@github.com:Utundry/agent-devtools"):
        raise ValueError("expected the canonical ADT origin")
    plan = dict(status="plan", version=args.version, source=head, branch="main",
                target="Utundry/agent-devtools", tag="v" + args.version)
    if not args.publish:
        return plan
    if args.approved_head != head:
        raise ValueError("publication requires explicit user approval and --approved-head matching HEAD")
    if busy(root) or (default_work_root(root) / "active.json").exists():
        raise ValueError("finish active checks before release")
    if _git(root, "status", "--porcelain", "--", "scripts", "agent_devtools", "agent.py"):
        raise ValueError("commit builder and runtime changes before publication")
    directory = default_work_root(root) / "delegate" / uuid.uuid4().hex
    if directory.resolve() != directory:
        raise ValueError("linked release directory")
    directory.mkdir(mode=0o700, parents=True)
    evidence = directory / "result.json"
    with (directory / "builder.log").open("xb") as log:
        proc = subprocess.run([sys.executable, str(script), "--version", args.version, "--publish",
                               "--result-file", str(evidence), "--suppress-report"],
                              cwd=root, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    # A transport failure may happen after push. Never retry a publication automatically.
    result = dict(plan, status="unconfirmed", evidence=str(directory))
    if proc.returncode:
        return result
    try:
        native = json.loads(evidence.read_bytes())
        tag = "refs/tags/" + plan["tag"]
        lines = _git(root, "ls-remote", urls[0], "refs/heads/main", tag, tag + "^{}").splitlines()
        refs = {name: commit for commit, name in (line.split() for line in lines)}
        expected = native["head"]
        if (native["version"] == args.version and native["branch"] == "main"
                and native["status"] in ("published", "already-published")
                and expected == refs["refs/heads/main"] == refs.get(tag + "^{}", refs.get(tag))
                and _git(root, "show", expected + ":VERSION") == args.version):
            result.update(status="pass", published=expected)
            for key in ("localRuntimeRefresh", "onboardingRefresh"):
                if native.get(key):
                    result[key] = native[key]["status"]
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        pass
    return result
