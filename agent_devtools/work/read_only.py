"""Conservative project boundary for explicit read-only closeout."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import subprocess


def _git_paths(root, digest):
    raw = subprocess.check_output(
        ["git", "--no-optional-locks", "status", "--porcelain=v2", "--branch", "-z",
         "--no-renames", "--untracked-files=all", "--ignore-submodules=none"],
        cwd=root, stderr=subprocess.DEVNULL, timeout=10)
    if not raw.startswith(b"# branch.oid ") or b"(initial)" in raw.split(b"\0", 1)[0]:
        raise ValueError("unborn Git baseline")
    for record in raw.split(b"\0"):
        if not record:
            continue
        if record.startswith(b"# "):
            if record.startswith((b"# branch.oid ", b"# branch.head ")):
                digest.update(record + b"\0")
            continue
        if record.startswith(b"? "):
            name = record[2:]
            if name.startswith((b".agent-work/", b".agent-cache/")):
                continue
        elif record.startswith(b"1 "):
            fields = record.split(b" ", 8)
            if len(fields) != 9 or fields[2] != b"N...":
                raise ValueError("unsupported Git entry")
            name = fields[-1]
        else:
            raise ValueError("unmerged or unsupported Git status")
        digest.update(record + b"\0")  # includes the staged object and file modes
        yield root / os.fsdecode(name)


def _tree_paths(root):
    def fail(error):
        raise error
    for parent, dirs, files in os.walk(root, onerror=fail):
        directory = Path(parent)
        if ".git" in files or ".git" in dirs:
            raise ValueError("nested Git repository")
        if directory == root:
            dirs[:] = [d for d in dirs if d not in (".agent-work", ".agent-cache")]
        for name in sorted(dirs):
            if (directory / name).is_symlink():
                raise ValueError("directory symlink")
        dirs.sort()
        for name in sorted(files):
            yield directory / name


def project_boundary(root: Path) -> str | None:
    """No file names or contents persisted. Fail closed on oversized or uncertain inputs."""
    git = (root / ".git").exists()
    digest = hashlib.sha256(b"git" if git else b"tree")
    remaining = 256 * 1024 * 1024
    try:
        paths = _git_paths(root, digest) if git else _tree_paths(root)
        for index, path in enumerate(paths):
            if index >= 50000:
                return None
            digest.update(os.fsencode(path.relative_to(root)) + b"\0")
            try:
                before = path.lstat()
            except FileNotFoundError:
                if not git:
                    return None
                digest.update(b"deleted\0")
                continue
            remaining -= before.st_size
            if remaining < 0 or not stat.S_ISREG(before.st_mode):
                return None
            digest.update(str(before.st_mode).encode() + b"\0")
            with path.open("rb") as stream:
                content = hashlib.sha256()
                for block in iter(lambda: stream.read(131072), b""):
                    content.update(block)
            after = path.lstat()
            if (before.st_mtime_ns, before.st_size, before.st_ino) != (after.st_mtime_ns, after.st_size, after.st_ino):
                return None
            digest.update(content.digest())
        return digest.hexdigest()
    except (ValueError, OSError, subprocess.SubprocessError):
        return None
