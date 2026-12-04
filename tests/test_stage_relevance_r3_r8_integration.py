from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from io import StringIO
import json
import tempfile
import unittest
from pathlib import Path

from agent_devtools.context.cli import configure_parser, main as context_main
from agent_devtools.work.context_projection import last_projection_path, prepare_context
from agent_devtools.work.journal import events_for_task
from agent_devtools.work.knowledge import remember, validate_record
from agent_devtools.work.projection_delta import apply_delta, fingerprint
from agent_devtools.work.state import start_task, update_task
from test_stage_relevance_r1_integration import ShadowIntegrationTests


class ScopeIntegrationTests(unittest.TestCase):
    def test_promoted_knowledge_uses_event_time_scope_and_explicit_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "agent-tools.json").write_text(json.dumps({"version": 1, "work": {"profile": "research"}}))
            state = start_task(root, goal="two areas", scope=["documents"])
            update_task(root, add_findings=["document finding"], semantic_subjects={"findings": "documents/revision"})
            event = events_for_task(root, state["taskId"])[-1]
            self.assertEqual(["documents"], event["metadata"]["taskScope"])
            update_task(root, add_scope=["contracts"])
            record = remember(root, event_id=event["id"])
            self.assertEqual(["documents"], record["scope"])
            self.assertEqual("event-task", record["scopeProvenance"]["origin"])
            self.assertEqual(event["id"], record["sourceSession"]["eventId"])
            self.assertEqual(record["id"], remember(root, event_id=event["id"])["id"])
            overridden = remember(root, event_id=event["id"], scope=["contracts"])
            self.assertEqual(["contracts"], overridden["scope"])
            self.assertEqual("explicit", overridden["scopeProvenance"]["origin"])
            legacy = dict(record); legacy.pop("scopeProvenance")
            self.assertNotIn("scopeProvenance", validate_record(legacy))


# Reuse the existing R1 fixture without inheriting (and rerunning) its tests.
class ProjectionIntegrationTests(unittest.TestCase):
    setUp = ShadowIntegrationTests.setUp
    write_policy = ShadowIntegrationTests.write_policy
    record = ShadowIntegrationTests.record
    projection = ShadowIntegrationTests.projection
    shadow_path = ShadowIntegrationTests.shadow_path

    def test_opt_in_preference_compares_actual_selection_with_legacy(self):
        self.policy["knowledgeRelevance"] = {"version": 1, "scopeMap": {
            "documents": ["docs"], "contracts": ["contracts"]}}
        self.write_policy()
        base = self.projection()
        self.policy["knowledgeRelevance"]["selectionMode"] = "prefer"
        self.write_policy()
        target = self.projection()
        report = json.loads(self.shadow_path().read_text())
        self.assertEqual("ok", report["status"])
        self.assertEqual("prefer", report["selectionMode"])
        self.assertEqual(base["candidateRecords"], target["candidateRecords"])
        self.assertEqual(base["possiblyRelated"], target["possiblyRelated"])
        before, after = ({x["id"] for x in p["knowledge"]} for p in (base, target))
        self.assertEqual(sorted(before - after), report["displacedLegacySelectedIds"])
        self.assertEqual(sorted(after - before), report["addedSelectedIds"])
        self.assertEqual(base["knowledge"] != target["knowledge"], report["changesRetrieval"])
        self.assertLessEqual(target["estimatedTokens"], target["budget"])
        self.assertEqual(len(before), report["legacySelectedCount"])
        self.assertEqual(4, report["scopeOrigins"]["legacy"])
        prepare_context(self.root, stage="orient", paths=["docs/a.md"])
        report = json.loads(self.shadow_path().read_text())
        self.assertEqual(["docs"], report["pathHints"]["features"])
        self.assertFalse(report["pathHints"]["usedForSelection"])

    def test_context_cli_delta_reads_explicit_baseline_before_overwrite(self):
        self.projection()
        path = last_projection_path(self.root)
        base = json.loads(path.read_text())
        parser = argparse.ArgumentParser(); configure_parser(parser)
        args = parser.parse_args(["prepare", "--stage", "orient", "--json", "--delta-from", str(path)])
        stdout = StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(0, context_main(self.root, args))
        envelope = json.loads(stdout.getvalue())
        target = json.loads(path.read_text())
        self.assertEqual(fingerprint(target), fingerprint(apply_delta(base, envelope)))
        self.assertEqual("agent-devtools-context-projection", target["format"])
        stdout = StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(2, context_main(self.root, parser.parse_args(["prepare", "--delta-from", str(path)])))
        self.assertIn("requires --json", stdout.getvalue())


# Avoid unittest discovering the imported fixture's TestCase a second time.
del ShadowIntegrationTests

if __name__ == "__main__":
    unittest.main()
