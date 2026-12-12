"""Synthetic multilingual retrieval regression fixtures, not a Gipric replay."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_relevance_applicability as fixtures
from agent_devtools.bootstrap import (initial_language_profile, build_plan,
    bootstrap_neutral_workspace, specialize_development_workspace, BootstrapError)
from agent_devtools.core.lexical import LexicalCorpus, parse_profile, LexicalProfileError
from agent_devtools.work.context_projection import projection_diagnostic
from agent_devtools.work.guidance import observe
from agent_devtools.work.relevance_shadow import ScopeMapping
from agent_devtools.check.policy import load_policy

RAW = {"version": 1, "primary": "ru", "languages": ["ru", "en"]}

class LexicalProfileTests(unittest.TestCase):
    def test_russian_inflections_and_mixed_unicode(self):
        p = parse_profile(RAW)
        for group in (("сохранение", "сохранения", "сохранению", "сохранений"),
                      ("галерея", "галереи", "галерей"), ("материал", "материала", "материалов"),
                      ("уведомление", "уведомлений"), ("несохранённые", "несохраненных")):
            with self.subTest(group=group):
                self.assertEqual(1, len({p.normalize(w) for w in group}))
        self.assertEqual(p.normalize("ещё"), p.normalize("еще"))
        self.assertEqual(p.terms("Cafe\u0301"), p.terms("Café"))

    def test_identifier_components_and_complete_tokens(self):
        p = parse_profile(RAW)
        terms = p.terms("beforeUnloadHandler ImagePreparation::profiles article-gallery.js dirty_state")
        for term in ("before", "unload", "handler", "beforeunloadhandler", "image", "preparation", "article", "gallery", "article-gallery.js", "dirty_state"):
            self.assertIn(term, terms)

    def test_project_delta_preserves_domain_word_and_suppresses_boilerplate(self):
        p = parse_profile({**RAW, "overrides": {"stopWords": {"add": ["сценарии"], "remove": ["change"]},
                           "protectedTerms": ["проект"], "termWeights": {"галерея": 1.5}}})
        self.assertIn("change", p.terms("changes"))
        self.assertIn("проект", p.terms("проект"))
        self.assertFalse(p.terms("сценариев"))
        self.assertEqual(1.5, p.weights[p.normalize("галерей")])
        self.assertNotEqual(p.fingerprint, parse_profile(RAW).fingerprint)

    def test_unsupported_language_uses_unicode_without_english_pack(self):
        p = parse_profile({"primary": "fr", "languages": ["fr"]})
        self.assertEqual((), p.packs)
        self.assertIn("the", p.terms("the"))
        self.assertIn("galeries", p.terms("galeries"))

    def test_invalid_profiles_are_rejected(self):
        for raw in ({**RAW, "primary": "fr"}, {**RAW, "overrides": {"termWeights": {"x": float('nan')}}},
                    {**RAW, "overrides": {"stopWords": {"add": ["галерея"], "remove": ["галерей"]}}},
                    {**RAW, "overrides": {"protectedTerms": ["two words"]}}):
            with self.subTest(raw=raw), self.assertRaises(LexicalProfileError):
                parse_profile(raw)

    def test_frequency_based_on_documents_not_occurrences_and_exact_priority(self):
        docs = [{"id": str(i), "statement": "результаты сценарии " * 20 + ("галерея" if i == 0 else "")} for i in range(20)]
        p = parse_profile(RAW)
        c = LexicalCorpus(p, "результат сценарий галерея", docs)
        self.assertEqual(20, c.df[p.normalize("результат")])
        self.assertEqual(1, c.df[p.normalize("галерея")])
        self.assertGreater(c.weight(p.normalize("галерея")), c.weight(p.normalize("результат")))
        self.assertGreater(c.match("галерея").weight, c.match("галерей").weight)
        self.assertFalse(c.match("результаты сценарии").meaningful)

class MultilingualProjectionTests(unittest.TestCase):
    setUp = fixtures.ApplicabilityTests.setUp
    write_config = fixtures.ApplicabilityTests.write_config
    write_policy = fixtures.ApplicabilityTests.write_policy
    task = fixtures.ApplicabilityTests.task
    record = fixtures.ApplicabilityTests.record
    projection = fixtures.ApplicabilityTests.projection
    ids = staticmethod(fixtures.ApplicabilityTests.ids)

    def enable(self, raw=RAW):
        self.config['languageProfile'] = raw
        self.write_config()

    def test_common_terms_no_longer_win_and_morphology_recovers_record(self):
        self.task('Исправить реальные сценарии результаты сохранения галерей', scope=())
        self.record('D-081', 'gipric.article-gallery.runtime', 'Сохранение галереи проверяет неизменность редакций.')
        for i in range(15):
            self.record('N-%03d' % i, 'unrelated/%d' % i, f'Реальные сценарии результаты обучения {i}.', source=False)
        baseline = self.projection(dedup_threshold=1)
        self.assertNotIn('D-081', self.ids(baseline))
        self.enable()
        p = self.projection(dedup_threshold=1)
        self.assertIn('D-081', self.ids(p))
        self.assertFalse(any(row['id'].startswith('N-') for row in p['knowledge']))
        diag = p['retrievalDiagnostics']['lexicalAnalysis']
        self.assertEqual(16, diag['corpusRecords'])
        self.assertTrue(diag['lowDiscriminationTerms'])
        snapshot = projection_diagnostic(self.root, p['efficiency']['projectionId'])
        self.assertEqual(diag, snapshot['retrieval']['lexicalAnalysis'])

    def test_alias_declared_cross_language_morphology(self):
        self.task('Проверка сохранения галерей', scope=())
        self.policy['knowledgeRelevance']['queryAliases'] = {'сохранение галереи': ['geometry/units']}
        self.write_policy()
        self.record('REQ-01', 'geometry/units', 'Store every physical unit canonically.', kind='requirement')
        self.assertNotIn('REQ-01', self.ids(self.projection()))
        self.enable()
        p = self.projection()
        self.assertIn('REQ-01', self.ids(p))
        self.assertEqual([], p['scope'])
        self.assertEqual('normalized', p['retrievalDiagnostics']['aliasMatches'][0]['match'])
        self.assertIn('applicability:direct', p['knowledge'][0]['reason'])

    def test_ambiguous_stemmed_alias_does_not_infer_scope(self):
        self.policy['knowledgeRelevance']['queryAliases'] = {'галерея': ['geometry/units'], 'галереи': ['inventory']}
        self.write_policy()
        policy = load_policy(self.root / 'agent-check.policy.json')
        mapping = ScopeMapping(policy, policy.knowledge_relevance)
        language = parse_profile(RAW)
        self.assertEqual([], mapping.match_query_aliases('галерей', language=language))
        self.assertEqual(['geometry/units'], mapping.match_query_aliases('галерея', language=language)[0]['scopes'])

    def test_lexical_alias_bridges_languages_without_component_registry(self):
        self.task('Исправить защиту несохранённых изменений', scope=())
        self.policy.pop('knowledgeRelevance')
        self.write_policy()
        self.record('D-101', 'editor/dirty-state', 'beforeUnloadHandler should preserve the editor state. '*20)
        before = self.projection()
        self.assertNotIn('D-101', self.ids(before))
        self.enable({**RAW, 'overrides': {'lexicalAliases': {'unsaved-changes': [
            'несохранённые изменения', 'beforeUnloadHandler', 'unsaved changes']}}})
        after = self.projection()
        self.assertIn('D-101', self.ids(after))
        self.assertEqual('cue', after['knowledge'][0]['mode'])
        self.assertTrue(any('alias:unsaved-changes' in reason for reason in after['knowledge'][0]['reason']))
        self.assertEqual([], after['scope'])
        self.assertEqual([], after['retrievalDiagnostics']['aliasScopesUsed'])

    def test_conflicting_lexical_alias_groups_fail_validation(self):
        with self.assertRaises(LexicalProfileError):
            parse_profile({**RAW, 'overrides': {'lexicalAliases': {
                'gallery': ['галерея', 'gallery'], 'other': ['галерей', 'other']}}})

    def test_guidance_is_observed_deduped_and_tunable(self):
        self.task('сохранение галереи', scope=())
        self.record('D-081', 'gipric.gallery', 'Сохранение галереи.')
        result = self.projection()
        diagnostic = result['retrievalDiagnostics']['lexicalAnalysis']
        self.assertTrue(diagnostic['mixedScriptEvidence'])
        task = {'taskId': 'one-task'}
        first = observe(self.root, stage='begin', task=task, lexical_diagnostics=diagnostic)
        self.assertIn('language.profile-opportunity', {h['id'] for h in first['hints']})
        second = observe(self.root, stage='begin', task=task, lexical_diagnostics=diagnostic)
        self.assertNotIn('language.profile-opportunity', {h['id'] for h in second['hints']})
        self.config['guidance'] = {'overrides': {'language.common-terms': {'enabled': False}}}
        self.write_config()
        muted = observe(self.root, stage='begin', task=task, lexical_diagnostics={'lowDiscriminationTerms': ['сценарии']})
        self.assertNotIn('language.common-terms', {h['id'] for h in muted['hints']})

    def test_explicit_references_and_scopes_independent_of_zero_weights(self):
        self.task('D-091 галерея', scope=('geometry/units',))
        self.record('D-091', 'misc', 'An exact reference must survive.', kind='requirement')
        self.record('REQ-02', 'geometry/units', 'This requirement is independent of the language.', kind='requirement')
        before = self.projection()
        self.enable({**RAW, 'overrides': {'termWeights': {'галерея': 0}}})
        after = self.projection()
        self.assertTrue({'D-091', 'REQ-02'} <= self.ids(after))
        by_id = {r['id']: r for r in after['knowledge']}
        self.assertIn('reference:explicit-id', by_id['D-091']['reason'])
        self.assertIn('applicability:direct', by_id['REQ-02']['reason'])
        self.assertEqual([], after['retrievalDiagnostics']['aliasMatches'])
        self.assertEqual({r['id']: r.get('revisionRef') for r in before['knowledge']}, {r['id']: r.get('revisionRef') for r in after['knowledge']})

    def test_invalid_profile_warns_and_preserves_legacy_retrieval(self):
        self.task('D-091', scope=())
        self.record('D-091', 'misc', 'Exact reference.', kind='requirement')
        before = self.projection()
        self.enable({**RAW, 'primary': 'invalid'})
        after = self.projection()
        self.assertEqual(self.ids(before), self.ids(after))
        self.assertEqual('legacy-fallback', after['retrievalDiagnostics']['lexicalAnalysis']['mode'])
        self.assertTrue(any(x.startswith('LANGUAGE_PROFILE_INVALID:') for x in after['knowledgeDiagnostics']))

    def test_lifecycle_not_counted_and_project_tuning_is_immediate(self):
        self.task('галерея сохранение', scope=())
        self.record('D-081', 'gipric.gallery', 'Сохранение галереи.', source=False)
        self.record('OLD-01', 'historical', 'Сохранение галереи.', lifecycle='historical')
        self.enable()
        before = self.projection()
        self.assertEqual(1, before['retrievalDiagnostics']['lexicalAnalysis']['corpusRecords'])
        self.enable({**RAW, 'overrides': {'stopWords': {'add': ['галерея', 'сохранение']}}})
        after = self.projection()
        self.assertFalse(after['knowledge'])
        self.assertNotEqual(before['retrievalDiagnostics']['lexicalAnalysis']['fingerprint'], after['retrievalDiagnostics']['lexicalAnalysis']['fingerprint'])

class LanguageBootstrapTests(unittest.TestCase):
    def test_explicit_plan_and_existing_override_preserved_on_specialization(self):
        root_source = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = initial_language_profile('ru', ['en'])
            self.assertEqual(RAW, raw)
            plan = build_plan(root, preset_id='python-stdlib', source_root=root_source, language_profile=raw)
            self.assertEqual(raw, plan['languageProfile'])
            self.assertFalse((root / 'agent-tools.json').exists())
            bootstrap_neutral_workspace(root, source_root=root_source, language_profile=raw)
            path = root / 'agent-tools.json'
            data = json.loads(path.read_text())
            data['languageProfile']['overrides'] = {'protectedTerms': ['материал']}
            path.write_text(json.dumps(data), encoding='utf-8')
            specialize_development_workspace(root, 'python-stdlib', source_root=root_source)
            after = json.loads(path.read_text())
            self.assertEqual(data['languageProfile'], after['languageProfile'])
            with self.assertRaises(BootstrapError):
                build_plan(root, preset_id='python-stdlib', source_root=root_source, language_profile=initial_language_profile('en'))

    def test_no_locale_guess(self):
        with patch.dict('os.environ', {'LANG': 'ru_RU.UTF-8'}):
            self.assertIsNone(initial_language_profile(None))
        with self.assertRaises(BootstrapError):
            initial_language_profile(None, ['ru'])

if __name__ == '__main__':
    unittest.main()
