from __future__ import annotations

import copy
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_devtools.work.agent_context_view import (
    MAX_VIEWS, agent_view, load_view, render_context, render_full, store_view,
)
from agent_devtools.work.knowledge_compact import compact_cue, compact_fields, qualifiers, validate_compact


def projection(task_id="task-1", count=10):
    return {
        "format": "agent-devtools-context-projection", "formatVersion": 1,
        "task": {"taskId": task_id, "currentObjective": "Design revision lifecycle",
                 "originalObjective": "Design revision lifecycle", "activeScope": ["documents"],
                 "constraints": ["No migration"], "requirements": ["Preserve immutable revisions"],
                 "blockers": [], "nextAction": "Implement", "definitionOfDone": ["Verify"]},
        "operational": {"stage": "implementation", "requiredBeforeNextStage": ["verify"],
                        "blockers": [], "nextSafeAction": "Run tests"},
        "stage": "implementation", "query": "Design revision lifecycle", "scope": ["documents"],
        "paths": ["src/doc.py"], "omitted": {"irrelevant": 2}, "runtimeWarnings": [],
        "knowledge": [{"id": f"k-{i}", "kind": "decision", "subject": f"documents/revision/{i}",
                       "summary": f"Revision {i} must preserve the authoritative document and provenance.",
                       "summarySource": "authored", "constraints": ["Do not rewrite facts"],
                       "exceptions": ["Metadata only"], "mode": "cue", "score": 60,
                       "reason": ["scope:exact"], "expandRef": f"knowledge:k-{i}",
                       "scope": ["documents"], "confidence": "high"} for i in range(count)],
        "possiblyRelated": [{"id": "weak", "kind": "finding", "subject": "payment",
                             "summary": "The related item might be useful.", "mode": "related-cue"}],
        "efficiency": {"projectionId": "volatile"},
    }


class AgentViewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / ".agent-work" / "context-usage.sqlite3"
        self.base = projection()

    def issue(self, value=None, since=None):
        return render_context(self.root, self.db, value or self.base, since=since)

    def handle(self, value=None):
        return self.issue(value).splitlines()[0].split(" · ")[1]

    def test_view_includes_task_obligations_qualifiers_and_related(self):
        text = self.issue()
        for expected in ("No migration", "Preserve immutable revisions", "Run tests", "verify", "Metadata only", "Do not rewrite facts", "Possibly related", "excerpt; expand for full statement", "authored summary", "context expand <id>"):
            self.assertIn(expected, text)
        for omitted in ("score=", "scope:exact", "volatile"):
            self.assertNotIn(omitted, text)

    def test_explicit_handle_unchanged_ignores_ranking_and_telemetry(self):
        h = self.handle()
        target = copy.deepcopy(self.base)
        target["knowledge"][0]["score"] += 1
        target["knowledge"][0]["reason"] = ["another diagnostic"]
        target["efficiency"]["projectionId"] = "new"
        self.assertEqual(f"CONTEXT UNCHANGED · {h}", self.issue(target, h))
        self.assertTrue(self.issue(target).startswith("CONTEXT · "))

    def test_delta_detects_same_id_content_and_qualifier_changes(self):
        h = self.handle()
        target = copy.deepcopy(self.base)
        target["knowledge"][0]["summary"] = "Updated semantic rule"
        target["knowledge"][0]["exceptions"] = ["Different exception"]
        text = self.issue(target, h)
        self.assertTrue(text.startswith("CONTEXT UPDATE"))
        self.assertIn("Changed in knowledge: k-0", text)
        self.assertIn("Different exception", text)
        self.assertNotIn("Revision 3 must", text)

    def test_removal_movement_order_and_cleared_operational_fact(self):
        h = self.handle()
        target = copy.deepcopy(self.base)
        moved = target["knowledge"].pop(0)
        moved["mode"] = "related-cue"
        target["possiblyRelated"].append(moved)
        target["knowledge"].reverse()
        target["operational"]["requiredBeforeNextStage"] = []
        text = self.issue(target, h)
        for expected in ("Removed from knowledge projection: k-0 (not a lifecycle change)", "Added to possiblyRelated: k-0", "Order in knowledge:", "Required: none"):
            self.assertIn(expected, text)

    def test_explicit_missing_baseline_and_task_switch_fall_back(self):
        h = self.handle()
        for value, since in ((self.base, "bad"), (projection("other-task"), h), (projection(""), h)):
            with self.subTest(since=since, task=value["task"]["taskId"]):
                self.assertIn("Full context: no compatible retained baseline", self.issue(value, since))

    def test_large_delta_returns_full(self):
        h = self.handle(projection(count=1))
        target = projection(count=1)
        target["knowledge"][0]["id"] = "different"
        target["knowledge"][0]["summary"] = "Changed entire content"
        target["task"]["currentObjective"] = "Different objective"
        target["task"]["nextAction"] = "Different next"
        target["task"]["constraints"] = ["Replacement constraint"]
        target["task"]["requirements"] = ["Replacement requirement"]
        target["operational"]["requiredBeforeNextStage"] = ["New verification"]
        target["operational"]["nextSafeAction"] = "Run different tests"
        target["possiblyRelated"] = []
        result = self.issue(target, h)
        self.assertTrue(result.startswith("CONTEXT · "))

    def test_tampered_cache_ignored_and_rebuilt(self):
        h = self.handle()
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE context_agent_views SET body='{}' WHERE handle=?", (h,))
        self.assertIsNone(load_view(self.root, self.db, h))
        self.assertIn("Full context: no compatible retained baseline", self.issue(since=h))
        self.assertIsNotNone(load_view(self.root, self.db, h))

    def test_cache_is_bounded_and_project_scoped(self):
        first = self.handle()
        self.assertIsNone(load_view(self.root / "other", self.db, first))
        for i in range(MAX_VIEWS + 3):
            value = copy.deepcopy(self.base)
            value["task"]["nextAction"] = f"next-{i}"
            self.issue(value)
        with sqlite3.connect(self.db) as conn:
            n = conn.execute("SELECT count(*) FROM context_agent_views").fetchone()[0]
        self.assertEqual(MAX_VIEWS, n)
        self.assertIsNone(load_view(self.root, self.db, first))

    def test_byte_budget_and_failure_do_not_suppress_full_context(self):
        with patch("agent_devtools.work.agent_context_view.MAX_CACHE_BYTES", 1):
            result = self.issue()
        self.assertIn("CONTEXT · uncached", result)
        self.assertIn("Metadata only", result)
        self.db.parent.mkdir(exist_ok=True)
        self.db.write_text("not a database", encoding="utf-8")
        self.assertIn("Full context: view cache unavailable", self.issue())

    def test_collision_fails_closed(self):
        h = self.handle()
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE context_agent_views SET digest='other' WHERE handle=?", (h,))
        self.assertIsNone(store_view(self.root, self.db, agent_view(self.base)))

    def test_source_full_text_preserved(self):
        self.base["knowledge"][0].update(mode="full", statement="Full authoritative statement")
        self.base["knowledge"][0].pop("summary")
        text = render_full(agent_view(self.base), None)
        self.assertIn("Full authoritative statement", text)
        self.assertIn("Metadata only", text)


class CompactKnowledgeTests(unittest.TestCase):
    def test_valid_author_summary_not_mechanically_truncated(self):
        compact = compact_fields("Смысл " * 70, ["условие"], ["исключение"])
        record = {"statement": "Long statement", "compactKnowledge": compact}
        cue = compact_cue(record, 120)
        self.assertEqual(compact["summary"], cue["summary"])
        self.assertEqual("authored", cue["summarySource"])
        self.assertEqual(["исключение"], cue["exceptions"])
        self.assertEqual({"constraints": ["условие"], "exceptions": ["исключение"]}, qualifiers(record))
        self.assertEqual(compact, validate_compact(compact))

    def test_legacy_cue_contract_unchanged(self):
        statement = "A" * 200 + "unless exception"
        record = {"statement": statement, "summary": "unrelated legacy metadata"}
        self.assertEqual({"summary": "A" * 177 + "..."}, compact_cue(record, 180))
        self.assertEqual({}, qualifiers(record))

    def test_invalid_compact_structure_rejected(self):
        for value in (None, {}, {"summary": None}, {"summary": " "}, {"summary": "ok", "constraints": "no"}, {"summary": "ok", "exceptions": [1]}, {"summary": "ok", "extra": True}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_compact(value)
        with self.assertRaises(ValueError):
            compact_fields(None, ["constraint"])


if __name__ == "__main__":
    unittest.main()
