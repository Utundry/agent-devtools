"""Synthetic regression scenarios derived from UPK-7 dogfood, not its raw corpus."""
from __future__ import annotations

import json
import unittest

from test_relevance_applicability import ApplicabilityTests
from agent_devtools.work.context_projection import prepare_context, last_projection_path
from agent_devtools.work.state import load_task_state
from agent_devtools.work.relevance_shadow import ScopeMapping, ShadowConfigError
from agent_devtools.check.policy import load_policy
from agent_devtools.work.knowledge_inventory import project_inventory


class KnowledgeEffectivenessTests(unittest.TestCase):
    setUp = ApplicabilityTests.setUp
    write_config = ApplicabilityTests.write_config
    write_policy = ApplicabilityTests.write_policy
    task = ApplicabilityTests.task
    record = ApplicabilityTests.record
    projection = ApplicabilityTests.projection
    begin = ApplicabilityTests.begin
    ids = staticmethod(ApplicabilityTests.ids)

    def alias_policy(self, mode='applicable'):
        self.policy['knowledgeRelevance'].update(selectionMode=mode, queryAliases={
            'очистка ресурсов': ['geometry/units'], 'garbage collection': ['geometry/units']})
        self.write_policy()

    def md(self, body, filename='notes.md'):
        path = self.root / 'docs' / filename
        path.parent.mkdir(exist_ok=True)
        path.write_text(body, encoding='utf-8')
        return path

    def configure_md(self, *patterns):
        self.config['knowledgeSources'] = {'markdown': {'include': list(patterns)}}
        self.write_config()

    def change_source_goal(self, ident, text, kind='decision'):
        path = self.root / '.agent-knowledge' / (kind + 's') / (ident + '.json')
        data = json.loads(path.read_text(encoding='utf-8'))
        data['sourceSession']['taskGoal'] = text
        path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    def test_generic_russian_words_do_not_admit_or_cue_unrelated_record(self):
        self.task('Реализовать очистку ресурсов на сервере', scope=())
        self.record('noise', 'sharing/runtime', 'Реализовать доступ на странице.')
        self.change_source_goal('noise', 'Реализовать галерею на странице')
        p = self.projection()
        self.assertEqual(set(), self.ids(p) | self.ids(p, 'possiblyRelated'))
        self.assertEqual('no-primary-candidates', p['retrievalDiagnostics']['emptyPrimaryReason'])
        self.assertEqual(0, p['omitted']['contextBudget'])
        self.assertEqual(1, p['omitted']['irrelevant'])

    def test_generic_english_words_do_not_form_a_cue(self):
        self.task('Implement a change in storage', scope=())
        self.record('noise', 'sharing/runtime', 'Implement a change in sharing.')
        self.change_source_goal('noise', 'Implement a change in articles')
        p = self.projection()
        self.assertFalse(p['knowledge'] or p['possiblyRelated'])

    def test_specific_record_overlap_without_source_goal_can_be_weak_cue(self):
        self.task('Проверить очистку ресурсов на сервере', scope=())
        self.record('gc', 'asset/protection', 'При очистке ресурсов нужна защита редакций. Проверить очистку ресурсов.', kind='finding')
        # Prior task has no lexical overlap, and there is no declared scope.
        p = self.projection()
        self.assertNotIn('gc', self.ids(p))
        self.assertIn('gc', self.ids(p, 'possiblyRelated'))
        self.assertTrue(any(r.startswith('related:record:') for r in p['possiblyRelated'][0]['reason']))

    def test_record_match_ranks_ahead_of_prior_goal_only(self):
        self.task('specific storage cleanup', scope=())
        self.record('prior-goal', 'prior/work', 'Different result.')
        self.change_source_goal('prior-goal', 'specific storage cleanup')
        self.record('record-match', 'retention/rules', 'Storage cleanup preserves revisions.', kind='finding',
                    compact={'summary': 'Retain protected revisions.'})
        p = self.projection()
        self.assertEqual('record-match', p['possiblyRelated'][0]['id'])
        self.assertEqual('authored', p['possiblyRelated'][0]['summarySource'])
        self.assertEqual('Retain protected revisions.', p['possiblyRelated'][0]['summary'])
        self.assertEqual(0, p['candidateRecords'])

    def test_declared_multilingual_aliases_are_additive_and_leave_task_unchanged(self):
        self.alias_policy()
        self.task('Реализовать очистка ресурсов', scope=())
        self.record('invariant', 'geometry/units', 'Protect every retained revision.', kind='requirement')
        self.record('unrelated', 'inventory', 'Inventory is separate.')
        p = self.projection()
        self.assertEqual({'invariant'}, self.ids(p))
        self.assertIn('applicability:query-alias', p['knowledge'][0]['reason'])
        self.assertEqual(['geometry/units'], p['retrievalDiagnostics']['aliasScopesUsed'])
        self.assertEqual([], p['scope'])
        self.assertEqual([], load_task_state(self.root)['scope'])
        self.assertEqual({'invariant'}, self.ids(self.projection(task='Investigate GARBAGE COLLECTION.')))
        self.assertNotIn('invariant', self.ids(self.projection(task='garbage collections')))

    def test_alias_does_not_override_explicit_scope_or_enable_shadow_selection(self):
        self.alias_policy()
        self.task('garbage collection', scope=('inventory',))
        self.record('units', 'geometry/units', 'Protect physical values.')
        self.record('inventory', 'inventory', 'Stock rules.')
        p = self.projection()
        self.assertEqual({'inventory'}, self.ids(p))
        self.assertEqual([], p['retrievalDiagnostics']['aliasScopesUsed'])
        self.alias_policy('shadow')
        # Explicit scope remains present, so test alias-only query in a second root via task scope absent in a new task.
        from agent_devtools.work.state import start_task, align_task
        start_task(self.root, goal='garbage collection', scope=[], replace=True)
        align_task(self.root, no_material_gaps=True, resolution='ready')
        p = self.projection()
        self.assertNotIn('units', self.ids(p))
        self.assertEqual([], p['retrievalDiagnostics']['aliasScopesUsed'])
        self.assertTrue(p['retrievalDiagnostics']['aliasMatches'])

    def test_alias_policy_rejects_global_unknown_and_duplicate_normalization(self):
        policy = load_policy(self.root / 'agent-check.policy.json')
        for aliases in ({'test': ['global']}, {'test': ['unknown']},
                        {'Test': ['units'], 'test': ['units']}, {'test': 'units'}):
            with self.subTest(aliases=aliases), self.assertRaises(ShadowConfigError):
                ScopeMapping(policy, {**self.policy['knowledgeRelevance'], 'queryAliases': aliases})

    def test_alias_invalid_policy_falls_back_to_lexical(self):
        self.task('precise materialization rules', scope=())
        self.record('record', 'unmapped', 'precise materialization rules', source=False)
        self.policy['knowledgeRelevance']['queryAliases'] = {'precise': ['undefined']}
        self.write_policy()
        p = self.projection()
        self.assertIn('record', self.ids(p))
        self.assertTrue(any('RETRIEVAL_CONFIGURATION' in s for s in p['knowledgeDiagnostics']))

    def test_configured_markdown_without_markers_is_visible_without_requiring_migration(self):
        self.configure_md('docs/**/*.md')
        self.md('## Ordinary architecture\n\nNo deletion of protected resources.\n')
        out = self.begin('--goal', 'Investigate unrelated question')
        p = json.loads(last_projection_path(self.root).read_text())
        self.assertEqual({'jsonRecords': 0, 'markdownConfigured': True, 'markdownFiles': 1,
                          'markdownFilesWithKnowledge': 0, 'markdownRecords': 0}, p['knowledgeCoverage'])
        self.assertIn('SEMANTIC_COVERAGE_GAP', out)
        self.assertIn('0 knowledge records', out)
        self.assertNotIn('no eligible match or budget exhausted', out)
        self.assertTrue(project_inventory(self.root).validation['ok'])
        self.assertFalse((self.root / '.agent-knowledge').exists())

    def test_empty_glob_is_distinct_from_unmarked_files(self):
        self.configure_md('docs/**/*.md')
        self.task(scope=())
        p = self.projection()
        self.assertEqual(0, p['knowledgeCoverage']['markdownFiles'])
        self.assertTrue(any('no source files matched' in msg for msg in p['knowledgeDiagnostics']))
        self.assertEqual('no-records', p['retrievalDiagnostics']['emptyPrimaryReason'])

    def test_coverage_counts_both_formats_and_marked_sources_without_false_gap(self):
        self.configure_md('docs/**/*.md')
        self.md('## Stable rule\n\n<!-- knowledge: {"id":"D-1","kind":"requirement","subject":"geometry/units","status":"active"} -->\n\nNever delete protected resources.\n')
        self.md('## Plain heading\n\nOrdinary text.\n', 'ordinary.md')
        self.record('legacy', 'inventory', 'Stock quantities.')
        self.task()
        p = self.projection()
        self.assertEqual({'jsonRecords': 1, 'markdownConfigured': True, 'markdownFiles': 2,
                          'markdownFilesWithKnowledge': 1, 'markdownRecords': 1}, p['knowledgeCoverage'])
        self.assertIn('D-1', self.ids(p))
        self.assertFalse(any('SEMANTIC_COVERAGE_GAP' in msg for msg in p.get('knowledgeDiagnostics', [])))

    def test_budget_not_confused_with_no_candidates_or_lifecycle(self):
        self.task()
        self.record('huge', 'geometry/units', 'Large rule ' * 200, compact={'summary': 'x' * 1000})
        p = self.projection(budget=128)
        self.assertEqual('budget', p['retrievalDiagnostics']['emptyPrimaryReason'])
        self.assertEqual(1, p['candidateRecords'])
        self.assertEqual(1, p['omitted']['contextBudget'])
        p = self.projection(task='no common words', scope=(), budget=128)
        # The task's declared scope is still used; explicit scope cannot be erased by an empty override.
        self.assertEqual('budget', p['retrievalDiagnostics']['emptyPrimaryReason'])

    def test_no_lifecycle_eligible_record_is_not_a_budget_or_classification_claim(self):
        self.task(scope=())
        self.record('old', 'geometry/units', 'Old rule.', lifecycle='historical')
        p = self.projection()
        self.assertEqual('no-lifecycle-eligible-records', p['retrievalDiagnostics']['emptyPrimaryReason'])
        self.assertEqual(1, p['omitted']['lifecycle'])
        self.assertFalse(any('CLASSIFICATION_GAP' in msg for msg in p['knowledgeDiagnostics']))


# Reuse fixture methods, do not rediscover its TestCase.
del ApplicabilityTests

if __name__ == '__main__':
    unittest.main()
