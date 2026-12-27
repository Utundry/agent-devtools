import json
import tempfile
import unittest
from pathlib import Path

from agent_devtools.work.knowledge import (
    KNOWLEDGE_FORMAT, KNOWLEDGE_VERSION, load_records, validate_knowledge,
    effective_lifecycle_statuses,
)
from agent_devtools.work.knowledge_inventory import read_inventory
from agent_devtools.work.projection_delta import fingerprint


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def json_knowledge(self, ident, text='Original', **fields):
        record = {'format': KNOWLEDGE_FORMAT, 'formatVersion': KNOWLEDGE_VERSION,
                  'id': ident, 'kind': 'requirement', 'subject': 'sharing',
                  'status': 'active', 'statement': text, **fields}
        p = self.root / '.agent-knowledge' / 'requirements' / (ident + '.json')
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(record), encoding='utf-8')
        return p

    def markdown_knowledge(self, ident, text='New', path='docs/decisions.md', title='Public sharing', **fields):
        meta = {'id': ident, 'kind': 'requirement', 'subject': 'sharing', 'status': 'active', **fields}
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('## ' + title + '\n\n<!-- knowledge: ' + json.dumps(meta) + ' -->\n\n' + text + '\n', encoding='utf-8')
        return p

    def inventory(self, *paths):
        return read_inventory(self.root, paths)

    def test_nested_revisions_and_context(self):
        from agent_devtools.work.context_projection import _source_fields
        from agent_devtools.work.agent_context_view import render_item
        path = 'docs/decisions.md'
        p = self.markdown_knowledge('outer', 'Parent', path)
        meta = dict(id='child', kind='constraint', subject='sharing', status='active')
        p.write_text(p.read_text() + '### Limit\n<!-- knowledge: ' + json.dumps(meta) + ' -->\nFirst')
        before = self.inventory(path).sources
        p.write_text(p.read_text().replace('First', 'Second'))
        after = self.inventory(path).sources
        self.assertEqual(before['outer']['revision'], after['outer']['revision'])
        self.assertNotEqual(before['child']['revision'], after['child']['revision'])
        fields = _source_fields({'source': after['child']})
        self.assertIn('knowledge:outer', render_item(dict(id='child', **fields)))

    def test_legacy_record_shape_and_digest_unchanged(self):
        p = self.json_knowledge('old')
        original_bytes = p.read_bytes()
        old = load_records(self.root)
        report = validate_knowledge(self.root)
        inv = self.inventory()
        self.assertEqual(old, list(inv.records))
        self.assertEqual(fingerprint(old[0]), inv.sources['old']['revision'])
        self.assertEqual('knowledge:old@' + fingerprint(old[0]), inv.sources['old']['reference'])
        self.assertEqual(report, {k: v for k,v in inv.validation.items() if k != 'sourceDiagnostics'})
        self.assertEqual(original_bytes, p.read_bytes())
        self.assertNotIn('lifecycleStatus', inv.records[0])

    def test_markdown_replaces_json_and_legacy_owner_stays_json_only(self):
        p = self.json_knowledge('old')
        md = self.markdown_knowledge('new', supersedes=['old'], scope=['sharing'])
        bytes_before = (p.read_bytes(), md.read_bytes())
        inv = self.inventory('docs/decisions.md')
        self.assertTrue(inv.validation['ok'], inv.validation)
        self.assertEqual({'new':'active','old':'superseded'}, effective_lifecycle_statuses(list(inv.records)))
        self.assertEqual(['old'], [r['id'] for r in load_records(self.root)])
        self.assertEqual(bytes_before, (p.read_bytes(), md.read_bytes()))
        self.assertEqual('explicit', inv.records[0]['scopeProvenance']['origin'])

    def test_json_replaces_markdown(self):
        self.markdown_knowledge('old')
        self.json_knowledge('new', supersedes=['old'])
        inv = self.inventory('docs/decisions.md')
        self.assertTrue(inv.validation['ok'])
        self.assertEqual('superseded', effective_lifecycle_statuses(list(inv.records))['old'])
        # Old JSON-only validation remains deliberately strict until runtime
        # consumers are migrated to the unified inventory.
        self.assertFalse(validate_knowledge(self.root)['ok'])

    def test_duplicate_identity_neither_source_selected(self):
        self.json_knowledge('same')
        self.markdown_knowledge('same')
        inv = self.inventory('docs/decisions.md')
        self.assertFalse(inv.validation['ok'])
        self.assertNotIn('same', inv.sources)
        self.assertFalse(inv.records)
        self.assertEqual('duplicate-knowledge-id', inv.diagnostics[0]['code'])
        self.assertEqual(2, len(inv.diagnostics[0]['sources']))

    def test_duplicate_markdown_id_across_documents(self):
        self.markdown_knowledge('same', path='a.md')
        self.markdown_knowledge('same', path='b.md')
        inv = self.inventory('b.md','a.md')
        self.assertFalse(inv.validation['ok'])
        self.assertFalse(inv.records)
        self.assertEqual(['a.md','b.md'], [r['relativePath'] for r in inv.diagnostics[0]['sources']])

    def test_missing_target_and_invalid_relation(self):
        self.json_knowledge('old', kind='decision')
        self.markdown_knowledge('new', supersedes=['old','missing'])
        report = self.inventory('docs/decisions.md').validation
        self.assertFalse(report['ok'])
        self.assertEqual('missing', report['danglingSupersedes'][0]['missing'])
        self.assertEqual('kind-or-subject-mismatch', report['invalidSupersedes'][0]['reason'])

    def test_cross_format_cycle(self):
        self.json_knowledge('old', supersedes=['new'])
        self.markdown_knowledge('new', supersedes=['old'])
        report = self.inventory('docs/decisions.md').validation
        self.assertFalse(report['ok'])
        self.assertTrue(report['supersessionCycles'])

    def test_cross_format_decision_conflict(self):
        self.json_knowledge('old', kind='decision')
        self.markdown_knowledge('new', kind='decision')
        report = self.inventory('docs/decisions.md').validation
        self.assertFalse(report['ok'])
        self.assertEqual({'old','new'}, set(report['conflicts'][0]['recordIds']))

    def test_revision_and_move(self):
        first = self.markdown_knowledge('d1', title='Согласованный локальный CLI', path='a.md')
        i1 = self.inventory('a.md')
        self.assertTrue(i1.validation['ok'])
        second = self.markdown_knowledge('d1', title='New heading', path='b.md')
        second.write_text('# Introduction\n\n' + second.read_text(encoding='utf-8') + '\n## Neighbor\nUnrelated.\n', encoding='utf-8')
        first.unlink()
        i2 = self.inventory('b.md')
        self.assertEqual(i1.sources['d1']['reference'], i2.sources['d1']['reference'])
        self.assertNotEqual(i1.sources['d1']['relativePath'], i2.sources['d1']['relativePath'])
        self.assertNotEqual(i1.sources['d1']['anchor'], i2.sources['d1']['anchor'])
        self.assertNotEqual(i1.sources['d1']['startLine'], i2.sources['d1']['startLine'])
        self.assertFalse(self.inventory('a.md').validation['ok'])
        self.markdown_knowledge('d1', text='Changed body', path='b.md')
        self.assertNotEqual(i1.sources['d1']['revision'], self.inventory('b.md').sources['d1']['revision'])

    def test_bad_source_does_not_hide_healthy_source(self):
        self.markdown_knowledge('good', path='good.md')
        (self.root/'bad.md').write_text('## Bad\n<!-- knowledge: {invalid} -->\nBody', encoding='utf-8')
        inv = self.inventory('bad.md','good.md')
        self.assertFalse(inv.validation['ok'])
        self.assertEqual(['good'], [r['id'] for r in inv.records])
        self.assertEqual('bad.md', inv.diagnostics[0]['path'])

    def test_same_kind_md_to_md(self):
        self.markdown_knowledge('old', path='a.md')
        self.markdown_knowledge('new', path='b.md', supersedes=['old'])
        inv = self.inventory('a.md','b.md')
        self.assertTrue(inv.validation['ok'])
        self.assertEqual('superseded', effective_lifecycle_statuses(list(inv.records))['old'])

    def test_id_grammar_and_shared_status_validation(self):
        self.markdown_knowledge('namespace:d1', path='a.md')
        self.markdown_knowledge('d2', path='b.md', status='made-up')
        inv = self.inventory('a.md','b.md')
        self.assertFalse(inv.validation['ok'])
        self.assertFalse(inv.records)
        self.assertEqual(['invalid-knowledge','invalid-knowledge'], [d['code'] for d in inv.diagnostics])

    def test_explicit_opt_in_and_ordinary_sections(self):
        self.markdown_knowledge('unselected', path='unselected.md')
        (self.root/'ordinary.md').write_text('## Ordinary\nPlain text.', encoding='utf-8')
        inv = self.inventory('ordinary.md')
        self.assertTrue(inv.validation['ok'])
        self.assertFalse(inv.records)
        self.assertEqual('ordinary', inv.sections['ordinary.md'][0].anchor)

    def test_corrupt_json_cannot_be_authoritative(self):
        p = self.json_knowledge('old')
        p.write_text('{invalid}', encoding='utf-8')
        self.markdown_knowledge('new')
        inv = self.inventory('docs/decisions.md')
        self.assertFalse(inv.validation['ok'])
        self.assertEqual(['new'], [r['id'] for r in inv.records])
        self.assertEqual('legacy-json-invalid', inv.diagnostics[0]['code'])


if __name__ == '__main__':
    unittest.main()
