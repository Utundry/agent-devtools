"""Selective retrieval regressions inspired by dogfood 4.

These are independently specified minimal synthetic fixtures, not a reconstruction
of private Gipric documents. Preserve all prior MALA/UPK regression tests.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

import test_relevance_applicability as fixtures
from agent_devtools.core.lexical import LexicalCorpus, parse_profile
from agent_devtools.work.context_projection import projection_diagnostic
from agent_devtools.work.guidance import observe

PROFILE = {"version": 1, "primary": "ru", "languages": ["ru", "en"]}


def corpus(query, *texts, profile=PROFILE):
    p = parse_profile(profile)
    records = [{"id": str(i), "statement": text} for i, text in enumerate(texts)]
    return LexicalCorpus(p, query, records), records


class SelectiveLexicalTests(unittest.TestCase):
    def test_format_identifier_does_not_invent_web_share_evidence(self):
        c, rows = corpus("Web Share", "JPEG WebP", "Web Share copy link")
        self.assertEqual("rejected", c.record(rows[0]).admission)
        self.assertEqual("primary", c.record(rows[1]).admission)
        self.assertNotIn("web", parse_profile(PROFILE).terms("WebP"))
        exact, exact_rows = corpus("WebP", "JPEG WebP", "Web Share copy link")
        self.assertEqual("primary", exact.record(exact_rows[0]).admission)
        self.assertEqual("rejected", exact.record(exact_rows[1]).admission)

    def test_two_split_fragments_do_not_count_as_two_origins(self):
        c, rows = corpus("beforeUnloadHandler", "beforeUnloadWidget", "beforeUnloadHandler")
        weak = c.record(rows[0])
        self.assertEqual(1, len(weak.evidence))
        self.assertEqual("component", weak.evidence[0].channel)
        self.assertEqual("rejected", weak.admission)
        self.assertEqual("primary", c.record(rows[1]).admission)
        self.assertEqual("identifier", c.record(rows[1]).evidence[0].channel)

    def test_two_query_tokens_cannot_count_one_document_origin_twice(self):
        c, rows = corpus("dirty state", "dirtyStateHandler", "dirty state")
        self.assertEqual(1, len(c.record(rows[0]).evidence))
        self.assertEqual("rejected", c.record(rows[0]).admission)
        self.assertEqual("primary", c.record(rows[1]).admission)

    def test_stemming_collision_is_not_a_standalone_admission(self):
        c, rows = corpus("статьями", "может стать причиной", "работа со статьями")
        self.assertEqual("morphology", c.record(rows[0]).evidence[0].channel)
        self.assertEqual("rejected", c.record(rows[0]).admission)
        self.assertGreater(c.record(rows[1]).weight, c.record(rows[0]).weight)

    def test_corroborated_inflections_can_admit_without_exact_words(self):
        c, rows = corpus("сохранения галерей", "Сохранение галереи", *(["другие условия"]*8))
        match = c.record(rows[0])
        self.assertEqual("primary", match.admission)
        self.assertEqual("corroborated-morphological-phrase", match.admission_reason)
        self.assertEqual(0, match.exact)

    def test_alias_and_words_share_spans(self):
        profile = {**PROFILE, "overrides": {"lexicalAliases": {"editor-dirty": ["dirty state", "несохранённые изменения"]}}}
        c, rows = corpus("dirty state", "dirty state", "несохраненные изменения", profile=profile)
        for row in rows:
            match = c.record(row)
            self.assertEqual("primary", match.admission)
            self.assertEqual(1, len(match.evidence))
            self.assertEqual("alias", match.evidence[0].channel)
            self.assertEqual((0, 2), (match.evidence[0].query.start, match.evidence[0].query.end))

    def test_repeated_alias_does_not_add_its_constituent_words(self):
        profile = {**PROFILE, "overrides": {"lexicalAliases": {"editor-dirty": ["dirty state", "несохранённые изменения"]}}}
        c, rows = corpus("dirty state dirty state", "dirty state dirty state", profile=profile)
        self.assertEqual(1, len(c.record(rows[0]).evidence))
        self.assertEqual("alias", c.record(rows[0]).evidence[0].channel)

    def test_small_corpus_retains_corroborated_inflections(self):
        c, rows = corpus("сохранения галерей", "Сохранение галереи")
        self.assertEqual("primary", c.record(rows[0]).admission)

    def test_alias_cannot_cross_canonical_fields(self):
        profile = parse_profile({**PROFILE, "overrides": {"lexicalAliases": {"editor-dirty": ["dirty state", "несохранённые изменения"]}}})
        row = {"id":"a", "subject":"dirty", "statement":"state"}
        c = LexicalCorpus(profile, "несохранённые изменения", [row])
        self.assertFalse(c.record(row).declared_alias)
        self.assertEqual("rejected", c.record(row).admission)

    def test_repeated_exact_words_do_not_inflate_evidence(self):
        c, rows = corpus("галерея галерея галерея", "галерея "*80)
        self.assertEqual(1, len(c.record(rows[0]).evidence))
        self.assertEqual("rejected", c.record(rows[0]).admission)

    def test_no_hard_saturation_tie(self):
        query = "geometry radius angular contour spline triangle polygon tangent"
        c, rows = corpus(query, "geometry radius angular contour spline", query, *(["other"]*15))
        self.assertGreater(c.record(rows[1]).score, c.record(rows[0]).score)
        self.assertGreater(c.record(rows[0]).score, 30)
        self.assertLess(c.record(rows[1]).score, 60)

    def test_protected_frequent_domain_term_not_a_gate(self):
        profile = {**PROFILE, "overrides": {"protectedTerms": ["материал"]}}
        c, rows = corpus("материал галерея", "материал галерея", *(["материал обучение"]*20), profile=profile)
        self.assertGreaterEqual(c.weight("материал"), 1)
        self.assertEqual("primary", c.record(rows[0]).admission)
        self.assertTrue(all(c.record(row).admission == "rejected" for row in rows[1:]))

    def test_profile_weights_zero_cannot_invent_a_match(self):
        profile = {**PROFILE, "overrides": {"termWeights": {"галерея":0, "сохранение":0}}}
        c, rows = corpus("галерея сохранение", "галерея сохранение", profile=profile)
        self.assertEqual(0, len(c.record(rows[0]).evidence))
        self.assertEqual("rejected", c.record(rows[0]).admission)


class SelectiveProjectionTests(unittest.TestCase):
    setUp = fixtures.ApplicabilityTests.setUp
    write_config = fixtures.ApplicabilityTests.write_config
    write_policy = fixtures.ApplicabilityTests.write_policy
    task = fixtures.ApplicabilityTests.task
    record = fixtures.ApplicabilityTests.record
    projection = fixtures.ApplicabilityTests.projection
    ids = staticmethod(fixtures.ApplicabilityTests.ids)

    def enable(self, profile=PROFILE):
        self.config['languageProfile'] = profile
        self.write_config()

    def test_stage_decision_bonus_cannot_admit_one_weak_feature(self):
        self.task("Web Share publish public link", scope=())
        self.record("D-NOISE", "images/WebP", "WebP images publish", source=False)
        self.record("F-USE", "sharing", "Web Share publish public link", kind="finding", source=False)
        self.enable()
        p = self.projection()
        self.assertEqual("F-USE", p['knowledge'][0]['id'])
        self.assertNotIn("D-NOISE", self.ids(p))

    def test_full_identifier_independent_of_type(self):
        self.task("beforeUnloadHandler", scope=())
        self.record("F-IDENT", "editor", "beforeUnloadHandler saves guard state", kind="finding")
        self.record("D-NOISE", "other", "beforeUnloadWidget beforeUnloadCheck")
        self.enable()
        p = self.projection()
        self.assertIn("F-IDENT", self.ids(p))
        self.assertNotIn("D-NOISE", self.ids(p))
        diag = p['retrievalDiagnostics']['lexicalAnalysis']
        self.assertEqual(1, diag['lexicalAdmissionCounts']['primary'])
        self.assertEqual('complete-identifier', diag['selectedEvidence'][0]['reason'])
        self.assertEqual('D-NOISE', diag['rejectedExamples'][0]['id'])
        snap = projection_diagnostic(self.root, p['efficiency']['projectionId'])
        self.assertEqual(diag, snap['retrieval']['lexicalAnalysis'])

    def test_structural_and_explicit_references_survive_rejection(self):
        self.task("D-REF несвязанные термины", scope=('geometry/units',))
        self.record("D-REF", "independent", "Important exact constraint", kind="requirement")
        self.record("R-UNITS", "geometry/units", "Keep all units canonical", kind="requirement")
        self.record("D-HIST", "geometry/units", "Obsolete constraint", lifecycle="historical")
        self.enable()
        p = self.projection(budget=1400)
        self.assertEqual({'D-REF', 'R-UNITS'}, self.ids(p))
        self.assertTrue(all(r['mode']=='full' for r in p['knowledge']))
        self.assertFalse(p['deliveryDiagnostics']['undeliveredConstraints'])

    def test_local_linkage_opportunity_only_targets_selected_unlinked_record(self):
        self.task("gallery save receipt", scope=())
        self.record("D-UNLINKED", "gallery", "gallery save receipt", source=False)
        self.record("D-LINKED", "geometry/units", "unrelated units", source=False)
        self.enable()
        p = self.projection()
        self.assertEqual(1, p['knowledgeLinkage']['linkedRecords'])
        self.assertEqual(['D-UNLINKED'], p['knowledgeLinkage']['selectedWithoutKnownLinks'])
        self.assertTrue(any('knowledge:D-UNLINKED' in s for s in p['knowledgeDiagnostics']))
        self.assertFalse(any('Linkage opportunity: knowledge:D-LINKED' in s for s in p['knowledgeDiagnostics']))

    def test_guidance_names_observed_terms_and_dedupes(self):
        facts = {'mode':'project-profile', 'lowDiscriminationTerms':['сценарии','результаты']}
        first = observe(self.root, stage='begin', task={'taskId':'t1'}, lexical_diagnostics=facts)
        hint = next(h for h in first['hints'] if h['id']=='language.common-terms')
        self.assertIn('сценарии', hint['message'])
        self.assertIn('same query/corpus', hint['message'])
        second = observe(self.root, stage='begin', task={'taskId':'t1'}, lexical_diagnostics=facts)
        self.assertNotIn('language.common-terms', {h['id'] for h in second['hints']})

    def test_scope_and_revision_unchanged_on_profile_update(self):
        self.config['knowledgeSources'] = {'markdown': {'include':['docs/**/*.md']}}
        self.write_config()
        self.task("D-TEST gallery save", scope=())
        self.record("D-TEST", "gallery", "gallery save", kind="requirement")
        before = self.projection()
        self.enable()
        after = self.projection()
        self.assertEqual(before['knowledgeRevisionFingerprint'], after['knowledgeRevisionFingerprint'])
        self.assertEqual(before['scope'], after['scope'])
        self.assertEqual(before['knowledge'][0]['revisionRef'], after['knowledge'][0]['revisionRef'])


class IndependentCorpusTests(unittest.TestCase):
    """Two small frozen corpora. Required/optional IDs are declared before
    execution, not inferred from the ranker. Not an original Gipric replay.
    """
    def test_fixed_corpora_required_and_noise(self):
        data = json.loads((Path(__file__).parent / 'fixtures/selective_retrieval_corpora.json').read_text(encoding='utf-8'))
        misses, noise = [], []
        for domain, fixture in data.items():
            for qid, query, required, optional in fixture['queries']:
                with self.subTest(domain=domain, query=qid):
                    instance = fixtures.ApplicabilityTests()
                    instance.setUp()
                    try:
                        instance.policy.pop('knowledgeRelevance')
                        instance.write_policy()
                        instance.config['languageProfile'] = PROFILE
                        instance.write_config()
                        instance.task(query, scope=())
                        for ident, subject, text, kind in fixture['rows']:
                            instance.record(ident, subject, text, kind=kind)
                        p = instance.projection(dedup_threshold=1)
                        ids = instance.ids(p) | instance.ids(p, 'possiblyRelated')
                        misses.extend((domain, qid, x) for x in set(required) - ids)
                        noise.extend((domain, qid, x) for x in ids - set(required) - set(optional))
                    finally:
                        instance.doCleanups()
        self.assertFalse(misses)
        # Bounded regression fixture, not a universal precision guarantee.
        self.assertLessEqual(len(noise), 1, noise)


if __name__ == '__main__':
    unittest.main()
