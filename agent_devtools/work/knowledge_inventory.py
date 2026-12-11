"""Unified read-only inventory pilot; legacy JSON owner writes remain unchanged.

Callers must supply authorized Markdown paths. No automatic discovery, cache,
CLI or workflow changes are introduced by this module.
"""
from __future__ import annotations

from dataclasses import dataclass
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
                       'anchor': sec.anchor}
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
