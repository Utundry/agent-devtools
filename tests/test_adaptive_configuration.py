"""APC: decisions are version-bound, locks pin values, comparison is preview-only."""
from __future__ import annotations

from copy import deepcopy
import argparse
import contextlib
import io
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_relevance_applicability as fixtures
from agent_devtools.core.best_practices import PRACTICES, review, remember_review
from agent_devtools.core.configuration import (ConfigurationError, pin, read_config,
    require_locks, lock_status, preserve_for_replacement)
from agent_devtools.core.configuration_cli import compare_profiles, compare_queries, configure, main
from agent_devtools.check.config import load_check_config, CheckConfigError
from agent_devtools.profiles import set_profile, ProfileError
from agent_devtools.work.guidance import observe
from agent_devtools.work.context_projection import prepare_context, why_selected

PROFILE = {"primary": "ru", "languages": ["ru", "en"]}


class AdaptiveConfigurationTests(unittest.TestCase):
    setUp = fixtures.ApplicabilityTests.setUp
    write_config = fixtures.ApplicabilityTests.write_config
    write_policy = fixtures.ApplicabilityTests.write_policy
    task = fixtures.ApplicabilityTests.task
    record = fixtures.ApplicabilityTests.record

    def load(self):
        self.config = read_config(self.root)
        return self.config

    def hint(self, task="one", **kw):
        return observe(self.root, stage="begin", task={"taskId": task},
                       lexical_diagnostics={"mode": "legacy", "mixedScriptEvidence": True}, **kw)

    def test_catalogue_is_local_and_advice_never_writes_project_configuration(self):
        before = (self.root / "agent-tools.json").read_bytes()
        report = self.hint()
        hint = next(h for h in report["hints"] if h["id"] == "language.profile-opportunity")
        self.assertIn('config compare --language-profile', hint['message'])
        self.assertEqual('BP-LANGUAGE-001', hint['practice']['id'])
        self.assertEqual(before, (self.root / "agent-tools.json").read_bytes())
        self.assertEqual(10, len(PRACTICES))
        self.assertFalse(self.hint()['hints'])

    def test_revision_and_observation_bound_exception_survives_new_task(self):
        hint = self.hint()['hints'][0]['practice']
        remember_review(self.root, hint['id'], revision=hint['revision'],
                        observation_fingerprint=hint['observationFingerprint'], disposition='exception', reason='No improvement on project fixtures')
        self.assertNotIn('language.profile-opportunity', {h['id'] for h in self.hint('two')['hints']})
        with patch.dict(PRACTICES['BP-LANGUAGE-001'], {'revision': 2}):
            self.assertIn('language.profile-opportunity', {h['id'] for h in self.hint('three')['hints']})
        rows = review(self.root)['practices']
        self.assertEqual('exception', next(r for r in rows if r['id']=='BP-LANGUAGE-001')['reviewed']['disposition'])

    def test_absence_lock_suppresses_recommendation_and_conflict_is_not_adopted(self):
        pin(self.root, file='agent-tools.json', pointer='/languageProfile', authority='project', reason='Legacy verified for this project')
        self.assertNotIn('language.profile-opportunity', {h['id'] for h in self.hint()['hints']})
        self.load()['languageProfile'] = PROFILE
        self.write_config()
        self.assertEqual('conflict', lock_status(self.root)[0]['status'])
        with self.assertRaises(ConfigurationError):
            require_locks(self.root)
        with self.assertRaises(CheckConfigError):
            load_check_config(self.root)

    def test_user_lock_requires_explicit_approval_and_rejects_repin(self):
        with self.assertRaises(ConfigurationError):
            pin(self.root, file='agent-tools.json', pointer='/work/profile', authority='user', reason='User preference')
        pin(self.root, file='agent-tools.json', pointer='/work/profile', authority='user', reason='User preference', user_approved=True)
        with self.assertRaises(ConfigurationError):
            pin(self.root, file='agent-tools.json', pointer='/work/profile', authority='project', reason='Replace lock')
        with self.assertRaises(ProfileError):
            set_profile(self.root, 'development')
        self.assertEqual('research', read_config(self.root)['work']['profile'])

    def test_partial_lock_does_not_prevent_unrelated_tuning(self):
        self.config['languageProfile'] = deepcopy(PROFILE)
        self.write_config()
        pin(self.root, file='agent-tools.json', pointer='/languageProfile/primary', authority='project', reason='Established language')
        self.load()['languageProfile']['overrides'] = {'termWeights': {'галерея': 1.5}}
        self.write_config()
        require_locks(self.root)
        self.assertEqual('partial', next(r for r in review(self.root)['practices'] if r['id']=='BP-LANGUAGE-001')['lockScope'])
        report = observe(self.root, stage='begin', task={'taskId':'t'}, lexical_diagnostics={'lowDiscriminationTerms':['галерея']})
        self.assertIn('language.common-terms', {h['id'] for h in report['hints']})

    def test_policy_lock_and_alternate_check_config(self):
        pin(self.root, file='agent-check.policy.json', pointer='/sources', authority='project', reason='Verified coverage')
        self.policy['sources'] = []
        self.write_policy()
        with self.assertRaises(CheckConfigError):
            load_check_config(self.root)
        self.policy['sources'] = [{'patterns':['src/**'], 'impact':['materializer']}]
        self.write_policy()
        require_locks(self.root)
        other = self.root/'alternate.json'
        changed = deepcopy(self.load()); changed['check']['policy'] = 'alternate-policy.json'
        other.write_text(json.dumps(changed), encoding='utf-8')
        with self.assertRaises(CheckConfigError):
            load_check_config(self.root, other)

    def test_no_root_or_array_index_or_lock_metadata_pins(self):
        for pointer in ('', '/configurationLocks', '/check/suiteOrder/0', '/check/~x'):
            with self.subTest(pointer=pointer), self.assertRaises(ConfigurationError):
                pin(self.root, file='agent-tools.json', pointer=pointer, authority='project', reason='invalid')

    def test_force_replacement_preserves_decisions_and_language_and_rejects_lock_change(self):
        self.config['languageProfile'] = deepcopy(PROFILE)
        self.config['practiceDecisions'] = {'BP-LANGUAGE-001': {'revision':1,'disposition':'exception','reason':'example'}}
        self.write_config()
        pin(self.root, file='agent-tools.json', pointer='/check/suiteOrder', authority='project', reason='Verified suite list')
        old = self.load()
        template = deepcopy(old)
        for key in ('configurationLocks','practiceDecisions','languageProfile'):
            del template[key]
        replacement = preserve_for_replacement(self.root, {'agent-tools.json':template})['agent-tools.json']
        self.assertEqual(old, replacement)
        template['check']['suiteOrder'] = []
        with self.assertRaises(ConfigurationError):
            preserve_for_replacement(self.root, {'agent-tools.json':template})
        self.assertEqual(old, read_config(self.root))

    def test_workspace_specialization_honors_pinned_work_profile(self):
        from agent_devtools.bootstrap import set_workspace_profile, BootstrapError
        self.config['work'] = {'profile':'general'}
        self.write_config()
        pin(self.root, file='agent-tools.json', pointer='/work/profile', authority='project', reason='Workspace role')
        with self.assertRaises(BootstrapError):
            set_workspace_profile(self.root, 'research')
        self.assertEqual('general', read_config(self.root)['work']['profile'])

    def test_scoped_id_uses_active_exact_identity(self):
        self.config["languageProfile"] = PROFILE
        self.write_config()
        self.record("D-INDEX", "catalog", "Retain the source documents.", source=False)
        self.record("D-INDEX-OTHER", "policy", "Only approved credentials.", source=False)
        self.record("D-RETIRED", "legacy", "Historical decision.", lifecycle="superseded", source=False)
        result = prepare_context(self.root, task="Build fixtures", scope=["D-INDEX", "D-RETIRED"], preview=True)
        self.assertEqual(["D-INDEX"], [r["id"] for r in result["knowledge"]])
        self.assertIn("reference:explicit-id", result["knowledge"][0]["reason"])

    def test_registered_source_and_control_set(self):
        self.config.update(languageProfile=PROFILE, knowledgeSources={"markdown": {"include": ["docs/*.md"]}})
        self.write_config()
        path = self.root / "docs" / "workspace-index.md"
        path.parent.mkdir()
        def section(i):
            meta = dict(id=f"D-ITEM-{i}", kind="constraint", status="active", subject=f"project.storage.rule{i}")
            return f"# Rule {i}\n<!-- knowledge: {json.dumps(meta)} -->\n\n" + "Retain canonical data. " * 60 + "\n"
        path.write_text("".join(section(i) for i in range(7)), encoding="utf-8")
        profile = self.root / "profile.json"
        profile.write_text(json.dumps(PROFILE))
        parser = argparse.ArgumentParser()
        configure(parser)
        args = parser.parse_args(["compare", "--language-profile", str(profile), "--json",
                                  "--query", "Implement first stage of docs/workspace-index.md",
                                  "--query", "Реализовать этап `./docs/workspace-index.md`.",
                                  "--query", "Print invoices", "--watch", "D-ITEM-3", "--watch", "D-UNKNOWN"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(0, main(self.root, args))
        results = json.loads(out.getvalue())["queries"]
        self.assertEqual(3, len(results))
        for result in results[:2]:
            self.assertEqual(result["before"], result["after"])
            self.assertEqual(7, len(result["before"]["primary"]))
            self.assertLessEqual(result["before"]["estimatedTokens"], 1400)
            watched = result["before"]["watched"]
            self.assertEqual("delivered-primary", watched["D-ITEM-3"]["outcome"])
            self.assertIn("path:markdown-source+30", watched["D-ITEM-3"]["directReferences"])
            self.assertEqual("unobserved", watched["D-UNKNOWN"]["outcome"])
        self.assertEqual([], results[-1]["after"]["primary"])
        self.assertEqual("not-admitted", results[-1]["after"]["watched"]["D-ITEM-3"]["outcome"])
        for query in ("other/docs/workspace-index.md", "docs/workspace-index.md.bak", "workspace-index.md"):
            self.assertFalse(prepare_context(self.root, task=query, preview=True)["knowledge"])
        self.assertFalse((self.root / ".agent-work" / "last-context-projection.json").exists())

    def test_comparison_rejects_corpus_changes_between_queries(self):
        def changed(*args, **kwargs):
            result = compare_profiles(*args, **kwargs)
            self.record("D-EXTRA", "catalog", "Extra policy.", source=False)
            return result
        with patch("agent_devtools.core.configuration_cli.compare_profiles", side_effect=changed):
            with self.assertRaisesRegex(ConfigurationError, "changed across queries"):
                compare_queries(self.root, PROFILE, queries=["first", "second"], watch=[])

    def test_cases_score_after_selection_and_separate_negative_controls(self):
        self.task("old query", scope=())
        self.record("D-GALLERY", "gallery", "Сохранение галереи", source=False)
        cases = self.root / "cases.json"
        cases.write_text(json.dumps([
            {"query": "сохранения галерей", "expect": ["D-GALLERY"]},
            {"query": "unrelated", "expect": ["D-GALLERY"]},
            {"query": "weather", "expect": []},
            {"query": "D-GALLERY", "expect": []},
        ]))
        profile = self.root / "profile.json"
        profile.write_text(json.dumps(PROFILE))
        parser = argparse.ArgumentParser()
        configure(parser)
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        for mode in (["--current"], ["--language-profile", str(profile)]):
            args = parser.parse_args(["compare", *mode, "--cases", str(cases), "--json"])
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(0, main(self.root, args))
            data = json.loads(out.getvalue())
            side = "current" if args.current else "before"
            self.assertEqual(dict(positive=2, matched=0, negative=2, empty=1), data["caseTotals"][side])
            self.assertEqual(["D-GALLERY"], data["queries"][1][side]["missingPrimary"])
            if not args.current:
                self.assertEqual(1, data["caseTotals"]["after"]["matched"])
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_cases_report_partial_regressions_and_related_noise(self):
        from agent_devtools.core.configuration_cli import _evaluate_cases
        report = {"queries": [
            {"before": {"primary": ["A"], "related": []}, "after": {"primary": ["B"], "related": ["A"]}},
            {"before": {"primary": [], "related": []}, "after": {"primary": [], "related": ["B"]}},
        ]}
        _evaluate_cases(report, [{"expect": ["A", "B"]}, {"expect": []}], ("before", "after"))
        self.assertEqual(["A"], report["queries"][0]["lostExpected"])
        self.assertEqual(0, report["caseTotals"]["after"]["matched"])
        self.assertEqual(0, report["caseTotals"]["after"]["empty"])

    def test_cases_reject_ambiguous_expectations(self):
        parser = argparse.ArgumentParser()
        configure(parser)
        path = self.root / "cases.json"
        args = parser.parse_args(["compare", "--current", "--cases", str(path)])
        for rows in ([], [{"query": "x"}], [{"query": "x", "expect": "D-X"}],
                     [{"query": "x", "expect": ["A", "A"]}], [{"query": "x", "expect": []}] * 33):
            path.write_text(json.dumps(rows))
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(2, main(self.root, args))

    def test_comparison_does_not_write_configuration_or_managed_projection(self):
        self.task('сохранения галерей', scope=())
        self.record('D-GALLERY','gallery','Сохранение галереи',source=False)
        prepare_context(self.root, task='old query', stage='planning')
        before = {p.relative_to(self.root).as_posix():p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        baseline = compare_queries(self.root, None, current_only=True, queries=["D-GALLERY", "unrelated"],
                                   watch=["D-GALLERY"])
        self.assertEqual([["D-GALLERY"], []], [q["current"]["primary"] for q in baseline["queries"]])
        self.assertNotIn("after", baseline["queries"][0])
        comparison = compare_profiles(self.root, PROFILE, query='сохранения галерей')
        after = {p.relative_to(self.root).as_posix():p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(before, after)
        self.assertFalse(comparison['publishesProjection'])
        self.assertEqual(['D-GALLERY'], comparison['added'])
        self.assertEqual(comparison['before']['comparisonCorpusFingerprint'], comparison['after']['comparisonCorpusFingerprint'])

    def test_stale_review_cannot_be_recorded(self):
        hint = self.hint()['hints'][0]['practice']
        self.load()['languageProfile'] = PROFILE
        self.write_config()
        with self.assertRaisesRegex(ConfigurationError, 'observation changed'):
            remember_review(self.root, hint['id'], revision=hint['revision'],
                            observation_fingerprint=hint['observationFingerprint'], disposition='exception', reason='old observation')

    def test_invalid_language_profile_can_be_compared_with_corrected_candidate(self):
        self.config['languageProfile'] = {'primary': 42}
        self.write_config()
        comparison = compare_profiles(self.root, PROFILE, query='сохранение галереи')
        self.assertEqual({'primary': 42}, read_config(self.root)['languageProfile'])
        self.assertTrue(any('language' in n.lower() for n in comparison['before']['knowledgeDiagnostics']))

    def test_comparison_candidate_lock_conflict_is_explicit(self):
        pin(self.root, file='agent-tools.json', pointer='/languageProfile', authority='project', reason='Pinned absence')
        comparison = compare_profiles(self.root, PROFILE, query='gallery')
        self.assertEqual('conflict', comparison['candidateLockConflicts'][0]['status'])
        self.assertNotIn('languageProfile', read_config(self.root))

    def test_observed_unknown_path_guidance_preserves_fail_safe(self):
        report = {'selection': {'sourceClassification': {'public/app.css': ['unknown']}}, 'checks': {}}
        result = observe(self.root, stage='complete', task={'taskId':'one'}, verification_report=report)
        row = next(h for h in result['hints'] if h['id']=='configuration.unknown-paths')
        self.assertEqual('BP-IMPACT-001', row['practice']['id'])
        self.assertIn('public/app.css', row['message'])
        self.assertIn('ensure real test coverage', row['message'])


class ConstraintDisclosureTests(unittest.TestCase):
    setUp = fixtures.ApplicabilityTests.setUp
    write_config = fixtures.ApplicabilityTests.write_config
    write_policy = fixtures.ApplicabilityTests.write_policy
    record = fixtures.ApplicabilityTests.record
    task = fixtures.ApplicabilityTests.task

    def enable(self):
        self.config['languageProfile'] = PROFILE
        self.write_config()

    def test_exact_identifier_prioritized_under_budget_and_visible(self):
        self.enable()
        self.task('invoice document.number draft local fields calculations amounts', scope=())
        self.record('D-IDENT', 'numbering', 'Introductory detail '*20 + 'Use document.number as the canonical input.',source=False)
        for i in range(10):
            self.record('D-NOISE-'+str(i), 'invoice/'+str(i), 'invoice draft local fields calculations amounts '+str(i),source=False)
        for i in range(25):
            self.record('D-OTHER-'+str(i), 'storage/'+str(i), 'filesystem storage cleanup '+str(i), source=False)
        result = prepare_context(self.root, budget=190, dedup_threshold=1)
        self.assertEqual('D-IDENT', result['knowledge'][0]['id'])
        self.assertIn('document.number', result['knowledge'][0]['summary'])
        self.assertEqual('delivered-primary', why_selected(self.root,'D-IDENT')['outcome']['outcome'])
        outcomes = result['retrievalDiagnostics']['candidateOutcomes']
        omitted = next(r for r in outcomes if r['outcome']=='primary-budget')
        self.assertEqual('primary-budget', why_selected(self.root,omitted['id'])['outcome']['outcome'])

    def test_authored_qualifiers_are_not_deduped_or_silently_truncated(self):
        self.enable(); self.task('invoice fields change', scope=())
        statement='invoice fields change. '+('Details. '*100)+'Only before signing.'
        compact={'summary':'Invoice fields','constraints':['Only before signing.'], 'exceptions':['No edit after signing.'],
                 'statementSha256':hashlib.sha256(statement.encode()).hexdigest()}
        self.record('D-ONE','invoice fields',statement,compact=compact,source=False)
        self.record('D-TWO','invoice fields',statement,compact={**compact,'constraints':['No issue after voiding.']},source=False)
        result = prepare_context(self.root, budget=1400)
        self.assertEqual({'D-ONE','D-TWO'}, {r['id'] for r in result['knowledge']})
        self.assertFalse(result['deliveryDiagnostics']['undeliveredDeclaredQualifiers'])
        self.assertEqual(['Only before signing.'], next(r for r in result['knowledge'] if r['id']=='D-ONE')['constraints'])
        small = prepare_context(self.root, budget=128)
        self.assertTrue(small['deliveryDiagnostics']['undeliveredDeclaredQualifiers'])

    def test_unreviewed_cue_not_claimed_complete_and_stale_qualifiers_not_repeated(self):
        self.enable(); self.task('invoice fields change', scope=())
        self.record('D-CUE','invoice fields','invoice fields change. '+('details '*80)+'important constraint',source=False)
        self.record('D-STALE','invoice fields','invoice fields change. '+('more '*80),compact={'summary':'Old','constraints':['STALE ONLY'],'statementSha256':'0'*64},source=False)
        result = prepare_context(self.root, budget=1400, dedup_threshold=1)
        self.assertIn('D-CUE',result['deliveryDiagnostics']['unreviewedCues'])
        self.assertIn('D-STALE',result['deliveryDiagnostics']['undeliveredDeclaredQualifiers'])
        self.assertNotIn('STALE ONLY',json.dumps(result['knowledge']))
        self.assertEqual('not-inferred',result['deliveryDiagnostics']['semanticCompleteness'])
