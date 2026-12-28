"""Static source leads only. No imports, execution, or inferred coverage."""
import re
from pathlib import Path

from ..core.pathmatch import matches_any
from .knowledge_maintenance import _anchor

_TEST = re.compile(r"(?:^|[./_-])(?:tests?|specs?|scenarios?|e2e)(?:[./_-]|$)", re.I)
_CALL = re.compile(r"\b([A-Za-z_]\w{0,63}(?:\.\w{1,64}){0,2})[ \t]*\(")
_LIMIT = 128 * 1024


def _source(root, path, config):
    if not _anchor(path) or "#" in path or not _TEST.search(path) or matches_any(path, config.ignore):
        return None
    target = root / path
    if not target.suffix or target.resolve() != root.resolve() / path or not target.is_file():
        return None
    return target


def candidates(root, domain, links, config, records):
    """Prefer literal inputs matching the domain, then other linked test files."""
    paths = {}
    for record in records:
        for anchor in record.get("anchors", [])[:6]:
            parsed = _anchor(anchor)
            if parsed and _TEST.search(parsed[0]):
                paths[parsed[0]] = -1
    for link in links:
        command = config.commands[link["suite"]]
        for path in [link.get("path", ""), *command.inputs[:128]]:
            if path in paths or not _TEST.search(path) or not _anchor(path):
                continue
            words = re.split(r"[\W_]+", Path(path).stem.lower())
            paths[path] = 0 if domain in words else 1
    result = []
    for path in sorted(paths, key=paths.get)[:32]:
        if _source(root, path, config):
            result.append(path)
            if len(result) == 5:
                break
    return result


def _inspect(target):
    with target.open("rb") as stream:
        raw = stream.read(_LIMIT + 1)
    if b"\0" in raw:
        return None
    calls, assertions, seen = [], [], set()
    for number, line in enumerate(raw[:_LIMIT].decode("utf-8", "replace").splitlines(), 1):
        if line.lstrip().startswith(("#", "//", "/*", "*")):
            continue
        for match in _CALL.finditer(line):
            name = match[1]
            if name in seen or name in {"if", "for", "while", "switch", "catch", "function", "return"}:
                continue
            seen.add(name)
            group = assertions if re.search(r"(^|\.)(assert|expect)", name, re.I) else calls
            group.append({"name": name, "line": number})
    return {"calls": calls[:160], "assertions": assertions[:8],
            "truncated": len(raw) > _LIMIT or len(calls) > 160 or len(assertions) > 8}


def review(root, domains, paths):
    from ..check.config import load_check_config
    config = load_check_config(root)
    leads = []
    ordered = list(paths[:16]) or [p for d in domains for p in d.get("scenarioPaths", [])]
    for path in dict.fromkeys(ordered):
        try:
            target = _source(root, path, config)
            details = _inspect(target) if target else None
        except (OSError, RuntimeError):
            continue
        if details is None:
            continue
        suites = [s for s, cmd in config.commands.items() if matches_any(path, cmd.inputs)]
        leads.append(dict(path=path, inputOf=suites[:6], discovery="static", **details))
        if len(leads) == 8:
            break
    return {"files": leads, "executionInferred": False, "coverageInferred": False}
