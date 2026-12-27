import tempfile
import unittest
from pathlib import Path

from agent_devtools.work.knowledge_markdown import parse_markdown, read_markdown, MAX_BYTES


def marker(ident='d1', **fields):
    import json
    payload = {'id': ident, 'kind': 'requirement', 'subject': 'sharing', 'status': 'active', **fields}
    return '<!-- knowledge: ' + json.dumps(payload, ensure_ascii=False) + ' -->'


def section(ident='d1', body='Required.', title='Public sharing', level=2, **fields):
    return '#' * level + ' ' + title + '\n\n' + marker(ident, **fields) + '\n\n' + body + '\n'


class MarkdownReaderTests(unittest.TestCase):
    def parse(self, text, **kw):
        return parse_markdown(text, path='docs/DECISIONS.md', **kw)

    def test_multiple_sections_and_unicode(self):
        text = '# Project\n' + section(title='Согласованный локальный CLI', body='Body\n\n### Rationale\nWhy.')
        text += '\n## Ordinary\nPlain.\n\n' + section('d2', body='Another.')
        result = self.parse(text)
        self.assertEqual([], list(result.diagnostics))
        self.assertEqual(['d1', 'd2'], [k.metadata['id'] for k in result.knowledge])
        self.assertEqual('согласованный-локальный-cli', result.knowledge[0].section.anchor)
        self.assertEqual('Body\n\n### Rationale\nWhy.', result.knowledge[0].statement)
        self.assertEqual(2, result.knowledge[0].section.start_line)
        self.assertIn('Ordinary', [s.title for s in result.sections])

    def test_fenced_examples_ignored(self):
        fake = section('fake')
        text = '```markdown\n' + fake + '```\n\n~~~md\n' + fake + '~~~\n\n' + section()
        result = self.parse(text)
        self.assertEqual(['d1'], [k.metadata['id'] for k in result.knowledge])
        self.assertEqual([], list(result.diagnostics))

    def test_fenced_body_preserved(self):
        body = 'Example:\n````md\n## Fake\n' + marker('fake') + '\n```\n````\nEnd.'
        result = self.parse(section(body=body) + section('d2'))
        self.assertEqual(body, result.knowledge[0].statement)
        self.assertEqual(2, len(result.knowledge))

    def test_ordinary_comment_ignored(self):
        result = self.parse('<!--\n' + section('fake') + '\n-->\n' + section())
        # Closing HTML comment occurs at the first literal -->; this fixture
        # does not define a nested HTML comment (not valid Markdown syntax).
        self.assertEqual(['d1'], [k.metadata['id'] for k in result.knowledge])

    def test_ordinary_indented_code_ignored(self):
        text = '\n'.join('    ' + line for line in section('fake').splitlines()) + '\n\n' + section()
        result = self.parse(text)
        self.assertEqual(['d1'], [k.metadata['id'] for k in result.knowledge])

    def test_nested_markers_own_only_their_own_text(self):
        text = (section('outer', 'Root') + '### Notes\nBefore\n'
                + section('inner', 'Child', level=4, kind='constraint')
                + section('leaf', 'Leaf', level=5)
                + '### More\nAfter\n' + section('next'))
        items = self.parse(text).knowledge
        self.assertEqual(['Root\n### Notes\nBefore\n### More\nAfter', 'Child', 'Leaf', 'Required.'],
                         [k.statement for k in items])
        self.assertEqual([(), ('outer',), ('outer', 'inner'), ()], [k.ancestor_ids for k in items])

    def test_empty_parent_cannot_borrow_child_statement(self):
        result = self.parse(section('outer', '') + section('child', level=3))
        self.assertIn('empty-statement', [d['code'] for d in result.diagnostics])
        self.assertEqual(['child'], [k.metadata['id'] for k in result.knowledge])

    def test_malformed_metadata_and_healthy_section(self):
        text = '## Bad\n<!-- knowledge: {broken} -->\nText.\n' + section()
        result = self.parse(text)
        self.assertEqual(['d1'], [k.metadata['id'] for k in result.knowledge])
        self.assertEqual('invalid-metadata', result.diagnostics[0]['code'])
        self.assertEqual(2, result.diagnostics[0]['line'])

    def test_duplicate_keys_rejected(self):
        result = self.parse('## Bad\n<!-- knowledge: {"id":"a","id":"b"} -->\nText.')
        self.assertFalse(result.knowledge)
        self.assertIn('duplicate metadata key', result.diagnostics[0]['message'])

    def test_duplicate_marker_rejected(self):
        result = self.parse(section() + marker('d2') + '\n')
        self.assertFalse(result.knowledge)
        self.assertIn('duplicate-marker', [d['code'] for d in result.diagnostics])

    def test_misplaced_and_unclosed_marker(self):
        for text in ['## Bad\nBody\n' + marker(), '## Bad\n<!-- knowledge: {\nBody']:
            with self.subTest(text=text):
                result = self.parse(text)
                self.assertFalse(result.knowledge)
                self.assertTrue(result.diagnostics)

    def test_empty_body_rejected(self):
        result = self.parse(section(body='  '))
        self.assertEqual('empty-statement', result.diagnostics[0]['code'])

    def test_defaults_and_no_type_inference(self):
        text = '## Header\n<!-- knowledge: {"id":"d1","scope":["security"]} -->\nBody'
        result = self.parse(text, defaults={'kind':'requirement','status':'active','scope':['sharing']})
        data = result.knowledge[0].metadata
        self.assertEqual(['security'], data['scope'])
        self.assertEqual('requirement', data['kind'])
        self.assertNotIn('subject', data)
        with self.assertRaises(ValueError):
            self.parse(text, defaults={'id':'hidden'})

    def test_computed_and_invalid_metadata_rejected(self):
        for fields in ({'statement':'duplicate'}, {'scope':'sharing'}, {'id':123}, {'taskId':'spoof'}):
            with self.subTest(fields=fields):
                import json
                text = '## Bad\n<!-- knowledge: ' + json.dumps(fields) + ' -->\nText.'
                result = self.parse(text)
                self.assertFalse(result.knowledge)
                self.assertTrue(result.diagnostics)

    def test_duplicate_fragment_uses_line_address(self):
        result = self.parse(section('a', title='Повтор') + section('b', title='Повтор'))
        self.assertEqual([None, None], [k.section.anchor for k in result.knowledge])
        self.assertEqual(2, len(result.diagnostics))
        self.assertTrue(all(d['severity'] == 'warning' for d in result.diagnostics))

    def test_numbered_cyrillic_heading(self):
        result = self.parse(section(title='D-082. Публичные ссылки'))
        self.assertEqual('d-082-публичные-ссылки', result.knowledge[0].section.anchor)

    def test_markup_heading_falls_back_to_lines(self):
        result = self.parse(section(title='Use `CLI`'))
        self.assertIsNone(result.knowledge[0].section.anchor)
        self.assertGreater(result.knowledge[0].section.end_line, 1)

    def test_title_and_neighbor_edits_do_not_change_body(self):
        first = self.parse(section() + section('d2', body='X')).knowledge[0]
        second = self.parse('# New preamble\n\n' + section(title='New title') + section('d2', body='Y')).knowledge[0]
        self.assertEqual(first.metadata, second.metadata)
        self.assertEqual(first.statement, second.statement)
        self.assertNotEqual(first.section, second.section)

    def test_limits(self):
        self.assertEqual('source-too-large', self.parse('X' * (MAX_BYTES + 1)).diagnostics[0]['code'])
        result = self.parse('## Bad\n<!-- knowledge: {"long":"' + 'x'*17000 + '"} -->\nText')
        self.assertFalse(result.knowledge)
        self.assertIn('byte limit', result.diagnostics[0]['message'])

    def test_paths_and_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root/'docs').mkdir()
            (root/'docs'/'good.md').write_text(section(), encoding='utf-8')
            self.assertEqual(1, len(read_markdown(root,'docs/good.md').knowledge))
            (root/'docs'/'alias.md').symlink_to(root/'docs'/'good.md')
            (root/'aliasdir').symlink_to(root/'docs', target_is_directory=True)
            for path in ('../escape.md', '/tmp/escape.md', 'docs/alias.md', 'aliasdir/good.md', 'docs/missing.md', 'docs/./good.md'):
                with self.subTest(path=path):
                    result = read_markdown(root,path)
                    self.assertFalse(result.knowledge)
                    self.assertEqual('source-unavailable', result.diagnostics[0]['code'])

    def test_invalid_utf8_and_removed_source(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            p = root/'doc.md'
            p.write_text(section(), encoding='utf-8')
            self.assertTrue(read_markdown(root,'doc.md').knowledge)
            p.write_bytes(b'\xff')
            self.assertFalse(read_markdown(root,'doc.md').knowledge)
            p.unlink()
            self.assertFalse(read_markdown(root,'doc.md').knowledge)


if __name__ == '__main__':
    unittest.main()
