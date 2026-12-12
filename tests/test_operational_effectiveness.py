"""Synthetic scenarios from the 0.17.5 dogfood. Not a private Gipric replay."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_relevance_applicability as fixtures
from agent_devtools.check.policy import load_policy, RESERVED_UNKNOWN
from agent_devtools.check.selection import render_selection_plan
from agent_devtools.context.affected import resolve_changed
from agent_devtools.context.index import ContextIndexError
from agent_devtools.context.relations import resolve_relation_targets
from agent_devtools.context.semantic import SemanticRelation
from agent_devtools.context.semantic_map import SemanticMapError, SemanticMapping, resolve_mapping, _normalized_file
from agent_devtools.core.pathmatch import project_relative_path
from agent_devtools.work.context_projection import (prepare_context, projection_diagnostic,
    context_efficiency_status, ContextProjectionError)
from agent_devtools.work.state import load_task_state
from agent_devtools.work.knowledge_maintenance import snapshot, compare
from agent_devtools.work.guidance import observe
from agent_devtools.work.cli import _maintenance_text


class OperationalEffectivenessTests(unittest.TestCase):
    setUp = fixtures.ApplicabilityTests.setUp
    write_config = fixtures.ApplicabilityTests.write_config
    write_policy = fixtures.ApplicabilityTests.write_policy
    task = fixtures.ApplicabilityTests.task
    record = fixtures.ApplicabilityTests.record
    projection = fixtures.ApplicabilityTests.projection
    ids = staticmethod(fixtures.ApplicabilityTests.ids)

    def test_dot_paths_preserved_and_real_unknown_still_full(self):
        self.policy['sources'].extend([
            {'patterns': ['.agent-knowledge/**', '.gitignore', '.github/**'], 'impact': ['units']},
        ])
        self.write_policy()
        policy = load_policy(self.root / 'agent-check.policy.json')
        hidden = ['.agent-knowledge/decisions/x.json', '.gitignore', '.github/workflows/test.yml']
        plan = policy.plan('affected', ['./' + p for p in hidden])
        self.assertFalse(plan.fallback_full)
        self.assertEqual(set(hidden), set(plan.changed_files))
        self.assertEqual({p: ['units'] for p in hidden}, plan.to_dict()['sourceClassification'])
        unknown = policy.plan('affected', [*hidden, 'public/assets/app.css'])
        self.assertTrue(unknown.fallback_full)
        self.assertIn('public/assets/app.css', render_selection_plan(unknown))
        self.assertIn('full selection retained', render_selection_plan(unknown))

    def test_invalid_paths_fail_safe_even_with_catchall(self):
        self.policy['sources'] = [{'patterns': ['**'], 'impact': ['units']}]
        self.write_policy()
        policy = load_policy(self.root / 'agent-check.policy.json')
        for path in ('../outside.php', '/outside.php', 'C:\\outside.php', './a/../../outside.php', '//server/share/x'):
            with self.subTest(path=path):
                plan = policy.plan('affected', [path])
                self.assertTrue(plan.fallback_full)
                self.assertEqual([RESERVED_UNKNOWN], plan.to_dict()['sourceClassification'][path])
                with self.assertRaises(ValueError):
                    project_relative_path(path)
                with self.assertRaises(SemanticMapError):
                    _normalized_file(path)
                with self.assertRaises(ContextIndexError):
                    resolve_changed(self.root, [path], None)

    def test_semantic_paths_and_relative_imports_preserve_dot_names(self):
        self.assertEqual('.hidden/a.json', _normalized_file('./.hidden/a.json'))
        self.assertEqual(('.gitignore',), resolve_changed(self.root, ['./.gitignore'], None))
        paths = {'.hidden/a.js', 'src/common.py', 'outside.py'}
        rows = (SemanticRelation('import:path', '../common', 1), SemanticRelation('import:path', '../../.hidden/a.js', 2),
                SemanticRelation('import:path', '../../../outside.py', 3))
        result = resolve_relation_targets('src/nested/main.py', rows, paths)
        self.assertEqual({('src/common.py', 'import'), ('.hidden/a.js', 'import')}, result)

    def test_semantic_map_rejects_external_symlink(self):
        with tempfile.TemporaryDirectory() as external:
            outside = Path(external) / 'secret.json'
            outside.write_text('{"secret": "do not read"}')
            (self.root / 'link.json').symlink_to(outside)
            with self.assertRaisesRegex(SemanticMapError, 'outside project root'):
                resolve_mapping(self.root, SemanticMapping('s', 'link.json', 'whole-file', ''))

    def test_lexical_score_does_not_authorize_long_full_delivery(self):
        self.task('specific image preparation D-091', scope=())
        self.record('D-088', 'courses/minimum', 'specific image preparation ' + 'Unrelated course content. '*60, source=False)
        self.record('D-091', 'media/client-normalization', 'Retain server validation and sequential processing. '*14,
                    kind='requirement', source=False)
        p = self.projection(budget=1400)
        by_id = {r['id']: r for r in p['knowledge']}
        self.assertEqual('full', by_id['D-091']['mode'])
        self.assertEqual('cue', by_id['D-088']['mode'])
        self.assertIn('reference:explicit-id', by_id['D-091']['reason'])
        self.assertNotIn('statement', by_id['D-088'])
        self.assertEqual('D-091', p['knowledge'][0]['id'])
        self.assertLessEqual(p['estimatedTokens'], p['budget'])

    def test_direct_partial_constraint_is_explicit(self):
        self.task()
        self.record('R-001', 'geometry/units', 'Protect every retained revision. '*400, kind='requirement')
        p = self.projection(budget=220)
        self.assertEqual('cue', p['knowledge'][0]['mode'])
        self.assertEqual(['R-001'], p['deliveryDiagnostics']['partialConstraints'])
        self.assertTrue(any('delivered incompletely' in d for d in p['knowledgeDiagnostics']))

    def test_explicit_id_is_not_substring(self):
        self.task('Work on D-0910', scope=())
        self.record('D-091', 'unrelated', 'Preserve every revision.', kind='requirement')
        self.assertNotIn('D-091', self.ids(self.projection()))

    def test_linkage_distinct_from_file_observation(self):
        self.policy.pop('knowledgeRelevance')
        self.write_policy()
        self.task('specific storage cleanup', scope=())
        self.record('K-001', 'storage', 'specific storage cleanup.', source=False)
        path = self.root / 'src'; path.mkdir(); (path / 'a.py').write_text('old')
        git = {'available': True, 'head': 'head', 'changedFiles': [{'path': 'src/a.py'}]}
        state = load_task_state(self.root)
        before = snapshot(self.root, state, git)
        result = compare(self.root, state, before, git)
        self.assertEqual(1, result['sourceCoverage']['observedAnchors'])
        self.assertEqual(0, result['linkageCoverage']['linkedRecords'])
        self.assertEqual(1, result['linkageCoverage']['withoutKnownLinks'])
        self.assertEqual(0, result['candidateCount'])
        self.assertIn('no addressable candidates', _maintenance_text(result))
        p = self.projection()
        self.assertTrue(p['knowledge'])
        self.assertEqual(0, p['knowledgeLinkage']['linkedRecords'])
        self.assertTrue(any('KNOWLEDGE_LINKAGE_GAP' in d for d in p['knowledgeDiagnostics']))

    def test_diagnostics_retained_without_knowledge_body_and_bounded(self):
        self.task('Construct analytical arcs')
        self.record('R-001', 'geometry/units', 'Do not silently rescale physical values.')
        first = self.projection()
        ident = first['efficiency']['projectionId']
        before = projection_diagnostic(self.root, ident)
        self.assertEqual('R-001', before['items'][0]['id'])
        self.assertNotIn('statement', before['items'][0])
        self.assertNotIn('Do not silently rescale', json.dumps(before))
        self.projection(task='different query')
        self.assertEqual(before, projection_diagnostic(self.root, ident))
        self.assertIn(ident, {r['projectionId'] for r in context_efficiency_status(self.root)['diagnosticSnapshots']})
        with patch('agent_devtools.work.context_projection.MAX_DIAGNOSTIC_SNAPSHOTS', 1):
            newest = self.projection()['efficiency']['projectionId']
        self.assertEqual(newest, projection_diagnostic(self.root, newest)['projectionId'])
        with self.assertRaises(ContextProjectionError):
            projection_diagnostic(self.root, ident)

    def test_reuse_advice_is_tunable_and_not_gate(self):
        self.task()
        task = load_task_state(self.root)
        report = {'checks': {'php': {'taskReuseDiagnostic': {'reason': 'policy-disabled-same-key'}}}}
        first = observe(self.root, stage='complete', task=task, verification_report=report)
        self.assertIn('verification.reuse-opportunity', {h['id'] for h in first['hints']})
        second = observe(self.root, stage='complete', task=task, verification_report=report)
        self.assertNotIn('verification.reuse-opportunity', {h['id'] for h in second['hints']})
        self.config['guidance'] = {'overrides': {'verification.reuse-opportunity': {'enabled': False}}}
        self.write_config()
        report['checks']['js'] = report['checks']['php']
        third = observe(self.root, stage='complete', task=task, verification_report=report)
        self.assertNotIn('verification.reuse-opportunity', {h['id'] for h in third['hints']})


if __name__ == '__main__':
    unittest.main()
