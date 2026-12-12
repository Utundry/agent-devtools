"""Task-bound, typed, disposable knowledge aliases in existing usage SQLite.

The task identity and exact reference participate in the alias. An alias never
silently resolves to a new revision or a different task. No retention implied.
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path

from .context_units import parse_reference
from .projection_delta import fingerprint
from .state import load_task_state
from .task_history import valid_id

_PATTERN = re.compile(r'~K[0-9a-f]{12}\Z')
MAX_ALIASES = 512
MAX_TOTAL_ALIASES = 8192


def _alias(task: str, reference: str) -> str:
    return '~K' + fingerprint([task, reference])[:12]


def issue(root: Path, task: str, references: list[str]) -> dict[str, str]:
    from .context_projection import usage_path
    if not valid_id(task) or (load_task_state(root) or {}).get('taskId') != task:
        return {}
    path = usage_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    result = {}
    with closing(sqlite3.connect(path, timeout=2)) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('CREATE TABLE IF NOT EXISTS knowledge_short_refs (alias TEXT PRIMARY KEY, task TEXT NOT NULL, reference TEXT NOT NULL)')
        # Keep issued names reserved; other tasks cannot resolve them. Bounded
        # exhaustion falls back to full references, never recycling an alias.
        total = conn.execute('SELECT COUNT(*) FROM knowledge_short_refs').fetchone()[0]
        count = conn.execute('SELECT COUNT(*) FROM knowledge_short_refs WHERE task=?', (task,)).fetchone()[0]
        for ref in dict.fromkeys(references):
            kind, _, digest = parse_reference(ref)
            if kind != 'knowledge' or not digest:
                continue
            alias = _alias(task, ref)
            old = conn.execute('SELECT task, reference FROM knowledge_short_refs WHERE alias=?', (alias,)).fetchone()
            if old:
                if old == (task, ref):
                    result[ref] = alias
                continue  # never reassign a collision
            if count >= MAX_ALIASES or total >= MAX_TOTAL_ALIASES:
                continue
            conn.execute('INSERT INTO knowledge_short_refs VALUES (?,?,?)', (alias, task, ref))
            result[ref] = alias
            count += 1
            total += 1
    return result


def resolve(root: Path, value: str) -> str:
    if not value.startswith('~K'):
        return value
    from .context_projection import usage_path
    task = (load_task_state(root) or {}).get('taskId')
    if not _PATTERN.fullmatch(value) or not valid_id(task):
        raise ValueError('invalid knowledge alias or no current task')
    try:
        with closing(sqlite3.connect(usage_path(root).resolve().as_uri()+'?mode=ro', uri=True, timeout=2)) as conn:
            row = conn.execute('SELECT task, reference FROM knowledge_short_refs WHERE alias=?', (value,)).fetchone()
    except (OSError, sqlite3.Error) as exc:
        raise ValueError('knowledge alias unavailable; use exact reference or rebuild projection') from exc
    if not row or row[0] != task or _alias(task, row[1]) != value:
        raise ValueError('knowledge alias unavailable in current task; use exact reference')
    kind, _, digest = parse_reference(row[1])
    if kind != 'knowledge' or not digest:
        raise ValueError('invalid knowledge alias target')
    return row[1]
