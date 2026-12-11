"""UPK-5/6: portable sources, explicit criterion revisions and guidance tuning."""
from __future__ import annotations

import argparse
import contextlib
import copy
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from agent_devtools.core.hashing import stable_fingerprint
from agent_devtools.handoff import HandoffError, create_handoff, inspect_handoff, resume_handoff
from agent_devtools.work.cli import configure_begin_parser, main_begin, configure_work_parser, main_work
from agent_devtools.work.context_recovery import rehydrate
from agent_devtools.work.context_residency import retain_knowledge
from agent_devtools.work.context_units import resolve_unit
from agent_devtools.work.guidance import observe, status
from agent_devtools.work.history_transfer import guard_knowledge_coverage, HistoryTransferError
from agent_devtools.work.knowledge import knowledge_snapshot, verify_knowledge_snapshot, knowledge_fingerprint, KnowledgeError
from agent_devtools.work.knowledge_inventory import project_inventory
from agent_devtools.work.state import start_task, align_task
from agent_devtools.work.verification import record_verification, run_verification_command, latest_verification, VerificationError


class ContinuityGuidanceTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name)
        self.root = self.base / 'source'
        self.root.mkdir()
        self.target = self.base / 'target'
        self.target.mkdir()
        self.config = {'version': 1, 'work': {'profile': 'general'}, 'runtimeUpdate': {'mode': 'off'},
                       'knowledgeSources': {'markdown': {'include': ['docs/**/*.md']}}}
        self.write_config()
        self.doc(self.section())

    def write_config(self):
        (self.root / 'agent-tools.json').write_text(json.dumps(self.config), encoding='utf-8')

    def section(self, ident='R-1', text='Preserve physical units.', **meta):
        values = {'id': ident, 'kind': 'requirement', 'subject': 'units', 'scope': ['geometry'], 'status': 'active', **meta}
        return f'## {ident}\n\n<!-- knowledge: {json.dumps(values)} -->\n\n{text}\n\n'

    def doc(self, text, path='docs/RULES.md'):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding='utf-8')
        return p

    def ref(self, ident='R-1'):
        return project_inventory(self.root).sources[ident]['reference']

    def task(self):
        row = start_task(self.root, goal='Geometry', scope=['geometry'])
        align_task(self.root, no_material_gaps=True, resolution='ready')
        return row

    def command(self, configure, main, argv):
        parser = argparse.ArgumentParser()
        configure(parser)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(self.root, parser.parse_args(argv))
        self.assertEqual(0, code, err.getvalue() + out.getvalue())
        return json.loads(out.getvalue())

    def test_snapshot_v2_exact_normalized_revisions_and_separate_location(self):
        a = knowledge_snapshot(self.root, release_version='1', source_fingerprint='source')
        self.assertEqual(2, a['formatVersion'])
        self.assertEqual('documentary-normalized-revisions', a['representation'])
        self.assertEqual(self.ref(), a['sources']['R-1']['reference'])
        self.assertEqual([], verify_knowledge_snapshot(a))
        (self.root / 'docs/RULES.md').rename(self.root / 'docs/MOVED.md')
        b = knowledge_snapshot(self.root, release_version='1', source_fingerprint='source')
        self.assertEqual(a['knowledgeFingerprint'], b['knowledgeFingerprint'])
        self.assertNotEqual(a['sourceInventoryFingerprint'], b['sourceInventoryFingerprint'])
        self.assertEqual(b['knowledgeFingerprint'], knowledge_fingerprint(self.root))
        b['sources']['R-1']['revision'] = '0' * 64
        b['sourceInventoryFingerprint'] = stable_fingerprint(b['sources'])
        self.assertTrue(verify_knowledge_snapshot(b))

    def test_legacy_snapshot_v1_unchanged(self):
        del self.config['knowledgeSources']
        self.write_config()
        s = knowledge_snapshot(self.root, release_version='1', source_fingerprint=None)
        self.assertEqual(1, s['formatVersion'])
        self.assertNotIn('sources', s)
        self.assertEqual(stable_fingerprint({'schema': 'agent-devtools-project-knowledge-v1', 'records': []}), s['knowledgeFingerprint'])
        self.assertEqual([], verify_knowledge_snapshot(s))

    def test_invalid_hybrid_snapshot_not_certified(self):
        self.doc(self.section() + self.section())
        with self.assertRaises(KnowledgeError):
            knowledge_snapshot(self.root, release_version='1', source_fingerprint=None)

    def test_workspace_handoff_exact_retained_and_current(self):
        self.task()
        old = self.ref()
        retain_knowledge(self.root, [old], reason='Explicitly reviewed scope')
        self.doc(self.section(text='Use millimeters, not pixels.'))
        new = self.ref()
        out = self.base / 'handoff.zip'
        created = create_handoff(self.root, out=out)
        self.assertIn('docs/RULES.md', created['knowledgeCoverage'])
        self.assertIn('agent-tools.json', inspect_handoff(out)['knowledgeCoverage'])
        resume_handoff(self.target, out, target=self.target)
        self.assertEqual('Use millimeters, not pixels.', resolve_unit(self.target, new, include_content=True)['content']['statement'])
        recovered = rehydrate(self.target, [old])
        self.assertEqual('ok', recovered['status'])
        self.assertEqual('Preserve physical units.', recovered['units'][0]['content']['statement'])
        self.assertEqual('historical-retained-revision', recovered['units'][0]['validity'])
        self.assertFalse((self.target / '.agent-knowledge').exists())

    def test_development_handoff_without_git_includes_unchanged_sources(self):
        self.config['work']['profile'] = 'development'
        self.config['knowledgeSources']['markdown']['include'] = ['docs/RULES.md', 'docs/PLAIN.md']
        self.doc('## Ordinary notes\n', 'docs/PLAIN.md')
        self.write_config()
        self.task()
        out = self.base / 'handoff.zip'
        result = create_handoff(self.root, out=out, include_context=False)
        self.assertEqual('checkpoint', result['kind'])
        self.assertIn('docs/PLAIN.md', result['knowledgeCoverage'])
        resume_handoff(self.target, out, target=self.target, include_context=False)
        self.assertEqual('ok', resolve_unit(self.target, self.ref())['status'])
        self.assertTrue((self.target / 'docs/PLAIN.md').is_file())

    def test_development_handoff_preserves_exact_verification_record(self):
        self.config['work']['profile'] = 'development'
        self.write_config()
        self.task()
        ref = self.ref()
        evidence = record_verification(self.root, label='Browser review', status='pass', criteria=[ref])
        out = self.base / 'handoff.zip'
        create_handoff(self.root, out=out, include_context=False)
        self.assertTrue(inspect_handoff(out)['preservation']['artifact']['verificationIncluded'])
        resume_handoff(self.target, out, target=self.target, include_context=False)
        recovered = latest_verification(self.target)
        self.assertEqual(evidence['id'], recovered['id'])
        self.assertEqual('attestation', recovered['verificationKind'])
        self.assertEqual('current', recovered['criterionFreshness']['status'])

    def test_development_restore_conflicting_evidence_does_not_write_sources(self):
        self.config['work']['profile'] = 'development'
        self.write_config()
        self.task()
        record_verification(self.root, label='Source evidence', status='pass', criteria=[self.ref()])
        out = self.base / 'handoff.zip'
        create_handoff(self.root, out=out, include_context=False)
        record_verification(self.target, label='Other evidence', status='pass')
        with self.assertRaisesRegex(HandoffError, 'divergent local state'):
            resume_handoff(self.target, out, target=self.target, include_context=False)
        self.assertFalse((self.target / 'docs/RULES.md').exists())
        self.assertEqual('Other evidence', latest_verification(self.target)['label'])

    def test_excluded_source_blocks_handoff_instead_of_bypassing_policy(self):
        self.config['preserve'] = {'exclude': ['docs/RULES.md']}
        self.write_config()
        with self.assertRaisesRegex(HandoffError, 'excluded or unavailable'):
            create_handoff(self.root, out=self.base / 'handoff.zip')
        self.assertFalse((self.base / 'handoff.zip').exists())

    def test_coverage_guard_rejects_missing_or_unrestorable_member(self):
        p = self.base / 'bad.zip'
        with zipfile.ZipFile(p, 'w') as archive:
            archive.writestr('checkpoint.json', json.dumps({'files': [], 'deleted': []}))
            archive.writestr('files/agent-tools.json', '{}')
        with self.assertRaisesRegex(HistoryTransferError, 'will not restore'):
            guard_knowledge_coverage(p, {'agent-tools.json': '0' * 64})

    def test_missing_current_source_does_not_destroy_retained_history(self):
        self.config['knowledgeSources']['markdown']['include'] = ['docs/RULES.md']
        self.write_config()
        self.task()
        ref = self.ref()
        retain_knowledge(self.root, [ref], reason='Explicitly reviewed scope')
        (self.root / 'docs/RULES.md').unlink()
        history = resolve_unit(self.root, ref, include_content=True)
        self.assertEqual('historical-retained-revision', history['validity'])
        self.assertIn('currentSourceDiagnostic', history)
        self.assertEqual('unavailable', resolve_unit(self.root, 'knowledge:R-1')['status'])
        self.assertEqual('unavailable', resolve_unit(self.root, 'knowledge:R-1@' + '0' * 64)['status'])

    def test_attested_criterion_revision_independent_of_source_binding(self):
        self.task()
        ref = self.ref()
        record = record_verification(self.root, label='Browser review', status='pass', criteria=[ref])
        self.assertEqual('attestation', record['verificationKind'])
        self.assertEqual('current', latest_verification(self.root)['criterionFreshness']['status'])
        self.doc(self.section(text='Changed criterion.'))
        result = latest_verification(self.root)
        self.assertEqual('unknown', result['sourceFreshness'])
        self.assertEqual('not-current', result['criterionFreshness']['status'])
        self.assertEqual('stale', result['criterionFreshness']['criteria'][0]['status'])
        self.assertEqual('not-inferred', result['criterionFreshness']['semanticSufficiency'])
        with self.assertRaises(VerificationError):
            record_verification(self.root, label='Old', status='pass', criteria=[ref])

    def test_executed_binding_detects_criterion_change_during_command(self):
        self.task()
        ref = self.ref()
        command = [sys.executable, '-c', 'from pathlib import Path; Path("docs/RULES.md").write_text('+repr(self.section(text='New criterion'))+')']
        record = run_verification_command(self.root, command=command, criteria=[ref])
        self.assertEqual('executed-command', record['verificationKind'])
        self.assertEqual('pass', record['status'])
        self.assertTrue(record['criterionBinding']['changedDuringExecution'])
        self.assertEqual('changed-during-execution', latest_verification(self.root)['criterionFreshness']['status'])

    def test_criterion_is_not_an_automatic_mapping(self):
        with self.assertRaises(VerificationError):
            record_verification(self.root, label='Invalid', status='pass', criteria=['knowledge:R-1'])
        record = run_verification_command(self.root, command=[sys.executable, '-c', 'pass'])
        self.assertNotIn('criterionBinding', record)

    def test_guidance_git_initial_and_branch_change_dedup_without_git_mutation(self):
        task = self.task()
        git = {'available': True, 'branch': 'main', 'head': 'a', 'changedFiles': [{'path': 'a'}]}
        first = observe(self.root, stage='begin', task=task, git=git, entry_action='started')
        self.assertEqual(['git.existing-changes'], [x['id'] for x in first['hints']])
        self.assertEqual([], observe(self.root, stage='begin', task=task, git=git, entry_action='resumed')['hints'])
        git['branch'] = 'other'
        self.assertEqual(['git.branch-changed'], [x['id'] for x in observe(self.root, stage='begin', task=task, git=git, entry_action='resumed')['hints']])
        self.assertEqual([], observe(self.root, stage='begin', task=task, git=git, entry_action='resumed')['hints'])
        self.assertEqual('not-evaluated', status(self.root)['usefulness'])
        self.assertFalse((self.root / '.git').exists())

    def test_guidance_project_tuning_and_knowledge_successor(self):
        self.config['guidance'] = {'overrides': {'git.existing-changes': {'minChangedFiles': 3}},
                                   'rules': {'project.units': {'stage': 'begin', 'scopeAny': ['geometry'], 'knowledgeId': 'R-1'}}}
        self.write_config()
        task = self.task()
        git = {'available': True, 'branch': 'main', 'changedFiles': [{'path': 'a'}]}
        result = observe(self.root, stage='begin', task=task, git=git, entry_action='started')
        self.assertEqual(['project.units'], [x['id'] for x in result['hints']])
        self.assertEqual(self.ref(), result['hints'][0]['reference'])
        self.doc(self.section() + self.section('R-2', 'New rule.', supersedes=['R-1']))
        result = observe(self.root, stage='begin', task=task, git=git, entry_action='resumed')
        self.assertEqual(self.ref('R-2'), result['hints'][0]['reference'])
        self.doc(self.section('R-2', 'New rule.'))
        result = observe(self.root, stage='begin', task=task, git=git, entry_action='resumed')
        self.assertTrue(any('source missing' in x for x in result['diagnostics']))

    def test_guidance_tuning_survives_runtime_upgrade(self):
        from agent_devtools.bootstrap import upgrade_runtime
        self.config['guidance'] = {'overrides': {'git.existing-changes': {'enabled': False}},
                                   'rules': {'project.units': {'stage': 'begin', 'scopeAny': ['geometry'], 'knowledgeId': 'R-1'}}}
        self.write_config()
        original = (self.root / 'agent-tools.json').read_bytes()
        upgrade_runtime(self.root, source_root=Path(__file__).resolve().parents[1])
        self.assertEqual(original, (self.root / 'agent-tools.json').read_bytes())
        self.assertTrue((self.root / 'devtools/agent/agent_devtools/work/guidance.py').is_file())
        result = observe(self.root, stage='begin', task=self.task(), git={'available': True, 'changedFiles': [{'path': 'a'}]}, entry_action='started')
        self.assertEqual(['project.units'], [x['id'] for x in result['hints']])

    @unittest.skipUnless(shutil.which('git'), 'Git optional')
    def test_real_git_begin_reports_preexisting_changes_without_git_mutation(self):
        def git(*args):
            return subprocess.check_output(['git', '-C', str(self.root), *args], stderr=subprocess.STDOUT).decode()
        git('init', '-q'); git('config', 'user.name', 'test'); git('config', 'user.email', 'test@example.invalid')
        git('add', 'agent-tools.json', 'docs/RULES.md'); git('commit', '-qm', 'initial')
        self.doc(self.section(text='Preexisting edit.'))
        before = git('diff', '--', 'docs/RULES.md')
        head = git('rev-parse', 'HEAD')
        payload = self.command(configure_begin_parser, main_begin, ['--goal', 'Geometry', '--scope', 'geometry', '--json'])
        self.assertIn('git.existing-changes', [x['id'] for x in payload['guidance']['hints']])
        self.assertEqual(before, git('diff', '--', 'docs/RULES.md'))
        self.assertEqual(head, git('rev-parse', 'HEAD'))
        self.assertNotIn('guidance', self.command(configure_begin_parser, main_begin, ['--json']))

    def test_guidance_cannot_override_gates_and_absent_git_not_a_warning(self):
        self.config['guidance'] = {'overrides': {'verification.gate': {'enabled': False},
                                               'git.existing-changes': {'severity': 'gate'}}}
        self.write_config()
        result = observe(self.root, stage='begin', task=self.task(), git={'available': False}, entry_action='started')
        self.assertEqual([], result['hints'])
        self.assertEqual(2, len(result['diagnostics']))

    def test_real_begin_and_complete_distinguish_attestation_from_observation(self):
        start = self.command(configure_begin_parser, main_begin, ['--goal', 'Geometry', '--scope', 'geometry', '--json'])
        self.assertEqual(knowledge_fingerprint(self.root), start['contextProjection']['knowledgeRevisionFingerprint'])
        record_verification(self.root, label='review', status='pass')
        done = self.command(configure_work_parser, main_work, ['complete', '--knowledge-review', 'updated',
                          '--acceptance-review', 'not-applicable', '--review-note', 'agent assertion', '--json'])
        self.assertEqual('unchanged', done['knowledgeReviewObservation']['revisionChange'])
        self.assertEqual('updated', done['completionReview']['knowledgeReview'])
        self.assertEqual('knowledge.review-no-observed-change', done['guidance']['hints'][0]['id'])
        self.assertEqual('completed', done['task']['status'])


if __name__ == '__main__':
    unittest.main()
