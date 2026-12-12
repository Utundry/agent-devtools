from __future__ import annotations

import fnmatch
import re
from functools import lru_cache
from typing import Iterable


def strip_relative_prefix(value: str) -> str:
    """Normalize separators and remove only literal leading ./ segments."""
    value = value.replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return value


def project_relative_path(value: str) -> str:
    """Lexical project path, not a filesystem containment check.

    Callers that read files must also check resolved containment. Never turn
    an absolute path or a parent traversal into a plausible project path.
    """
    rel = strip_relative_prefix(value)
    if (not rel or rel.startswith("/") or "\x00" in rel
            or re.match(r"^[A-Za-z]:", rel) or ".." in rel.split("/")):
        raise ValueError(f"not a project-relative path: {value!r}")
    parts = [part for part in rel.split("/") if part not in {"", "."}]
    if not parts:
        raise ValueError(f"not a project-relative file: {value!r}")
    return "/".join(parts)


@lru_cache(maxsize=512)
def _recursive_pattern(pattern: str):
    parts = pattern.split("**/")
    bodies = [fnmatch.translate(part)[4:-3] for part in parts]
    return re.compile("(?:.*/)?".join(bodies), re.DOTALL)


def matches_pattern(path: str, pattern: str) -> bool:
    """Match project-relative POSIX paths with lightweight ** convenience rules.

    fnmatch already treats '/' as an ordinary character.  The explicit suffix/prefix
    handling makes common project patterns such as ``dir/**`` and ``**/name`` behave
    naturally for the directory root itself as well as descendants.
    """
    path = strip_relative_prefix(path)
    pattern = strip_relative_prefix(pattern)
    if pattern in {"", "**", "**/*"}:
        return True
    if fnmatch.fnmatchcase(path, pattern):
        return True
    if "**/" in pattern and _recursive_pattern(pattern).fullmatch(path):
        return True
    if pattern.endswith("/**"):
        prefix = pattern[:-3].rstrip("/")
        if path == prefix or path.startswith(prefix + "/"):
            return True
    if pattern.startswith("**/") and fnmatch.fnmatchcase(path, pattern[3:]):
        return True
    return False


def matches_any(path: str, patterns: Iterable[str]) -> bool:
    return any(matches_pattern(path, pattern) for pattern in patterns)
