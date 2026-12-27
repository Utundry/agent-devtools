"""Read-only, bounded Markdown knowledge sections (UPK pilot).

ATX headings and top-level inline JSON comments only. This is not a general
Markdown renderer. The caller supplies already-authorized source paths.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any

MAX_BYTES = 2 * 1024 * 1024
MAX_METADATA_BYTES = 16 * 1024
MAX_SECTIONS = 4096
MAX_DEPTH = 16
MAX_NODES = 4096
_HEADING = re.compile(r'^ {0,3}(#{1,6})[ \t]+(.*)$')
_FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})(.*)$')
_MARKER = re.compile(r'^ {0,3}<!--\s*knowledge\s*:')
_DEFAULT_FIELDS = {'kind', 'subject', 'scope', 'status', 'lifecycleStatus'}
_ARRAY_FIELDS = {'references', 'scope', 'supersedes', 'sourceRefs', 'evidenceRefs', 'anchors'}
_STRING_FIELDS = {'id', 'kind', 'subject', 'status', 'lifecycleStatus', 'confidence',
                  'url', 'title', 'accessedAtUtc'}
_METADATA_FIELDS = _STRING_FIELDS | _ARRAY_FIELDS | {'compactKnowledge', 'claims', 'cue'}


@dataclass(frozen=True)
class Section:
    title: str
    level: int
    start_line: int
    end_line: int
    anchor: str | None


@dataclass(frozen=True)
class ParsedKnowledge:
    section: Section
    metadata: dict[str, Any]
    statement: str
    ancestor_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class MarkdownResult:
    sections: tuple[Section, ...]
    knowledge: tuple[ParsedKnowledge, ...]
    diagnostics: tuple[dict[str, Any], ...]
    source_sha256: str | None = None
    has_marker: bool = False


def _diag(path: str, line: int, code: str, message: str, *, severity: str = 'error') -> dict[str, Any]:
    return {'path': path, 'line': line, 'code': code, 'message': message, 'severity': severity}


def _pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f'duplicate metadata key {key!r}')
        out[key] = value
    return out


def _reject_constant(value):
    raise ValueError(f'non-JSON constant {value!r}')


def _check_shape(value):
    pending = [(value, 0)]
    count = 0
    while pending:
        node, depth = pending.pop()
        count += 1
        if count > MAX_NODES or depth > MAX_DEPTH:
            raise ValueError('metadata structure exceeds limits')
        if isinstance(node, dict):
            for key in node:
                key.encode('utf-8')
            pending.extend((v, depth + 1) for v in node.values())
        elif isinstance(node, list):
            pending.extend((v, depth + 1) for v in node)
        elif isinstance(node, str):
            node.encode('utf-8')


def _metadata(raw: str, defaults: dict[str, Any]) -> dict[str, Any]:
    if len(raw.encode('utf-8')) > MAX_METADATA_BYTES:
        raise ValueError('metadata exceeds byte limit')
    data = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_reject_constant)
    if not isinstance(data, dict):
        raise ValueError('knowledge metadata must be a JSON object')
    if set(data) - _METADATA_FIELDS:
        raise ValueError('unsupported or computed metadata fields: ' + ', '.join(sorted(set(data) - _METADATA_FIELDS)))
    data = {**defaults, **data}
    _check_shape(data)
    for field in _STRING_FIELDS & data.keys():
        if not isinstance(data[field], str) or not data[field].strip():
            raise ValueError(f'{field} must be a nonempty string')
    for field in (_ARRAY_FIELDS | {'claims'}) & data.keys():
        values = data[field]
        if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
            raise ValueError(f'{field} must be an array of nonempty strings')
    return data


def _simple_slug(title: str) -> str | None:
    # Conservative common Markdown fragment, not a promise of renderer parity.
    # For headings with inline markup or unusual symbols deliver line address.
    title = unicodedata.normalize('NFC', title)
    punctuation = '.,:;!?()'
    if not title or any(not (ch.isalnum() or ch in ' _-' + punctuation) for ch in title):
        return None
    slug = title.lower().translate(str.maketrans('', '', punctuation)).replace(' ', '-')
    return slug or None


def parse_markdown(text: str, *, path: str, defaults: dict[str, Any] | None = None) -> MarkdownResult:
    """Return all supported sections and explicitly marked candidate knowledge.

    Source location is separate from semantic content. Invalid/nested sections
    are not returned as knowledge. Diagnostics never silently reuse stale data.
    """
    defaults = {} if defaults is None else defaults
    if not isinstance(defaults, dict) or set(defaults) - _DEFAULT_FIELDS:
        raise ValueError('unsupported Markdown defaults')
    _check_shape(defaults)
    if len(text.encode('utf-8')) > MAX_BYTES:
        return MarkdownResult((), (), (_diag(path, 1, 'source-too-large', 'source exceeds byte limit'),))
    lines = text.split('\n')
    # Normalize line endings only; do not strip interior body whitespace.
    lines = [line.removesuffix('\r') for line in lines]
    headings: list[tuple[int, int, str]] = []
    markers: dict[int, tuple[int, dict[str, Any] | None]] = {}
    diagnostics: list[dict[str, Any]] = []
    bad: set[int] = set()
    fence: tuple[str, int] | None = None
    html_comment = False
    has_marker = False
    i = 0
    while i < len(lines):
        line = lines[i]
        if fence:
            closing = _FENCE.match(line)
            if closing and closing[1][0] == fence[0] and len(closing[1]) >= fence[1] and not closing[2].strip():
                fence = None
            i += 1
            continue
        if html_comment:
            if '-->' in line:
                html_comment = False
            i += 1
            continue
        opening = _FENCE.match(line)
        if opening and not (opening[1][0] == '`' and '`' in opening[2]):
            fence = (opening[1][0], len(opening[1]))
            i += 1
            continue
        heading = _HEADING.match(line)
        if heading:
            title = re.sub(r'[ \t]+#+[ \t]*$', '', heading[2]).strip()
            headings.append((i, len(heading[1]), title))
            if len(headings) > MAX_SECTIONS:
                return MarkdownResult((), (), (_diag(path, i + 1, 'section-limit', 'too many sections'),), has_marker=has_marker)
            i += 1
            continue
        marker = _MARKER.match(line)
        if marker:
            has_marker = True
            start = i
            owner = headings[-1][0] if headings else None
            adjacent = owner is not None and all(not row.strip() for row in lines[owner + 1:i])
            chunks = []
            count = 0
            too_large = False
            remainder = line[marker.end():]
            while True:
                before, sep, after = remainder.partition('-->')
                count += len(before.encode('utf-8')) + 1
                if count <= MAX_METADATA_BYTES:
                    chunks.append(before)
                else:
                    too_large = True
                if sep or i + 1 == len(lines):
                    break
                i += 1
                remainder = lines[i]
            data = None
            try:
                if not sep:
                    raise ValueError('unclosed knowledge metadata comment')
                if after.strip():
                    raise ValueError('unexpected text after metadata comment')
                if not adjacent:
                    raise ValueError('metadata must immediately follow its ATX heading')
                if too_large:
                    raise ValueError('metadata exceeds byte limit')
                data = _metadata('\n'.join(chunks), defaults)
            except (ValueError, RecursionError, UnicodeError) as exc:
                diagnostics.append(_diag(path, start + 1, 'invalid-metadata', str(exc)))
                if owner is not None:
                    bad.add(owner)
            if owner is not None:
                if owner in markers:
                    bad.add(owner)
                    diagnostics.append(_diag(path, start + 1, 'duplicate-marker', 'multiple markers in a section'))
                markers[owner] = (i, data)
            i += 1
            continue
        if not line.startswith(('    ', '\t')) and '<!--' in line and '-->' not in line.split('<!--', 1)[1]:
            html_comment = True
        i += 1

    # One reverse pass computes boundaries; a forward stack links nested
    # semantic sections even if a containing section is malformed.
    ends: dict[int, int] = {}
    stack: list[tuple[int, int]] = []
    for start, level, _ in reversed(headings):
        while stack and stack[-1][1] > level:
            stack.pop()
        ends[start] = stack[-1][0] if stack else len(lines)
        stack.append((start, level))
    active: list[int] = []
    children: dict[int, list[int]] = {}
    ancestors: dict[int, tuple[int, ...]] = {}
    for start, level, _ in headings:
        if start not in markers:
            continue
        while active and ends[active[-1]] <= start:
            active.pop()
        if active:
            children.setdefault(active[-1], []).append(start)
        ancestors[start] = tuple(active)
        active.append(start)

    slugs = {start: _simple_slug(title) for start, _, title in headings}
    counts = Counter(slug for slug in slugs.values() if slug is not None)
    sections: list[Section] = []
    knowledge: list[ParsedKnowledge] = []
    for start, level, title in headings:
        stop = ends[start]
        # Exclude separator blank lines from physical end where possible.
        while stop > start + 1 and not lines[stop - 1].strip():
            stop -= 1
        slug = slugs[start]
        if slug is not None and counts[slug] > 1:
            diagnostics.append(_diag(path, start + 1, 'ambiguous-anchor', 'duplicate heading fragment; use line range', severity='warning'))
            slug = None
        section = Section(title, level, start + 1, stop, slug)
        sections.append(section)
        if start not in markers or start in bad:
            continue
        marker_end, data = markers[start]
        if data is None:
            continue
        # Exclude whole direct child subtrees. Resume at the next sibling,
        # including ordinary unmarked subsections owned by this record.
        cursor = marker_end + 1
        parts = []
        for child in children.get(start, ()):
            parts.extend(lines[cursor:child])
            cursor = ends[child]
        parts.extend(lines[cursor:ends[start]])
        body = '\n'.join(parts).strip()
        if not body:
            diagnostics.append(_diag(path, start + 1, 'empty-statement', 'knowledge body is empty'))
            continue
        ids = tuple(markers[parent][1]['id'] for parent in ancestors[start]
                    if parent not in bad and isinstance((markers[parent][1] or {}).get('id'), str))
        knowledge.append(ParsedKnowledge(section, data, body, ids))
    return MarkdownResult(tuple(sections), tuple(knowledge), tuple(diagnostics), has_marker=has_marker)


def _open_source(root: Path, rel: PurePosixPath, target: Path) -> int:
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    if os.open not in os.supports_dir_fd or not hasattr(os, 'O_NOFOLLOW') or not hasattr(os, 'O_DIRECTORY'):
        return os.open(target, flags)
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, dir_flags)
    try:
        for part in rel.parts[:-1]:
            child = os.open(part, dir_flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return os.open(rel.name, flags, dir_fd=fd)
    finally:
        os.close(fd)


def read_markdown(root: Path, relative: str, *, defaults=None) -> MarkdownResult:
    """Read one explicitly authorized source; no project traversal or writes."""
    try:
        if not isinstance(relative, str) or not relative or '\\' in relative or ':' in relative:
            raise ValueError('expected a project-relative POSIX path')
        rel = PurePosixPath(relative)
        if rel.is_absolute() or '..' in rel.parts or rel.suffix.lower() != '.md' or rel.as_posix() != relative:
            raise ValueError('invalid project-relative Markdown path')
        if any(part in {'.git', '.agent-cache', '.agent-work'} for part in rel.parts) or rel.parts[:2] == ('devtools', 'agent'):
            raise ValueError('runtime/internal state cannot be a Markdown knowledge source')
        root = root.resolve(strict=True)
        target = root
        for part in rel.parts:
            target /= part
            if target.is_symlink():
                raise ValueError('symbolic link sources are not supported')
        if not target.resolve(strict=True).is_relative_to(root):
            raise ValueError('source escapes project root')
        before = target.stat()
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES:
            raise ValueError('source is not a regular file or exceeds byte limit')
        with os.fdopen(_open_source(root, rel, target), 'rb') as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode):
                raise ValueError('source changed while opening')
            data = stream.read(MAX_BYTES + 1)
            after = os.fstat(stream.fileno())
        current = target.stat()
        key = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        if (not (key(before) == key(opened) == key(after) == key(current))
                or target.resolve(strict=True) != target):
            raise ValueError('source changed during read; retry')
        if len(data) > MAX_BYTES:
            raise ValueError('source exceeds byte limit')
        return replace(parse_markdown(data.decode('utf-8'), path=relative, defaults=defaults),
                       source_sha256=hashlib.sha256(data).hexdigest())
    except (OSError, ValueError, UnicodeError, RecursionError) as exc:
        return MarkdownResult((), (), (_diag(str(relative), 1, 'source-unavailable', str(exc)),))
