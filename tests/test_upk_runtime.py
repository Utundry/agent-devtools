"""UPK-3/4: real project flow, not a mock inventory."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from agent_devtools.context.config import load_context_config
from agent_devtools.context.index import ensure_index, ContextIndexError
from agent_devtools.context.search import query_context, inspect_identity
from agent_devtools.work.cli import configure_begin_parser, main_begin, configure_work_parser, main_work
from agent_devtools.work.context_projection import prepare_context, expand_context, ContextProjectionError
from agent_devtools.work.context_units import resolve_unit
from agent_devtools.work.knowledge import (KNOWLEDGE_FORMAT, KNOWLEDGE_VERSION, KnowledgeError,
    load_records, validate_knowledge, remember, set_lifecycle, supersede)
from agent_devtools.work.knowledge_inventory import project_inventory
from agent_devtools.work.semantic_closeout import semantic_checkpoint, attest_representations
from agent_devtools.work.state import start_task, align_task, load_task_state, update_task, TaskStateError
from agent_devtools.work.verification import record_verification


class UPKRuntimeTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.config = {'version': 1, 'work': {'profile': 'general'}, 'runtimeUpdate': {'mode': 'off'},
                       'knowledgeSources': {'markdown': {'include': ['docs/**/*.md']}},
                       'context': {'kindCaps': {'knowledge': 1.0, 'source': 1.0, 'documentation': 1.0}}}
        self.write_config()

    def write_config(self):
        (self.root / 'agent-tools.json').write_text(json.dumps(self.config), encoding='utf-8')

    def section(self, ident='D-084', text='Preserve physical units in millimeters.', heading='Согласованный локальный CLI', **meta):
        values = {'id': ident, 'kind': 'requirement', 'subject': 'units', 'scope': ['geometry/units'], 'status': 'active', **meta}
        return f'## {heading}\n\n<!-- knowledge: {json.dumps(values)} -->\n\n{text}\n\n'

    def doc(self, content, path='docs/UPDATES.md'):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding='utf-8')
        return p

    def json_record(self, ident='old', text='Old physical unit rule.', **meta):
        p = self.root / '.agent-knowledge' / 'requirements' / (ident + '.json')
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({'format': KNOWLEDGE_FORMAT, 'formatVersion': KNOWLEDGE_VERSION,
                                 'id': ident, 'kind': 'requirement', 'subject': 'units',
                                 'status': 'active', 'statement': text, 'scope': ['geometry/units'], **meta}), encoding='utf-8')
        return p

    def task(self):
        start_task(self.root, goal='Construct analytical arcs', scope=['geometry/units'])
        align_task(self.root, no_material_gaps=True, resolution='ready')

    def event(self, text):
        update_task(self.root, add_requirements=[text], semantic_subjects={'requirements': 'units'})
        from agent_devtools.work.journal import events_for_task
        return events_for_task(self.root, load_task_state(self.root)['taskId'])[-1]['id']

    def command(self, configure, main, argv):
        parser = argparse.ArgumentParser()
        configure(parser)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(self.root, parser.parse_args(argv))
        return code, out.getvalue(), err.getvalue()

    def test_begin_delivers_native_path_and_exact_revision(self):
        self.doc(self.section())
        code, out, err = self.command(configure_begin_parser, main_begin,
                                      ['--goal', 'Construct arcs', '--scope', 'geometry/units'])
        self.assertEqual(0, code, err)
        self.assertIn('docs/UPDATES.md#согласованный-локальный-cli', out)
        import re
        alias = re.search(r'~K[0-9a-f]{12}', out).group()
        from agent_devtools.work.context_projection import expand_context
        self.assertTrue(expand_context(self.root, alias)['reference'].startswith('knowledge:D-084@'))
        self.assertIn('docs/UPDATES.md:1-', out)
        self.assertIn('Preserve physical units in millimeters.', out)
        self.assertEqual([], load_records(self.root))

    def test_direct_documentation_no_cognition_no_promotion(self):
        self.task()
        self.doc(self.section())
        record_verification(self.root, label='review', status='pass')
        code, out, err = self.command(configure_work_parser, main_work,
                                      ['complete', '--knowledge-review', 'updated', '--acceptance-review', 'not-applicable',
                                       '--review-note', 'Canonical documentation updated', '--json'])
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual(1, report['knowledgeValidation']['records'])
        self.assertEqual([], report['semanticPromotions'])
        self.assertEqual([], load_records(self.root))
        self.assertEqual('completed', load_task_state(self.root)['status'])

    def test_exact_document_covers_existing_event_and_remember_is_idempotent(self):
        self.task()
        event_id = self.event('Preserve physical units in millimeters.')
        self.assertEqual('CAPTURE_GAP', semantic_checkpoint(self.root)['knowledgeDiagnostics'][0]['code'])
        self.doc(self.section())
        self.assertTrue(semantic_checkpoint(self.root)['clean'])
        self.assertEqual('D-084', remember(self.root, event_id=event_id)['id'])
        self.assertEqual([], load_records(self.root))

    def test_attestation_is_exact_and_stale_blocks_auto_promotion(self):
        self.task()
        event_id = self.event('Use millimeters for every physical length.')
        self.doc(self.section())
        ref = project_inventory(self.root).sources['D-084']['reference']
        self.assertFalse(semantic_checkpoint(self.root)['clean'])
        self.assertEqual(1, len(attest_representations(self.root, [event_id + '=' + ref])))
        self.assertEqual([], attest_representations(self.root, [event_id + '=' + ref]))
        self.assertTrue(semantic_checkpoint(self.root)['clean'])
        self.doc(self.section(text='Changed rule.'))
        report = semantic_checkpoint(self.root)
        self.assertFalse(report['clean'])
        self.assertIn('representationReview', report['requiredPromotions'][0])
        self.assertEqual('STALE_REPRESENTATION', report['representationDiagnostics'][0]['code'])
        self.assertEqual([], load_records(self.root))
        with self.assertRaises(TaskStateError):
            attest_representations(self.root, [event_id + '=' + ref])

    def test_mixed_cross_format_supersession_and_exact_expansion(self):
        self.json_record()
        self.doc(self.section(supersedes=['old']))
        self.task()
        p = prepare_context(self.root)
        self.assertEqual(['D-084'], [row['id'] for row in p['knowledge']])
        ref = p['knowledge'][0]['revisionRef']
        self.assertEqual('D-084', expand_context(self.root, ref)['record']['id'])
        self.assertEqual('ok', resolve_unit(self.root, ref)['status'])
        self.doc(self.section(text='Changed physical unit.', supersedes=['old']))
        self.assertEqual('revision-mismatch', resolve_unit(self.root, ref)['status'])
        with self.assertRaises(ContextProjectionError):
            expand_context(self.root, ref)

    def test_moved_section_same_revision_and_new_source(self):
        old = self.doc(self.section())
        ref = project_inventory(self.root).sources['D-084']['reference']
        old.unlink()
        self.doc('Intro\n\n' + self.section(heading='Changed title'), 'docs/moved.md')
        current = resolve_unit(self.root, ref)
        self.assertEqual('ok', current['status'])
        self.assertEqual('docs/moved.md', current['sourceLocator']['relativePath'])

    def test_index_two_typed_sections_and_incremental_supersession(self):
        self.doc(self.section('D-old', heading='Old units') + self.section('D-other', heading='Other', subject='other', scope=['another']))
        cfg = load_context_config(self.root)
        ensure_index(cfg, force_no_fts=True)
        with sqlite3.connect(cfg.database) as conn:
            self.assertEqual(2, conn.execute("SELECT count(*) FROM knowledge_semantics WHERE path='docs/UPDATES.md'").fetchone()[0])
        self.assertEqual('knowledge:D-old', inspect_identity(cfg, 'knowledge:D-old').chunk_id)
        self.assertEqual('knowledge', inspect_identity(cfg, 'knowledge:D-old').source_kind)
        self.doc(self.section('D-new', text='Use metric units.', supersedes=['D-old']), 'docs/new.md')
        report = ensure_index(cfg, force_no_fts=True)
        self.assertGreaterEqual(report['changed'], 2)
        self.assertEqual('history', inspect_identity(cfg, 'knowledge:D-old').source_kind)
        self.assertEqual('knowledge', inspect_identity(cfg, 'knowledge:D-new').source_kind)
        self.assertEqual(0, ensure_index(cfg, force_no_fts=True)['changed'])
        result = query_context(cfg, 'units', limit=10)
        self.assertTrue(any(r.chunk_id == 'knowledge:D-new' for r in result.results))

    def test_schema_upgrade_and_section_move_keep_typed_identity(self):
        self.doc(self.section(), 'docs/z.md')
        cfg = load_context_config(self.root)
        ensure_index(cfg)
        with sqlite3.connect(cfg.database) as conn:
            conn.execute("UPDATE meta SET value='3' WHERE key='schema_version'")
        self.assertEqual('rebuild', ensure_index(cfg)['mode'])
        self.doc('## Ordinary text\n', 'docs/z.md')
        self.doc(self.section(heading='Moved'), 'docs/a.md')
        self.assertEqual('incremental', ensure_index(cfg)['mode'])
        self.assertEqual('docs/a.md', inspect_identity(cfg, 'knowledge:D-084').path)
        result = query_context(cfg, 'physical units millimeters', limit=10)
        self.assertTrue(any(r.chunk_id == 'knowledge:D-084' for r in result.results))

    def test_invalid_source_never_projects_stale_content(self):
        self.doc(self.section())
        self.task()
        prepare_context(self.root)
        self.doc('## Broken\n<!-- knowledge: {bad} -->\ntext')
        self.assertFalse(validate_knowledge(self.root)['ok'])
        with self.assertRaises(ContextProjectionError):
            prepare_context(self.root)
        with self.assertRaises(ContextIndexError):
            ensure_index(load_context_config(self.root))

    def test_exclusions_and_unmarked_markdown(self):
        self.config['context']['exclude'] = ['docs/private/**']
        self.write_config()
        self.doc(self.section('secret'), 'docs/private/secret.md')
        self.doc('## Ordinary heading\n\nNot canonical knowledge.')
        inv = project_inventory(self.root)
        self.assertEqual((), inv.records)
        self.assertTrue(inv.sections['docs/UPDATES.md'])
        self.assertTrue(inv.validation['ok'])

    def test_registration_gate_preserves_authority_and_ignores_examples(self):
        self.config['knowledgeSources']['markdown']['include'] = ['docs/registered.md']
        self.config['context']['exclude'] = ['docs/private/**']
        self.write_config()
        self.doc(self.section('known'), 'docs/registered.md')
        self.doc(self.section('secret'), 'docs/private/secret.md')
        self.doc('~~~md\n' + self.section() + '~~~', 'docs/example.md')
        self.assertTrue(validate_knowledge(self.root)['ok'])
        self.doc(self.section('missing'))
        report = validate_knowledge(self.root)
        self.assertFalse(report['ok'])
        self.assertEqual('unregistered-markdown', report['sourceDiagnostics'][0]['code'])
        self.assertEqual(['known'], [r['id'] for r in project_inventory(self.root).records])
        self.config['knowledgeSources']['markdown']['include'].append('docs/UPDATES.md')
        self.write_config()
        self.assertTrue(validate_knowledge(self.root)['ok'])

    def test_closeout_reports_location_and_supported_kinds(self):
        self.task()
        self.doc(self.section(kind='unknown'))
        args = ['complete', '--knowledge-review', 'updated', '--acceptance-review', 'not-applicable',
                '--review-note', 'Review Markdown errors']
        code, out, err = self.command(configure_work_parser, main_work, args)
        self.assertNotEqual(0, code)
        self.assertIn('docs/UPDATES.md:1 [invalid-knowledge]', out + err)
        self.assertIn('requirement, constraint', out + err)

    def test_complete_rejects_missing_registration_then_recovers(self):
        self.config['knowledgeSources']['markdown']['include'] = []
        self.write_config()
        self.task()
        self.doc(self.section(text=''))
        self.assertFalse(validate_knowledge(self.root)['ok'])
        self.doc(self.section())
        record_verification(self.root, label='review', status='pass')
        args = ['complete', '--knowledge-review', 'updated', '--acceptance-review', 'not-applicable',
                '--review-note', 'Review registration and recovery']
        code, out, err = self.command(configure_work_parser, main_work, args)
        self.assertNotEqual(0, code)
        self.assertIn('docs/UPDATES.md', out + err)
        self.config['knowledgeSources']['markdown']['include'] = ['docs/**/*.md']
        self.write_config()
        code, out, err = self.command(configure_work_parser, main_work, args)
        self.assertEqual(0, code, out + err)

    def test_literal_missing_source_is_error(self):
        self.config['knowledgeSources']['markdown']['include'] = ['docs/missing.md']
        self.write_config()
        self.assertFalse(validate_knowledge(self.root)['ok'])
        self.assertEqual('source-unavailable', project_inventory(self.root).diagnostics[0]['code'])

    def test_md_writes_remain_native_and_json_can_supersede_md(self):
        self.doc(self.section())
        self.json_record('newer', text='New metric rule.')
        with self.assertRaises(KnowledgeError):
            set_lifecycle(self.root, record_id='D-084', lifecycle_status='historical')
        supersede(self.root, older_id='D-084', newer_id='newer')
        self.assertTrue(validate_knowledge(self.root)['ok'])
        self.assertEqual(['D-084'], load_records(self.root)[0]['supersedes'])

    def test_budget_diagnostic_and_no_quota(self):
        self.doc(self.section(text='X ' * 1200))
        self.task()
        p = prepare_context(self.root, budget=128)
        self.assertTrue(any('PROJECTION_LIMIT' in msg for msg in p['knowledgeDiagnostics']))
        self.assertFalse(p['knowledge'])

    def test_first_markers_block_completion_until_registered(self):
        del self.config['knowledgeSources']
        self.write_config()
        self.task()
        self.doc(self.section(), 'README.md')
        self.doc(self.section('D-fit', subject='fit'), 'docs/dxf/fit.md')
        record_verification(self.root, label='review', status='pass')
        args = ['complete', '--knowledge-review', 'updated', '--acceptance-review', 'not-applicable',
                '--review-note', 'Check initial registration']
        code, out, err = self.command(configure_work_parser, main_work, args)
        self.assertNotEqual(0, code)
        self.assertIn('README.md', out + err)
        self.assertIn('docs/dxf/fit.md', out + err)
        self.config['knowledgeSources'] = {'markdown': {'include': ['README.md']}}
        self.write_config()
        report = validate_knowledge(self.root)
        self.assertEqual(1, report['records'])
        self.assertEqual(['docs/dxf/fit.md'], [d['path'] for d in report['sourceDiagnostics']])
        self.config['knowledgeSources']['markdown']['include'].append('docs/dxf/fit.md')
        self.write_config()
        self.assertEqual(2, validate_knowledge(self.root)['records'])
        code, out, err = self.command(configure_work_parser, main_work, args)
        self.assertEqual(0, code, out + err)

    def test_legacy_audit_ignores_fences_exclusions_and_symlinks(self):
        del self.config['knowledgeSources']
        self.config['context']['exclude'] = ['docs/private/**']
        self.write_config()
        self.doc('~~~md\n' + self.section() + '~~~', 'README.md')
        hidden = self.doc(self.section(), 'docs/private/rule.md')
        (self.root / 'README-link.md').symlink_to(hidden)
        self.assertTrue(validate_knowledge(self.root)['ok'])
        self.doc(self.section(), 'README-extra.md')
        self.assertFalse(validate_knowledge(self.root)['ok'])

    def test_legacy_projects_not_opted_in(self):
        del self.config['knowledgeSources']
        self.write_config()
        self.doc(self.section())
        self.assertIsNone(project_inventory(self.root))
        self.assertEqual(0, validate_knowledge(self.root)['records'])


if __name__ == '__main__':
    unittest.main()
