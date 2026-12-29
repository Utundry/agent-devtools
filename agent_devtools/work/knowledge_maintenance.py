"""Bounded advisory observations of explicitly linked knowledge sources.

A changed source is a reason for review, never a semantic validity verdict.
The task baseline lives in the existing guidance state, not canonical knowledge.
"""
from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path, PurePosixPath
from time import perf_counter

from agent_devtools.context.config import load_context_config
from agent_devtools.core.pathmatch import matches_any
from .knowledge import effective_lifecycle_statuses, effective_statuses
from .knowledge_inventory import project_records
from .knowledge_markdown import _open_source, parse_markdown
from .projection_delta import fingerprint
from .relevance_preference import prepare_relevance

MAX_SOURCES = 128
MAX_BYTES = 16 * 1024 * 1024
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_ROWS = 128
MAX_RECORDS = 4096
MAX_ANCHORS_PER_RECORD = 32


def _anchor(value: str) -> tuple[str, str] | None:
    path, _, fragment = value.partition('#')
    rel = PurePosixPath(path)
    if (not path or '\\' in path or ':' in path or any(c in path for c in '*?[')
            or rel.is_absolute() or '..' in rel.parts or rel.as_posix() != path
            or path == '.' or any(p in {'.git', '.agent-work', '.agent-cache', '.agent-updates', '.agent-knowledge'} for p in rel.parts)
            or rel.parts[:2] == ('devtools', 'agent')):
        return None
    return path, fragment


def _observe_path(root: Path, path: str, fragments: set[str], excluded: tuple[str, ...], limit: int) -> tuple[dict, int]:
    rel = PurePosixPath(path)
    if any(matches_any(p.as_posix(), excluded) for p in (rel, *rel.parents) if p.as_posix() != '.'):
        return {f: {'status': 'excluded'} for f in fragments}, 0
    target = root / path
    try:
        if any((root / p).is_symlink() for p in (rel, *rel.parents)):
            raise ValueError('symlink')
        before = target.stat()
        if not stat.S_ISREG(before.st_mode):
            raise ValueError('not regular')
        if before.st_size > limit:
            return {f: {'status': 'budget-or-size-limit'} for f in fragments}, 0
        with os.fdopen(_open_source(root, rel, target), 'rb') as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode):
                raise ValueError('not regular')
            data = stream.read(limit + 1)
            after = os.fstat(stream.fileno())
        current = target.stat()
        key = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        if len(data) > limit or not (key(before) == key(opened) == key(after) == key(current)) or target.resolve() != target:
            raise ValueError('changed while reading')
    except (OSError, ValueError):
        return {f: {'status': 'unavailable'} for f in fragments}, 0
    whole = {'status': 'observed', 'digest': hashlib.sha256(data).hexdigest(), 'granularity': 'file'}
    result = {f: whole for f in fragments}
    if any(fragments) and rel.suffix.lower() == '.md':
        try:
            text = data.decode('utf-8')
            parsed = parse_markdown(text, path=path)
            lines = text.splitlines()
            for frag in fragments - {''}:
                matches = [s for s in parsed.sections if s.anchor == frag]
                result[frag] = ({'status': 'observed', 'granularity': 'section',
                                 'digest': fingerprint('\n'.join(lines[matches[0].start_line-1:matches[0].end_line]).rstrip())}
                                if len(matches) == 1 else {'status': 'unavailable'})
        except (ValueError, UnicodeError, RecursionError):
            for frag in fragments - {''}:
                result[frag] = {'status': 'unavailable'}
    elif any(f.startswith('symbol:') for f in fragments):
        from agent_devtools.context.chunks import declaration_chunks
        # A file digest remains the conservative fallback for unresolved/duplicate names.
        try:
            text = data.decode('utf-8-sig')
            chunks = declaration_chunks(path, text, text.splitlines(), review=True)
            unique = {}
            for chunk in chunks:
                key = 'symbol:' + chunk.label
                if key in fragments:
                    unique[key] = None if key in unique else chunk.content_sha256
            for key, digest in unique.items():
                if digest:
                    result[key] = {'status': 'observed', 'granularity': 'symbol', 'digest': digest,
                                   'fileDigest': whole['digest']}
        except (ValueError, RecursionError, SyntaxError, IndexError, OverflowError):
            pass
    return result, len(data)


def linkage_coverage(records: list[dict], mapping, *, links: dict | None = None,
                     focus_ids: list[str] | None = None) -> dict:
    """Counts known structural links, not a score of semantic completeness.

    Markdown physical location describes where a fact lives, not necessarily
    the source code whose behavior the fact describes.
    """
    by_id = {r['id']: r for r in records}
    anchored, classified, linked = 0, 0, 0
    unlinked = set()
    for r in records:
        if links is not None:
            has_anchor = bool((links.get(r['id']) or {}).get('anchors'))
        else:
            raw = list(r.get('anchors', []))
            for source in r.get('sourceRefs', [])[:MAX_ANCHORS_PER_RECORD]:
                raw.extend(by_id.get(source, {}).get('anchors', []))
            has_anchor = any(_anchor(a) for a in raw)
        mapped = bool(mapping is not None and mapping.record(r).state == 'SCOPED')
        anchored += int(has_anchor)
        classified += int(mapped)
        linked += int(has_anchor or mapped)
        if not (has_anchor or mapped):
            unlinked.add(r['id'])
    result = {'eligibleRecords': len(records), 'withSupportedAnchors': anchored,
            'withMappedComponents': classified, 'linkedRecords': linked,
            'withoutKnownLinks': len(records)-linked,
            'componentMapping': 'available' if mapping is not None else 'unavailable',
            'semanticCoverage': 'not-inferred'}
    if focus_ids is not None:
        result['selectedWithoutKnownLinks'] = [ident for ident in focus_ids if ident in unlinked][:8]
    return result


def snapshot(root: Path, task: dict, git: dict | None = None, baseline: dict | None = None, *, records: list[dict] | None = None) -> dict:
    """Observe bounded explicit anchors and already-dirty paths, never scan a tree."""
    started = perf_counter()
    root = root.resolve()
    records = project_records(root) if records is None else records
    lifecycle = effective_lifecycle_statuses(records)
    statuses = effective_statuses(records)
    records = sorted((r for r in records if lifecycle.get(r['id']) == 'active'
                      and statuses[r['id']] in {'active', 'open', 'confirmed'}), key=lambda r: r['id'])
    eligible_count = len(records)
    records = records[:MAX_RECORDS]
    config = load_context_config(root)
    paths: dict[str, set[str]] = {}
    links = {}
    by_id = {r['id']: r for r in records}
    unsupported = 0
    limited_anchors = 0
    for r in records:
        raw = set(r.get('anchors', []))
        for source in r.get('sourceRefs', [])[:MAX_ANCHORS_PER_RECORD]:
            raw.update(by_id.get(source, {}).get('anchors', []))
        anchors = sorted(a for a in raw if _anchor(a))
        unsupported += len(raw) - len(anchors)
        limited_anchors += max(0, len(anchors)-MAX_ANCHORS_PER_RECORD)
        anchors = anchors[:MAX_ANCHORS_PER_RECORD]
        links[r['id']] = {'revision': fingerprint(r), 'anchors': anchors}
        for anchor in anchors:
            p, f = _anchor(anchor)
            paths.setdefault(p, set()).add(f)
    git = git or {}
    dirty = sorted({row['path'] for row in git.get('changedFiles', []) if isinstance(row, dict)
                    and isinstance(row.get('path'), str) and _anchor(row['path']) == (row['path'], '')})
    # Initially dirty paths can be edited again during work. Preserve their baseline.
    extra = dirty if baseline is None else baseline.get('dirtyPaths', [])
    for p in extra:
        if isinstance(p, str) and _anchor(p) == (p, ''):
            paths.setdefault(p, set()).add('')
    observations = {}
    bytes_read = 0
    for p in sorted(paths)[:MAX_SOURCES]:
        values, size = _observe_path(root, p, paths[p], config.exclude, min(config.max_file_bytes, MAX_FILE_BYTES, MAX_BYTES - bytes_read))
        bytes_read += size
        observations.update({p + ('#' + f if f else ''): val for f, val in values.items()})
    return {'version': 1, 'taskId': task.get('taskId'), 'links': links, 'observations': observations,
            'dirtyPaths': dirty, 'gitHead': git.get('head') if git.get('available') else None,
            'limitedRecords': max(0, eligible_count-MAX_RECORDS), 'unsupportedAnchors': unsupported,
            'limitedAnchors': limited_anchors, 'sourcePaths': len(paths), 'observedPaths': min(len(paths), MAX_SOURCES),
            'bytesRead': bytes_read, 'elapsedMs': round((perf_counter()-started)*1000, 3)}


def compare(root: Path, task: dict, baseline: dict | None, git: dict | None = None) -> dict:
    if not baseline or baseline.get('version') != 1 or baseline.get('taskId') != task.get('taskId'):
        return {'status': 'not-observed', 'reason': 'no task source baseline', 'candidates': []}
    from .knowledge_inventory import require_project_inventory
    from .knowledge import load_records
    inv = require_project_inventory(root)
    records = list(inv.records) if inv is not None else load_records(root)
    current = snapshot(root, task, git, baseline, records=records)
    before, after = baseline['observations'], current['observations']
    changed = set()
    for anchor, old in before.items():
        new = after.get(anchor, {})
        if old.get('status') != 'observed' or new.get('status') != 'observed':
            continue
        # Older baselines and unresolved names only provide a file digest.
        if old.get('granularity') == 'file':
            if old['digest'] != new.get('fileDigest', new['digest']):
                changed.add(anchor)
        elif old['digest'] != new['digest'] or old.get('granularity') != new.get('granularity'):
            changed.add(anchor)
    missing = {a for a, new in after.items() if new.get('status') == 'unavailable'}
    observed_paths = {_anchor(a)[0] for a in changed if _anchor(a)}
    if current['gitHead'] and current['gitHead'] == baseline.get('gitHead'):
        observed_paths.update(set(current['dirtyPaths']) - set(baseline['dirtyPaths']))
    # Declared paths remain distinct from observed changes.
    declared = {p for p in task.get('changedFiles', []) if _anchor(p) == (p, '')}
    mapping = prepare_relevance(root).mapping
    mask = 0
    if mapping and (observed_paths or declared):
        mask, _ = mapping.policy.classify(observed_paths | declared)
        mask &= mapping.policy.all_feature_mask  # never expand unknown/global to all components
    candidates = []
    expanded = 0
    if mask and mapping:
        from .relevance_shadow import Classification
        expanded = mapping.expand(Classification(mask, 'SCOPED'))
    by_id = {r['id']: r for r in records}
    for ident, link in current['links'].items():
        old = baseline['links'].get(ident)
        if not old:
            continue
        reasons = [{'kind': 'source-changed' if a in changed else 'source-unavailable', 'anchor': a, 'granularity': after[a].get('granularity', before.get(a, {}).get('granularity'))}
                   for a in link['anchors'] if a in changed or a in missing]
        impact = 'DIRECT' if reasons else None
        if mask and ident in by_id:
            classification = mapping.record(by_id[ident])
            if classification.state == 'SCOPED' and classification.mask & expanded:
                direct = bool(classification.mask & mask)
                reasons.append({'kind': 'component-overlap' if direct else 'component-dependency',
                                'basis': 'observed-or-declared-paths',
                                'components': list(mapping.policy.names_for_mask(classification.mask & (mask if direct else expanded), include_reserved=False))})
                impact = impact or ('DIRECT' if direct else 'RELATED')
        if reasons:
            from .knowledge_compact import compact_cue
            from .task_history import valid_id
            record = by_id[ident]
            cue = compact_cue(record, 180)
            summary = cue['summary']
            candidates.append({'knowledgeId': ident, 'revision': link['revision'], 'impact': impact,
                               'kind': record['kind'], 'subject': record['subject'],
                               'cue': summary[:240] + ('…' if len(summary) > 240 else ''),
                               'cueSource': cue.get('summarySource', 'excerpt'),
                               **({'source': inv.sources[ident]} if inv is not None else {}),
                               **({'reference': f"knowledge:{ident}@{link['revision']}"} if valid_id(ident) else {}),
                               'reasons': reasons, 'revisionChange': 'unchanged' if old['revision'] == link['revision'] else 'changed',
                               'semanticFreshness': 'not-inferred'})
    candidates.sort(key=lambda r: (r['impact'] != 'DIRECT', not any(x['kind'].startswith('source-') for x in r['reasons']), r['knowledgeId']))
    old_links, new_links = baseline['links'], current['links']
    revisions = {'changed': sorted(k for k in old_links.keys() & new_links.keys() if old_links[k]['revision'] != new_links[k]['revision']),
                 'enteredActiveInventory': sorted(new_links.keys() - old_links.keys()),
                 'leftActiveInventory': sorted(old_links.keys() - new_links.keys())}
    revision_summary = {k: {'count': len(v), 'ids': v[:MAX_ROWS]} for k,v in revisions.items()}
    linkage = linkage_coverage([by_id[ident] for ident in current['links']], mapping, links=current['links'],
                               focus_ids=revisions['changed'] + revisions['enteredActiveInventory'])
    linkage['notEvaluated'] = current['limitedRecords']
    return {'status': 'observed', 'candidates': candidates[:MAX_ROWS], 'candidateCount': len(candidates),
            'omitted': max(0, len(candidates)-MAX_ROWS), 'revisionChanges': revision_summary,
            'linkageCoverage': linkage,
            'sourceCoverage': {'baseline': len(before), 'current': len(after),
                'symbolAnchors': sum(v.get('granularity') == 'symbol' for v in after.values()),
                'fileFallbacks': sum('#symbol:' in a and v.get('granularity') == 'file' for a, v in after.items()),
                'observedAnchors': sum(v.get('status') == 'observed' for v in after.values()),
                'unobserved': sum(v.get('status') != 'observed' for v in after.values()),
                'limitedPaths': max(0, current['sourcePaths']-current['observedPaths']),
                'unavailableAnchors': sorted(a for a, v in after.items() if v.get('status') == 'unavailable')[:MAX_ROWS],
                'unsupportedAnchors': current['unsupportedAnchors'], 'limitedAnchors': current['limitedAnchors'],
                'limitedRecords': current['limitedRecords']},
            'changedPaths': sorted(observed_paths), 'declaredPaths': sorted(declared),
            'gitComparison': 'same-head' if current['gitHead'] and current['gitHead'] == baseline.get('gitHead') else 'unavailable-or-head-changed',
            'bytesRead': current['bytesRead'], 'elapsedMs': current['elapsedMs'], 'authorship': 'not-inferred'}


def advisory(root: Path, task: dict, baseline: dict | None, git: dict | None = None) -> dict:
    try:
        return compare(root, task, baseline, git)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return {'status': 'unavailable', 'reason': str(exc)[:300], 'candidates': []}
