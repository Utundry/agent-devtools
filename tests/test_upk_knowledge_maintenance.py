"""Synthetic dogfood regression fixtures, not a replay of private Gipric state."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_relevance_applicability as fixtures
from agent_devtools.work.state import load_task_state, start_task
from agent_devtools.work.knowledge_maintenance import snapshot, compare, advisory
from agent_devtools.work.context_projection import prepare_context, expand_context, ContextProjectionError
from agent_devtools.work.short_refs import issue, resolve
from agent_devtools.work.knowledge_compact import compact_cue, qualifiers, validate_compact
from agent_devtools.work.context_recovery import classify_pending
from agent_devtools.work.guidance import observe, maintenance_preview
from agent_devtools.work.cli import configure_work_parser, main_work
from agent_devtools.work.verification import record_verification, VerificationError


class MaintenanceTests(unittest.TestCase):
    setUp = fixtures.ApplicabilityTests.setUp
    write_config = fixtures.ApplicabilityTests.write_config
    write_policy = fixtures.ApplicabilityTests.write_policy
    task = fixtures.ApplicabilityTests.task
    record = fixtures.ApplicabilityTests.record

    def file(self, path, text):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding='utf-8')
        return p

    def knowledge(self, ident='R1', anchor='src/store.py', subject='geometry/materialization', **extra):
        self.record(ident, subject, 'Preserve every revision.', kind='requirement', **extra)
        p = self.root / '.agent-knowledge/requirements' / (ident+'.json')
        data = json.loads(p.read_text())
        data['anchors'] = [anchor] if anchor else []
        p.write_text(json.dumps(data), encoding='utf-8')
        return p

    def baseline(self, git=None):
        return snapshot(self.root, load_task_state(self.root), git)

    def result(self, before, git=None):
        return compare(self.root, load_task_state(self.root), before, git)

    def test_focus_linkage_hint_on_new_unlinked_record(self):
        from agent_devtools.work.cli import _maintenance_text, _maintenance_visible
        self.task()
        self.knowledge('Existing', anchor=None)
        before = self.baseline()
        self.knowledge('Added', anchor=None, subject='other')
        result = self.result(before)
        self.assertEqual(['Added'], result['linkageCoverage']['selectedWithoutKnownLinks'])
        self.assertTrue(_maintenance_visible(result))
        self.assertIn('Added', _maintenance_text(result))

    def test_non_git_anchor_change_preserves_revision(self):
        self.task()
        p = self.file('src/store.py', 'old')
        k = self.knowledge()
        before = self.baseline()
        original = k.read_bytes()
        p.write_text('new')
        report = self.result(before)
        self.assertEqual('DIRECT', report['candidates'][0]['impact'])
        self.assertEqual('unchanged', report['candidates'][0]['revisionChange'])
        self.assertEqual('not-inferred', report['candidates'][0]['semanticFreshness'])
        self.assertEqual(original, k.read_bytes())

    def test_unrelated_file_change_not_direct(self):
        self.task()
        self.file('src/store.py', 'old')
        self.knowledge()
        before = self.baseline()
        self.file('other.txt', 'new')
        self.assertEqual([], self.result(before)['candidates'])

    def test_symbol_hash_ignores_neighbours_and_detects_decorators(self):
        self.task()
        path = self.file('src/store.py', '@cached\ndef price(qty):\n    return qty\n')
        self.knowledge(anchor='src/store.py#symbol:price')
        before = self.baseline()
        legacy = self.baseline()
        unit = legacy['observations']['src/store.py#symbol:price']
        unit.update(granularity='file', digest=unit.pop('fileDigest'))
        self.assertEqual([], self.result(legacy)['candidates'])
        path.write_text('def other(): pass\n' + path.read_text())
        self.assertEqual([], self.result(before)['candidates'])
        path.write_text(path.read_text().replace('@cached', '@fresh'))
        report = self.result(before)
        self.assertEqual('symbol', report['candidates'][0]['reasons'][0]['granularity'])
        self.assertEqual(1, report['sourceCoverage']['symbolAnchors'])

    def test_same_line_symbol_and_whole_file_are_independent(self):
        self.task()
        path = self.file('ui.js', 'function calculate(){return 1;} function display(){return 2;}')
        self.knowledge('R1', 'ui.js#symbol:calculate')
        self.knowledge('R2', 'ui.js', 'display')
        before = self.baseline()
        path.write_text(path.read_text().replace('return 2', 'return 3'))
        self.assertEqual(['R2'], [r['knowledgeId'] for r in self.result(before)['candidates']])
        path.write_text(path.read_text().replace('return 1', 'return 4'))
        self.assertEqual(2, self.result(before)['candidateCount'])

    def test_php_method_and_truncated_window(self):
        self.task()
        path = self.file("store.php", "<?php\nclass Stock {\n function save() {\n return 1;\n }\n function other() {return 2;}\n}")
        self.knowledge(anchor="store.php#symbol:Stock.save")
        before = self.baseline()
        path.write_text(path.read_text().replace("return 2", "return 3"))
        self.assertEqual([], self.result(before)["candidates"])
        path.write_text(path.read_text().replace("return 1", "return 4"))
        self.assertEqual("symbol", self.result(before)["candidates"][0]["reasons"][0]["granularity"])
        path.write_text("<?php\nclass Stock {\n function save() {\n" + "  $x++;\n" * 140 + "return 1;\n }\n}")
        before = self.baseline()
        path.write_text(path.read_text().replace("return 1", "return 2"))
        self.assertEqual("file", self.result(before)["candidates"][0]["reasons"][0]["granularity"])

    def test_missing_and_duplicate_symbol_fall_back_to_file(self):
        self.task()
        path = self.file('store.py', 'def save(): pass\n')
        self.knowledge(anchor='store.py#symbol:save')
        before = self.baseline()
        for content in ('def renamed(): pass', 'def save(): pass\ndef save(): pass', 'def save('):
            path.write_text(content)
            report = self.result(before)
            self.assertEqual(1, report['sourceCoverage']['fileFallbacks'])
            self.assertEqual('file', report['candidates'][0]['reasons'][0]['granularity'])
        ambiguous = self.baseline()
        path.write_text('def save(): pass')
        self.assertEqual(1, self.result(ambiguous)['candidateCount'])

    def test_section_neighbour_not_changed(self):
        self.task()
        p = self.file('docs/NOTES.md', '## Target\n\nInvariant\n\n## Other\nOld\n')
        self.knowledge(anchor='docs/NOTES.md#target')
        before = self.baseline()
        p.write_text('intro\n## Target\n\nInvariant\n\n## Other\nNew\n')
        self.assertEqual([], self.result(before)['candidates'])
        p.write_text('## Target\n\nChanged\n\n## Other\nNew\n')
        self.assertEqual('section', self.result(before)['candidates'][0]['reasons'][0]['granularity'])

    def test_deleted_anchor_unavailable(self):
        self.task()
        p = self.file('src/store.py', 'old')
        self.knowledge()
        before = self.baseline()
        p.unlink()
        result = self.result(before)
        self.assertEqual('source-unavailable', result['candidates'][0]['reasons'][0]['kind'])
        self.assertIn('src/store.py', result['sourceCoverage']['unavailableAnchors'])

    def test_outside_and_excluded_not_read(self):
        self.task()
        self.knowledge('A', '../private')
        self.knowledge('B', '.agent-work/private')
        self.config['ignore'] = ['private/**']
        self.write_config()
        self.file('private/a', 'secret')
        self.knowledge('C', 'private/a')
        before = self.baseline()
        self.assertEqual(2, before['unsupportedAnchors'])
        self.assertEqual('excluded', before['observations']['private/a']['status'])
        self.assertEqual(0, before['bytesRead'])

    def test_dirty_baseline_same_path_reedited(self):
        self.task()
        p = self.file('src/store.py', 'existing change')
        self.knowledge()
        git = {'available': True, 'head': 'head', 'changedFiles': [{'path': 'src/store.py'}]}
        before = self.baseline(git)
        self.assertFalse(self.result(before, git)['candidates'])
        p.write_text('additional change')
        result = self.result(before, git)
        self.assertEqual(['src/store.py'], result['changedPaths'])
        self.assertEqual('not-inferred', result['authorship'])

    def test_component_and_dependency_from_new_dirty_path(self):
        self.task()
        self.knowledge('A', '', 'geometry/materialization')
        self.knowledge('B', '', 'geometry/expressions')
        self.knowledge('C', '', 'inventory')
        before = self.baseline({'available': True, 'head': 'head', 'changedFiles': []})
        result = self.result(before, {'available': True, 'head': 'head', 'changedFiles': [{'path': 'src/new.py'}]})
        self.assertEqual({'A':'DIRECT','B':'RELATED'}, {r['knowledgeId']:r['impact'] for r in result['candidates']})
        self.assertEqual('same-head', result['gitComparison'])

    def test_changed_head_not_attributed(self):
        self.task()
        self.knowledge(anchor='')
        before = self.baseline({'available': True, 'head': 'a', 'changedFiles': []})
        result = self.result(before, {'available': True, 'head': 'b', 'changedFiles': [{'path': 'src/new.py'}]})
        self.assertFalse(result['candidates'])
        self.assertEqual('unavailable-or-head-changed', result['gitComparison'])

    def test_no_baseline_or_other_task(self):
        self.task()
        task = load_task_state(self.root)
        self.assertEqual('not-observed', advisory(self.root, task, None)['status'])
        self.assertEqual('not-observed', advisory(self.root, task, {'version':1,'taskId':'other'})['status'])

    def test_guidance_preflight_and_dedup(self):
        self.task()
        self.knowledge()
        p = self.file('src/store.py','old')
        task = load_task_state(self.root)
        observe(self.root, stage='begin', task=task, entry_action='started')
        p.write_text('new')
        self.assertEqual(1, maintenance_preview(self.root, task)['candidateCount'])
        first = observe(self.root, stage='complete', task=task, review='unchanged')
        self.assertIn('knowledge.affected', [h['id'] for h in first['hints']])
        second = observe(self.root, stage='complete', task=task, review='unchanged')
        self.assertNotIn('knowledge.affected', [h['id'] for h in second['hints']])
        parser = argparse.ArgumentParser()
        configure_work_parser(parser)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(err):
            code = main_work(self.root, parser.parse_args(['complete']))
        self.assertEqual(2, code)
        self.assertIn('Affected knowledge: 1', err.getvalue())
        self.assertEqual('active', load_task_state(self.root)['status'])

    def test_revision_and_source_observations_independent(self):
        self.task()
        self.file('src/store.py', 'unchanged')
        k = self.knowledge()
        before = self.baseline()
        data = json.loads(k.read_text());data['statement'] = 'Clarified invariant';k.write_text(json.dumps(data))
        report = self.result(before)
        self.assertFalse(report['candidates'])
        self.assertEqual(['R1'], report['revisionChanges']['changed']['ids'])

    def test_alias_exact_stable_and_stale(self):
        self.task()
        p = self.knowledge()
        projection = prepare_context(self.root, budget=3000)
        row = projection['knowledge'][0]
        alias = row['shortRef']; ref = row['revisionRef']
        self.assertEqual(ref, resolve(self.root, alias))
        self.assertEqual(ref, expand_context(self.root, alias)['reference'])
        self.assertEqual(alias, prepare_context(self.root, budget=3000)['knowledge'][0]['shortRef'])
        data = json.loads(p.read_text());data['statement']='Different body';p.write_text(json.dumps(data))
        new = prepare_context(self.root, budget=3000)['knowledge'][0]
        self.assertNotEqual(alias, new['shortRef'])
        self.assertEqual(ref, resolve(self.root, alias))
        with self.assertRaises(ContextProjectionError):
            expand_context(self.root, alias)
        with self.assertRaises(VerificationError):
            record_verification(self.root,label='stale',status='pass',criteria=[alias])
        result=record_verification(self.root,label='current',status='pass',criteria=[new['shortRef']])
        self.assertIn(new['revisionRef'], json.dumps(result))
        start_task(self.root, goal='Other task', replace=True)
        with self.assertRaises(ValueError):
            resolve(self.root, alias)

    def test_collision_never_reassigned(self):
        self.task()
        task = load_task_state(self.root)['taskId']
        a, b = 'knowledge:A@'+'a'*64, 'knowledge:B@'+'b'*64
        with patch('agent_devtools.work.short_refs._alias', return_value='~K000000000000'):
            self.assertIn(a, issue(self.root,task,[a,b]))
            self.assertNotIn(b, issue(self.root,task,[b]))
            self.assertEqual(a, resolve(self.root,'~K000000000000'))

    def test_compact_binding_stale_fallback(self):
        statement='Actual invariant.'
        digest=hashlib.sha256(statement.encode()).hexdigest()
        compact=validate_compact({'summary':'Authored cue', 'exceptions':['Old exception'], 'statementSha256':digest})
        row={'statement':statement,'compactKnowledge':compact}
        self.assertEqual('bound',compact_cue(row,120)['compactStatus'])
        row['statement']='New invariant.'
        self.assertEqual('stale',compact_cue(row,120)['compactStatus'])
        self.assertEqual('New invariant.',compact_cue(row,120)['summary'])
        self.assertEqual({},qualifiers(row))

    def test_recovery_scope_does_not_mutate_history(self):
        task={'scope':['geometry/materialization']}
        rows=[{'reference':'task:A','scope':['geometry/materialization'],'goal':'Direct', 'completionReview':{'acceptanceReview':'pending'}},
              {'reference':'task:B','scope':['geometry/expressions'],'goal':'Related'},
              {'reference':'task:C','scope':['inventory'],'goal':'Other'},
              {'reference':'task:D','scope':[],'goal':'Unknown'}]
        before=json.dumps(rows)
        report=classify_pending(self.root,task,rows)
        self.assertEqual({'direct':1,'related':1,'disjoint':1,'unknown':1},report['counts'])
        self.assertEqual('pending',report['related'][0]['acceptanceReview'])
        self.assertEqual(before,json.dumps(rows))

    def test_source_limits_reported(self):
        self.task()
        self.file('a.py','a');self.file('b.py','b')
        self.knowledge('A','a.py');self.knowledge('B','b.py')
        with patch('agent_devtools.work.knowledge_maintenance.MAX_SOURCES',1):
            before=self.baseline();report=self.result(before)
        self.assertEqual(1,report['sourceCoverage']['limitedPaths'])
        self.assertEqual(1,before['bytesRead'])

if __name__ == '__main__':
    unittest.main()
