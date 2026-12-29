"""Bounded, advisory-only contextual guidance. No commands or gates in rules.

The runtime ships defaults; agent-tools.json holds deltas. Delivery state is
local, disposable and never a source of project policy or semantic truth.
"""
from __future__ import annotations

import json
from agent_devtools.core.config_view import config_text
from pathlib import Path
from typing import Any

from agent_devtools.core.io import atomic_json_write
from agent_devtools.core.workspace import default_work_root
from .projection_delta import fingerprint
from .task_history import valid_id

CATALOG_VERSION = 2
MAX_RULES = 32
MAX_DELIVERY = 4
RULES = {
    'language.profile-opportunity': {'version': 2, 'stage': 'begin', 'fact': 'mixedScriptWithoutProfile',
                                     'priority': 65, 'repeat': 'on-change',
                                     'message': 'Cyrillic query and Latin knowledge subjects observed. If project languages are known, set languageProfile once; do not infer language from the OS locale.'},
    'language.common-terms': {'version': 2, 'stage': 'begin', 'fact': 'commonLexicalTerms',
                              'priority': 35, 'repeat': 'on-change',
                              'message': 'Common query terms have low corpus discrimination. Review project overrides or lexical aliases only if actual retrieval noise warrants it.'},
    'configuration.invalid-language-profile': {'version': 1, 'stage': 'begin', 'fact': 'invalidLanguageProfile',
                                                'priority': 70, 'repeat': 'on-change',
                                                'message': 'Invalid languageProfile; review the explicit schema and compare a corrected candidate.'},
    'configuration.unknown-paths': {'version': 1, 'stage': 'complete', 'fact': 'unknownPaths',
                                    'priority': 65, 'repeat': 'on-change',
                                    'message': 'Review unknown paths against actual check coverage; preserve fail-safe selection.'},
    'git.existing-changes': {'version': 1, 'stage': 'begin', 'fact': 'initialDirty', 'priority': 80,
                             'repeat': 'once-per-task', 'minChangedFiles': 1,
                             'message': 'Changes existed before task entry; preserve them and do not infer their authorship.'},
    'git.branch-changed': {'version': 1, 'stage': 'begin', 'fact': 'branchChanged', 'priority': 90,
                           'repeat': 'on-change',
                           'message': 'The observed branch changed since the preceding entry; review task inputs and verification freshness.'},
    'verification.reuse-opportunity': {'version': 1, 'stage': 'complete', 'fact': 'reuseDisabledSuites', 'priority': 60,
                                       'repeat': 'on-change',
                                       'message': 'A prior PASS has the same observed key but task reuse is disabled. Review reuseWithinTask for suitable suites only; matching keys do not establish reuse eligibility.'},
    'knowledge.affected': {'version': 1, 'stage': 'complete', 'fact': 'affectedKnowledge',
                           'priority': 75, 'repeat': 'on-change',
                           'message': 'Linked sources or components changed. Review affected canonical knowledge; semantic freshness is not inferred.'},
    'knowledge.review-no-observed-change': {'version': 1, 'stage': 'complete', 'fact': 'reviewWithoutChange',
                                           'priority': 85, 'repeat': 'once-per-task',
                                           'message': 'Knowledge Review says updated, but no change of normalized knowledge revisions was observed. Review the declaration/source coverage; this is not proof of missing knowledge.'},
}


def _path(root: Path) -> Path:
    return default_work_root(root) / 'guidance-v1.json'


def _load_state(root: Path) -> dict:
    try:
        value = json.loads(_path(root).read_text(encoding='utf-8'))
        if (isinstance(value, dict) and value.get('version') == 1 and isinstance(value.get('task'), dict)
                and isinstance(value.get('counts'), dict)):
            return value
    except (OSError, ValueError, UnicodeError):
        pass
    return {'version': 1, 'task': {}, 'counts': {}}


def _settings(root: Path) -> tuple[dict, list[str]]:
    diagnostics = []
    rules = {key: {**rule, 'enabled': True} for key, rule in RULES.items()}
    try:
        path = root / 'agent-tools.json'
        raw = json.loads(config_text(path, encoding='utf-8')) if path.is_file() else {}
        cfg = raw.get('guidance', {})
        if not isinstance(cfg, dict) or set(cfg) - {'overrides', 'rules'}:
            raise ValueError('guidance permits overrides and rules only')
        overrides, project = cfg.get('overrides', {}), cfg.get('rules', {})
        if not isinstance(overrides, dict) or not isinstance(project, dict) or len(project) > MAX_RULES:
            raise ValueError('invalid guidance rule/override collection')
        for ident, value in project.items():
            if (not isinstance(ident, str) or not ident.startswith('project.') or not valid_id(ident)
                    or not isinstance(value, dict) or set(value) - {'stage', 'scopeAny', 'knowledgeId', 'priority', 'repeat', 'enabled'}
                    or value.get('stage') not in {'begin', 'complete'} or not valid_id(value.get('knowledgeId'))
                    or not isinstance(value.get('scopeAny'), list) or not 1 <= len(value['scopeAny']) <= 32
                    or any(not isinstance(x, str) or not x or len(x) > 160 for x in value['scopeAny'])):
                diagnostics.append(f'invalid project guidance rule: {ident}')
                continue
            if not _valid_tuning(value):
                diagnostics.append(f'invalid tuning for project guidance rule: {ident}')
                continue
            rules[ident] = {'version': 1, 'priority': 50, 'repeat': 'on-change', 'enabled': True,
                            'fact': 'scopeAny', **value}
        for ident, override in overrides.items():
            allowed = {'enabled', 'priority', 'repeat'}
            if ident == 'git.existing-changes':
                allowed.add('minChangedFiles')
            if ident not in rules:
                diagnostics.append(f'unknown guidance override: {ident}')
            elif (not isinstance(override, dict) or set(override) - allowed or not _valid_tuning(override)
                  or ('minChangedFiles' in override and (type(override['minChangedFiles']) is not int
                      or not 1 <= override['minChangedFiles'] <= 100000))):
                diagnostics.append(f'invalid guidance override: {ident}; defaults retained')
            else:
                rules[ident].update(override)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        diagnostics.append(f'guidance configuration unavailable: {exc}')
    return rules, diagnostics


def _valid_tuning(value: dict) -> bool:
    return (('enabled' not in value or type(value['enabled']) is bool)
            and ('priority' not in value or type(value['priority']) is int and 0 <= value['priority'] <= 100)
            and ('repeat' not in value or value['repeat'] in ('once-per-task', 'on-change')))


def _knowledge_cue(root: Path, ident: str) -> dict:
    from .knowledge_inventory import require_project_inventory
    from .knowledge import load_records, effective_statuses, effective_lifecycle_statuses
    from .knowledge_compact import compact_cue
    inv = require_project_inventory(root)
    records = list(inv.records) if inv is not None else load_records(root)
    by_id = {r['id']: r for r in records}
    statuses, lifecycle = effective_statuses(records), effective_lifecycle_statuses(records)
    if ident not in by_id:
        raise ValueError(f'knowledge source missing: {ident}')
    # Explicit, unique active successor only. No fuzzy equivalence.
    todo, seen, active = [ident], set(), []
    while todo:
        key = todo.pop()
        if key in seen:
            continue
        seen.add(key)
        if lifecycle[key] == 'active' and statuses[key] in {'active', 'open', 'confirmed'}:
            active.append(key)
        elif lifecycle[key] == 'superseded':
            todo.extend(r['id'] for r in records if key in r.get('supersedes', []))
    if len(active) != 1:
        raise ValueError(f'knowledge has no unique active resolution: {ident}')
    key = active[0]
    if not valid_id(key):
        raise ValueError(f'knowledge successor has no exact-reference identity: {key}')
    record = by_id[key]
    ref = f'knowledge:{key}@{fingerprint(record)}'
    # The cue is a pointer, not a protected requirement delivery or gate.
    cue = compact_cue(record, 180)
    return {'reference': ref, 'knowledgeId': key, 'message': cue['summary'][:500] + ('… (read exact source)' if len(cue['summary']) > 500 else ''),
            **({'source': inv.sources[key]} if inv is not None else {})}


def _observe(root: Path, *, stage: str, task: dict, git: dict | None = None,
            entry_action: str = '', knowledge_fingerprint: str | None = None,
            review: str | None = None, include_knowledge: bool = True, verification_report: dict | None = None,
            lexical_diagnostics: dict | None = None, projection: dict | None = None) -> dict:
    """Called at existing entry/completion boundaries. Fail open for guidance only."""
    rules, diagnostics = _settings(root)
    state = _load_state(root)
    task_id = str(task.get('taskId') or '')
    saved = state['task']
    if saved.get('taskId') != task_id:
        saved = {'taskId': task_id, 'seen': {}, 'initialGit': None, 'lastBranch': None,
                 'knowledgeBaseline': None}
    seen = saved.get('seen') if isinstance(saved.get('seen'), dict) else {}
    git = git or {}
    available = git.get('available') is True
    branch = git.get('branch') if available else None
    if stage == 'begin' and entry_action == 'started' and saved.get('initialGit') is None:
        saved['initialGit'] = {'available': available, 'branch': branch, 'head': git.get('head'),
                               'changedCount': len(git.get('changedFiles') or [])}
        saved['knowledgeBaseline'] = knowledge_fingerprint
        if include_knowledge and projection and 'knowledge' in projection:
            outcomes = (projection.get('retrievalDiagnostics') or {}).get('candidateOutcomes', [])
            saved['entryOutcomes'] = {row['id']: row['outcome'] for row in outcomes}
            saved['entryLexicalReasons'] = {row['id']: row['lexicalReason'] for row in outcomes
                                             if row.get('lexicalReason') and row['outcome'] == 'not-admitted'}
            saved['entryDelivery'] = {key: [row['id'] for row in projection.get(key, [])]
                                      for key in ('knowledge', 'possiblyRelated', 'entryCatalogue')}
        if include_knowledge:
            try:
                from .knowledge_maintenance import snapshot
                saved['maintenanceBaseline'] = snapshot(root, task, git)
            except (OSError, RuntimeError, ValueError, TypeError) as exc:
                diagnostics.append(f'knowledge source baseline unavailable: {str(exc)[:200]}')
    baseline = saved.get('knowledgeBaseline')
    observation = ('not-observed' if not baseline or not knowledge_fingerprint else
                   'unchanged' if baseline == knowledge_fingerprint else 'changed') if stage == 'complete' else None
    maintenance = None
    if stage == 'complete' and include_knowledge:
        maintenance = maintenance_preview(root, task, git=git if available else None, baseline=saved.get('maintenanceBaseline'))
    checks = (verification_report or {}).get('checks') or {}
    reuse_disabled = sorted(suite for suite, row in checks.items()
                            if isinstance(row, dict) and (row.get('taskReuseDiagnostic') or {}).get('reason') == 'policy-disabled-same-key') if isinstance(checks, dict) else []
    lexical = lexical_diagnostics or {}
    selection = (verification_report or {}).get('selection') or {}
    unknown_paths = sorted(path for path, names in (selection.get('sourceClassification') or {}).items()
                           if isinstance(names, list) and 'unknown' in names)[:32]
    facts = {'invalidLanguageProfile': lexical.get('mode') == 'legacy-fallback', 'unknownPaths': unknown_paths,
             'mixedScriptWithoutProfile': lexical.get('mode') == 'legacy' and lexical.get('mixedScriptEvidence') is True,
             'commonLexicalTerms': sorted(lexical.get('lowDiscriminationTerms') or []),
             'reuseDisabledSuites': reuse_disabled, 'affectedKnowledge': [(r['knowledgeId'], r['revision'], r['reasons']) for r in (maintenance or {}).get('candidates', [])],
             'initialDirty': (saved.get('initialGit') or {}).get('changedCount', 0) if entry_action == 'started' and available else 0,
             'branchChanged': branch if available and saved.get('lastBranch') is not None and branch != saved.get('lastBranch') else None,
             'reviewWithoutChange': review == 'updated' and observation == 'unchanged',
             'scopeAny': list(task.get('scope') or [])}
    # Best-practice metadata enriches the existing observed Guidance, not a
    # parallel mandatory workflow. Only attested matching exceptions or
    # fully pinned targets silence the configuration suggestion.
    from agent_devtools.core.best_practices import review as review_practices
    try:
        practice_report = review_practices(root, projection=projection, facts=facts,
                                           verification_report=verification_report)
        by_rule = {r['guidanceId']: r for r in practice_report['practices'] if 'guidanceId' in r}
        by_rule['configuration.invalid-language-profile'] = by_rule['language.profile-opportunity']
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        diagnostics.append(f'best practices review unavailable: {str(exc)[:160]}')
        practice_report, by_rule = None, {}
    candidates = []
    for ident, rule in rules.items():
        if not rule['enabled'] or rule['stage'] != stage or ('knowledgeId' in rule and not include_knowledge):
            continue
        value = facts[rule['fact']]
        if rule['fact'] == 'initialDirty':
            match = value >= rule['minChangedFiles']
        elif rule['fact'] == 'scopeAny':
            match = bool(set(value) & set(rule['scopeAny']))
        else:
            match = bool(value)
        if not match:
            if rule['repeat'] == 'on-change' and rule['fact'] != 'branchChanged':
                seen.pop(ident, None)
            continue
        row = {'id': ident, 'ruleVersion': rule['version'], 'severity': 'hint',
               'priority': rule['priority'], 'message': rule.get('message', ''),
               'provenance': 'observed-fact', 'fact': rule['fact']}
        if ident == 'language.common-terms':
            row['message'] = ('Low-discrimination query terms: ' + ', '.join(str(term)[:64] for term in value[:4]) +
                              '. If they caused actual noise, compare a local languageProfile override on the same query/corpus; retain domain terms if useful.')
        practice = by_rule.get(ident)
        if practice:
            if practice['status'] == 'locked' or practice.get('reviewed'):
                continue
            if ident == 'language.profile-opportunity':
                row['message'] = ('No languageProfile in agent-tools.json; mixed-script context observed. '
                                  'If project languages are known, autonomously compare and set e.g. '
                                  '{"primary":"ru","languages":["ru","en"]}; never infer from OS locale. '
                                  'Preview: config compare --language-profile PROFILE.json --query GOAL. Keep only a useful setting.')
            elif ident == 'configuration.unknown-paths':
                row['message'] = ('Unknown paths: ' + ', '.join(value[:3]) + '. Review ' +
                                  str(practice.get('file') or 'check policy') +
                                  ' sources; compare plans and ensure real test coverage before keeping a change.')
            row['practice'] = {key: practice[key] for key in ('id', 'revision', 'observationFingerprint', 'action', 'verify', 'lockScope')}
            if 'file' in practice:
                row['practice'].update(file=practice['file'], pointer=practice['pointer'])
            if practice['lockScope'] == 'partial':
                row['message'] += ' Respect existing partial configuration locks.'
        if 'knowledgeId' in rule:
            try:
                row.update(_knowledge_cue(root, rule['knowledgeId']))
            except (RuntimeError, ValueError, OSError, TypeError) as exc:
                diagnostics.append(f'{ident}: {exc}')
                continue
        token = fingerprint([rule, value, row.get('reference'), row.get('practice')])
        if ident in seen and (rule['repeat'] == 'once-per-task' or seen[ident] == token):
            continue
        candidates.append((ident, token, row))
    candidates.sort(key=lambda item: (-item[2]['priority'], item[0]))
    delivered = []
    counts = {key: val for key, val in state['counts'].items() if key in rules and type(val) is int and val >= 0}
    for ident, token, row in candidates[:MAX_DELIVERY]:
        seen[ident] = token
        counts[ident] = counts.get(ident, 0) + 1
        delivered.append({**row, "level": "advisory"})
    # Observational receipt only; project decisions remain in tracked config.
    saved['practiceFacts'] = {key: facts[key] for key in ('mixedScriptWithoutProfile', 'commonLexicalTerms', 'unknownPaths', 'reuseDisabledSuites')}
    if stage == 'complete':
        from .retrieval_review import activity, compare
        saved['retrievalReview'] = compare(saved, (task.get('completionReview') or {}).get('usedKnowledge', []), maintenance)
        saved['retrievalReview'].update(activity(root, task_id))
        saved['knowledgeReviewObservation'] = {'revisionChange': observation, 'attestation': review, 'completeness': 'not-inferred'}
    if stage == 'begin' and available:
        saved['lastBranch'] = branch
    saved['seen'] = {key: val for key, val in seen.items() if key in rules}
    state.update(task=saved, counts=counts)
    try:
        atomic_json_write(_path(root), state)
    except (OSError, ValueError, TypeError) as exc:
        diagnostics.append(f'guidance delivery state unavailable: {exc}')
    result = {'catalogVersion': CATALOG_VERSION, 'hints': delivered,
              'omitted': max(0, len(candidates) - len(delivered)), 'diagnostics': [d[:500] for d in diagnostics[:8]]}
    if practice_report is not None:
        result['bestPractices'] = {'catalogRevision': practice_report['catalogRevision'],
            'observedOpportunities': [r['id'] for r in practice_report['practices'] if r['status'] in {'opportunity','not_configured','invalid'} and not r['reviewed']],
            'reviewed': [r['id'] for r in practice_report['practices'] if r['reviewed']],
            'locks': practice_report['locks'], 'semanticOptimality': 'not-inferred'}
    if maintenance is not None:
        result['knowledgeMaintenance'] = maintenance
    if observation is not None:
        result['retrievalReview'] = saved['retrievalReview']
        result['knowledgeReviewObservation'] = {'revisionChange': observation, 'attestation': review,
                                                'completeness': 'not-inferred'}
    return result


def observe(root: Path, **kwargs) -> dict:
    # No advisory error may convert completed work into a failure or bypass a gate.
    try:
        return _observe(root, **kwargs)
    except (OSError, ValueError, TypeError, RuntimeError, AttributeError, KeyError) as exc:
        return {'catalogVersion': CATALOG_VERSION, 'hints': [], 'omitted': 0,
                'diagnostics': [f'guidance unavailable: {str(exc)[:300]}'],
                **({'knowledgeReviewObservation': {'revisionChange': 'not-observed',
                    'attestation': kwargs.get('review'), 'completeness': 'not-inferred'}}
                   if kwargs.get('stage') == 'complete' else {})}


def status(root: Path) -> dict:
    """Read-only counts, never infer usefulness from delivery or no feedback."""
    state = _load_state(root)
    return {'catalogVersion': CATALOG_VERSION, 'deliveryCounts': state['counts'], 'usefulness': 'not-evaluated',
            'knowledgeReviewObservation': state['task'].get('knowledgeReviewObservation')}


def maintenance_preview(root: Path, task: dict, *, git: dict | None = None, baseline: dict | None = None) -> dict:
    from .knowledge_maintenance import advisory
    if baseline is None:
        baseline = _load_state(root)['task'].get('maintenanceBaseline')
    if isinstance(baseline, dict) and git is None and baseline.get('gitHead'):
        from .brief import git_state
        git = git_state(root)
    return advisory(root, task, baseline, git)


def retrieval_status(root: Path, task_id: str) -> dict | None:
    saved = _load_state(root)['task']
    return saved.get('retrievalReview') if saved.get('taskId') == task_id else None
