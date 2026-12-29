"""Unified read-only inventory with opt-in project source discovery.

Canonical Markdown remains editable by native tools; JSON owner writes remain
managed. Locators are sidecar data, not revision content.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from agent_devtools.core.config_view import config_text
from pathlib import Path
from typing import Any, Iterable

from .knowledge_markdown import read_markdown

MAX_SOURCES = 2048


@dataclass(frozen=True)
class KnowledgeInventory:
    records: tuple[dict[str, Any], ...]
    sources: dict[str, dict[str, Any]]
    sections: dict[str, tuple[Any, ...]]
    diagnostics: tuple[dict[str, Any], ...]
    validation: dict[str, Any]


def read_inventory(root: Path, markdown_paths: Iterable[str] = (), *,
                   defaults_by_path: dict[str, dict[str, Any]] | None = None) -> KnowledgeInventory:
    """Produce a fresh candidate inventory. Use validation.ok before authority.

    Cross-format relations use exactly the existing Knowledge Core validators.
    Locator fields are sidecar data, never injected into the revision payload.
    """
    from .knowledge import (KNOWLEDGE_FORMAT, KNOWLEDGE_VERSION, KnowledgeError,
                            load_record_entries, validate_record, validate_records)
    from .projection_delta import fingerprint
    from .task_history import valid_id

    if isinstance(markdown_paths, str):
        raise ValueError('markdown_paths must be an iterable of paths, not a string')
    paths: set[str] = set()
    for i, path in enumerate(markdown_paths):
        if i >= MAX_SOURCES:
            raise ValueError('too many Markdown sources')
        if not isinstance(path, str):
            raise ValueError('Markdown path must be a string')
        paths.add(path)
    defaults_by_path = {} if defaults_by_path is None else defaults_by_path
    if not isinstance(defaults_by_path, dict) or set(defaults_by_path) - paths:
        raise ValueError('defaults must refer to explicitly selected Markdown sources')

    root = root.resolve()
    candidates: list[tuple[dict[str, Any], dict[str, Any]]] = []
    sections = {}
    diagnostics: list[dict[str, Any]] = []
    try:
        for path, record in load_record_entries(root):
            candidates.append((record, {'kind': 'json', 'relativePath': path.relative_to(root).as_posix()}))
    except (KnowledgeError, OSError, ValueError, TypeError) as exc:
        # Preserve strict legacy JSON failure. Other valid Markdown remains
        # inspectable, but this inventory cannot be authoritative.
        diagnostics.append({'code': 'legacy-json-invalid', 'severity': 'error', 'message': str(exc)})

    for path in sorted(paths):
        parsed = read_markdown(root, path, defaults=defaults_by_path.get(path))
        diagnostics.extend(parsed.diagnostics)
        sections[path] = parsed.sections
        for item in parsed.knowledge:
            sec = item.section
            payload = {**item.metadata, 'format': KNOWLEDGE_FORMAT,
                       'formatVersion': KNOWLEDGE_VERSION, 'statement': item.statement}
            try:
                if not valid_id(payload.get('id')):
                    raise ValueError('invalid knowledge ID for exact context references')
                # Explicit scope is not a statement of exhaustive applicability.
                if payload.get('scope'):
                    payload['scopeProvenance'] = {'origin': 'explicit', 'coverage': 'unconfirmed'}
                record = validate_record(payload)
                fingerprint(record)  # Reject values that cannot form a revision.
            except (KnowledgeError, ValueError, TypeError, RecursionError, UnicodeError) as exc:
                diagnostics.append({'code': 'invalid-knowledge', 'severity': 'error',
                                    'path': path, 'line': sec.start_line, 'message': str(exc)})
                continue
            locator = {'kind': 'markdown', 'relativePath': path, 'heading': sec.title,
                       'startLine': sec.start_line, 'endLine': sec.end_line,
                       'anchor': sec.anchor, 'sourceSha256': parsed.source_sha256}
            if item.ancestor_ids:
                locator['ancestorIds'] = list(item.ancestor_ids)
            candidates.append((record, locator))

    by_id: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
    for record, locator in candidates:
        by_id.setdefault(record['id'], []).append((record, locator))
    records = []
    sources = {}
    for ident, items in sorted(by_id.items()):
        if len(items) != 1:
            diagnostics.append({'code': 'duplicate-knowledge-id', 'severity': 'error',
                                'id': ident, 'sources': [loc for _, loc in items],
                                'message': 'identity has multiple canonical sources; none selected'})
            continue
        record, locator = items[0]
        try:
            revision = fingerprint(record)
        except (ValueError, TypeError, UnicodeError) as exc:
            diagnostics.append({'code': 'invalid-revision', 'severity': 'error', 'id': ident,
                                'source': locator, 'message': str(exc)})
            continue
        records.append(record)
        # Some legacy JSON IDs predate the exact-reference grammar; do not
        # silently rewrite them or advertise an unresolvable reference.
        sources[ident] = {**locator, 'revision': revision,
                          'reference': f'knowledge:{ident}@{revision}' if valid_id(ident) else None}

    try:
        validation = validate_records(records)
    except (KnowledgeError, RecursionError, ValueError, TypeError) as exc:
        diagnostics.append({'code': 'validation-unavailable', 'severity': 'error', 'message': str(exc)})
        validation = {'format': 'agent-devtools-knowledge-validation', 'formatVersion': 2,
                      'records': len(records), 'ok': False}
    validation = {**validation, 'sourceDiagnostics': diagnostics,
                  'ok': validation['ok'] and not any(d['severity'] == 'error' for d in diagnostics)}
    return KnowledgeInventory(tuple(records), sources, sections, tuple(diagnostics), validation)


# Only begin shares a read-only view. Never reuse it during validation or writes.
_begin_view = ContextVar("begin_knowledge_view", default=None)


@contextmanager
def begin_inventory_view():
    token = _begin_view.set({})
    try:
        yield
    finally:
        _begin_view.reset(token)


def project_inventory(root: Path, *, audit_registration: bool = False) -> KnowledgeInventory | None:
    view = _begin_view.get()
    if view is None or audit_registration:
        return _project_inventory(root, audit_registration=audit_registration)
    key = root.resolve()
    if key not in view:
        view[key] = _project_inventory(key)
    return view[key]


def _project_inventory(root: Path, *, audit_registration: bool = False) -> KnowledgeInventory | None:
    """Opt-in project source policy; use existing context exclusions and limits.

    Only registration audits scan legacy workspaces. Literal missing sources fail explicitly;
    wildcard patterns may legitimately match no documents yet.
    """
    import json
    from dataclasses import replace
    from pathlib import PurePosixPath
    from agent_devtools.context.config import load_context_config, ContextConfigError
    from agent_devtools.core.files import iter_paths
    from agent_devtools.core.pathmatch import matches_any
    from .knowledge import KnowledgeError

    root = root.resolve()
    config_path = root / 'agent-tools.json'
    has_config = config_path.is_file()
    if not has_config and not audit_registration:
        return None
    try:
        raw = json.loads(config_text(config_path, encoding='utf-8')) if has_config else {}
        sources = raw.get('knowledgeSources', {}) if isinstance(raw, dict) else {}
        if not isinstance(sources, dict):
            raise ValueError('knowledgeSources must be an object')
        configured = 'markdown' in sources
        if not configured and not audit_registration:
            return None
        settings = sources.get('markdown', {})
        if not isinstance(settings, dict) or set(settings) - {'include'}:
            raise ValueError('knowledgeSources.markdown requires an object with include')
        patterns = settings.get('include', [])
        if not isinstance(patterns, list) or len(patterns) > MAX_SOURCES:
            raise ValueError('markdown.include must be a bounded array of paths/globs')
        for pattern in patterns:
            if (not isinstance(pattern, str) or not pattern or '\\' in pattern or ':' in pattern
                    or PurePosixPath(pattern).is_absolute() or '..' in PurePosixPath(pattern).parts
                    or PurePosixPath(pattern).as_posix() != pattern or not pattern.lower().endswith('.md')):
                raise ValueError('markdown.include requires project-relative POSIX .md paths/globs')
        config = load_context_config(root)
    except (OSError, ValueError, UnicodeError, ContextConfigError) as exc:
        raise KnowledgeError(f'invalid knowledge source policy: {exc}') from exc
    exclusions = (*config.exclude, '.agent-knowledge/**', '.agent-updates/**', 'devtools/agent/**')
    paths: set[str] = set()
    diagnostics = []
    def add(path: str, *, explicit: bool = False) -> None:
        target = root / path
        parents = [PurePosixPath(path), *PurePosixPath(path).parents]
        if any(matches_any(p.as_posix(), exclusions) for p in parents if p.as_posix() != '.'):
            if explicit:
                diagnostics.append({'code': 'source-excluded', 'severity': 'error', 'path': path,
                                    'message': 'explicit canonical source conflicts with project exclusions'})
            return
        if len(paths) >= MAX_SOURCES and path not in paths:
            raise KnowledgeError('too many Markdown sources; narrow knowledgeSources.markdown.include')
        if not any((root / p).is_symlink() for p in parents) and target.is_file() and target.stat().st_size > config.max_file_bytes:
            diagnostics.append({'code': 'source-too-large', 'severity': 'error', 'path': path,
                                'message': 'source exceeds context.maxFileBytes'})
            return
        paths.add(path)
    try:
        # iter_paths accepts fixed glob prefixes; reject traversal through a
        # symlink even when the symlink is an intermediate prefix component.
        for pattern in patterns:
            prefix = root
            for part in PurePosixPath(pattern).parts:
                if any(ch in part for ch in '*?['):
                    break
                prefix /= part
                if prefix.is_symlink():
                    raise KnowledgeError(f'Markdown source prefix is a symlink: {pattern}')
            if not any(ch in pattern for ch in '*?['):
                add(pattern, explicit=True)
        for path in iter_paths(root, patterns, exclude=exclusions):
            if path.suffix.lower() == '.md':
                add(path.relative_to(root).as_posix())
    except OSError as exc:
        raise KnowledgeError(f'Markdown source discovery failed: {exc}') from exc
    if audit_registration:
        # Discovery never imports documents or changes retrieval authority.
        from agent_devtools.check.changes import git_changed_files
        from itertools import chain, islice
        changed = git_changed_files(root) if (root / '.git').exists() else None
        candidates = _registration_candidates(root, exclusions)
        # Keep the entire begin window first, then prioritize edits over older docs.
        edits = (root / f for f in sorted(changed or ()) if f.lower().endswith('.md'))
        ordered = chain(islice(candidates, ENTRY_WINDOW), edits, candidates)
        seen = set(paths)
        checked = 0
        for target in ordered:
            path = target.relative_to(root).as_posix()
            if path in seen:
                continue
            seen.add(path)
            rel = PurePosixPath(path)
            if rel.suffix.lower() != '.md' or any(
                    matches_any(p.as_posix(), exclusions) for p in (rel, *rel.parents)
                    if p.as_posix() != '.'):
                continue
            if '..' in rel.parts or any((root / p).is_symlink() for p in (rel, *rel.parents)):
                continue
            try:
                if not target.is_file() or target.stat().st_size > config.max_file_bytes:
                    continue
            except OSError as exc:
                raise KnowledgeError(f'Markdown registration audit failed: {path}: {exc}') from exc
            checked += 1
            if checked > MAX_SOURCES:
                diagnostics.append({'code': 'registration-limit', 'severity': 'warning',
                                    'message': 'Partial Markdown audit. Register document globs or exclude unrelated paths.'})
                break
            parsed = read_markdown(root, path)
            if parsed.has_marker:
                diagnostics.append({'code': 'unregistered-markdown', 'severity': 'error',
                                    'path': path, 'message': 'Add this document to knowledgeSources.markdown.include '
                                    'or fence illustrative markers, then run knowledge validate.'})
    if not configured and not diagnostics:
        return None
    inv = read_inventory(root, sorted(paths))
    if diagnostics:
        all_diagnostics = (*inv.diagnostics, *diagnostics)
        inv = replace(inv, diagnostics=all_diagnostics,
                      validation={**inv.validation, 'ok': inv.validation['ok'] and
                                  not any(d['severity'] == 'error' for d in diagnostics), 'sourceDiagnostics': list(all_diagnostics)})
    return inv


def require_project_inventory(root: Path, *, allow_conflicts: bool = False) -> KnowledgeInventory | None:
    from .knowledge import KnowledgeError
    inv = project_inventory(root)
    if inv is not None and not inv.validation['ok'] and not (
            allow_conflicts and inv.validation.get('conflicts')
            and not any(inv.validation.get(k) for k in ('danglingSupersedes', 'invalidSupersedes', 'supersessionCycles'))
            and not any(d['severity'] == 'error' for d in inv.diagnostics)):
        errors = [f"{d.get('path', d.get('id', 'knowledge'))}: {d['message']}"
                  for d in inv.diagnostics if d['severity'] == 'error']
        raise KnowledgeError('unified knowledge invalid; run knowledge validate; ' +
                             ('; '.join(errors[:4]) or 'conflict or invalid supersession'))
    return inv


def project_records(root: Path) -> list[dict[str, Any]]:
    from .knowledge import load_records
    inv = require_project_inventory(root)
    return list(inv.records) if inv is not None else load_records(root)


def preservation_sources(root: Path) -> dict[str, str] | None:
    """Canonical source closure for opted-in hybrid handoffs, not a new store."""
    from agent_devtools.core.hashing import sha256_file
    from agent_devtools.workspace_snapshot import _excluded, _project_preserve_exclude
    from .knowledge import KnowledgeError

    root = root.resolve()
    config_path = root / 'agent-tools.json'
    before = sha256_file(config_path) if config_path.is_file() else None
    inv = require_project_inventory(root)
    if inv is None:
        return None
    if before != sha256_file(config_path):
        raise KnowledgeError('knowledge source policy changed during handoff inventory; retry')
    exclude = _project_preserve_exclude(root)
    # A literal configured document must survive even if still unmarked;
    # otherwise the restored policy would report a missing declared source.
    import json
    config = json.loads(config_text(config_path, encoding='utf-8'))
    if not isinstance(config.get('knowledgeSources'), dict) or not isinstance(config['knowledgeSources'].get('markdown'), dict):
        raise KnowledgeError('knowledge source policy changed during handoff inventory; retry')
    literals = {p for p in config['knowledgeSources']['markdown'].get('include', [])
                if not any(ch in p for ch in '*?[')}
    paths = {'agent-tools.json', *literals, *(loc['relativePath'] for loc in inv.sources.values())}
    result = {}
    for rel in sorted(paths):
        p = root / rel
        if (_excluded(rel, exclude) or any(x.is_symlink() for x in (p, *p.parents) if x != root and root in x.parents)
                or not p.is_file()):
            raise KnowledgeError(f'canonical source excluded or unavailable for handoff: {rel}')
        result[rel] = sha256_file(p)
    if result['agent-tools.json'] != before:
        raise KnowledgeError('knowledge source policy changed during handoff inventory; retry')
    for loc in inv.sources.values():
        if loc['kind'] == 'markdown' and result[loc['relativePath']] != loc['sourceSha256']:
            raise KnowledgeError('canonical Markdown changed during handoff inventory; retry')
    return result


ENTRY_WINDOW = 64


def _registration_candidates(root: Path, excluded: tuple[str, ...]) -> Iterable[Path]:
    from agent_devtools.core.files import iter_paths
    yield root / 'README.md'
    yield from root.glob('README*.md')
    if not (root / 'docs').is_symlink():
        yield from iter_paths(root, ('docs/**/*.md',), exclude=excluded)


def registration_hints(root: Path, inventory: KnowledgeInventory | None) -> list[str]:
    """Bounded advisory discovery only. Never include a document in the inventory."""
    from itertools import islice
    from agent_devtools.context.config import load_context_config, ContextConfigError
    from agent_devtools.core.pathmatch import matches_any

    try:
        config = load_context_config(root)
        excluded = (*config.exclude, '.agent-knowledge/**', '.agent-updates/**', 'devtools/agent/**')
        registered = inventory.sections if inventory else {}
        candidates = _registration_candidates(root, excluded)
        found = []
        seen = set()
        remaining = 2 * 1024 * 1024
        for path in islice(candidates, ENTRY_WINDOW):
            rel = path.relative_to(root).as_posix()
            relative = path.relative_to(root)
            if rel in registered or rel in seen or path.is_symlink() or any(
                    matches_any(part.as_posix(), excluded) for part in (relative, *relative.parents)
                    if part.as_posix() != '.'):
                continue
            seen.add(rel)
            if not path.is_file():
                continue
            size = path.stat().st_size
            if size > min(config.max_file_bytes, remaining):
                continue
            remaining -= size
            if read_markdown(root, rel).has_marker:
                found.append(rel)
                if len(found) == 3:
                    break
        return found
    except (OSError, ContextConfigError, ValueError):
        return []
