from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_devtools.work.knowledge import (
    effective_lifecycle_statuses, effective_statuses, load_records,
    remember, set_lifecycle, supersede, validate_knowledge,
)
from agent_devtools.work.semantic_closeout import _represented, semantic_checkpoint
from agent_devtools.work.state import align_task, start_task, update_task


def record(ident, text, *, kind="decision", subject="geometry/identity",
           supersedes=(), lifecycle="active", status="active"):
    return {"id": ident, "kind": kind, "subject": subject, "statement": text,
            "supersedes": list(supersedes), "status": status, "lifecycleStatus": lifecycle}


class SemanticCloseoutSupersessionTests(unittest.TestCase):
    def represented(self, records, *, text="Old", kind="decision", subject="geometry/identity"):
        event = {"kind": kind, "subject": subject, "text": text}
        return _represented(event, records, effective_statuses(records),
                            effective_lifecycle_statuses(records))

    def test_exact_active_representation_unchanged(self):
        self.assertTrue(self.represented([record("a", "Old")]))
        self.assertFalse(self.represented([record("b", "New")]))

    def test_direct_and_transitive_supersession(self):
        a = record("a", "Old")
        b = record("b", "New", supersedes=["a"])
        c = record("c", "Newest", supersedes=["b"])
        self.assertTrue(self.represented([a, b]))
        self.assertTrue(self.represented([c, a, b]))
        self.assertTrue(self.represented([c, a, b], text="New"))
        self.assertFalse(self.represented([c, a, b], text="Never recorded"))

    def test_requirement_uses_same_rule(self):
        self.assertTrue(self.represented([
            record("a", "Old", kind="requirement"),
            record("b", "New", kind="requirement", supersedes=["a"]),
        ], kind="requirement"))

    def test_unrelated_active_record_does_not_cover(self):
        a = record("a", "Old", lifecycle="superseded")
        self.assertFalse(self.represented([a, record("b", "New")]))
        self.assertFalse(self.represented([a, record("b", "New", supersedes=["missing"])]))

    def test_wrong_kind_or_subject_cannot_bridge(self):
        a = record("a", "Old")
        for b in (record("b", "New", subject="other", supersedes=["a"]),
                  record("b", "New", kind="requirement", supersedes=["a"])):
            with self.subTest(b=b):
                self.assertFalse(self.represented([a, b]))
                self.assertFalse(self.represented([a, b, record("c", "Newest", supersedes=["b"])]))

    def test_rejected_or_historical_successor_does_not_cover(self):
        a = record("a", "Old")
        for lifecycle in ("rejected", "historical"):
            with self.subTest(lifecycle=lifecycle):
                b = record("b", "New", supersedes=["a"], lifecycle=lifecycle)
                self.assertFalse(self.represented([a, b]))
                self.assertFalse(self.represented([a, b, record("c", "Newest", supersedes=["b"])]))
        b = record("b", "New", supersedes=["a"], status="superseded")
        self.assertFalse(self.represented([a, b]))

    def test_cycle_without_active_successor_is_not_representation(self):
        self.assertFalse(self.represented([
            record("a", "Old", supersedes=["b"]), record("b", "New", supersedes=["a"]),
        ]))

    def test_branch_with_valid_successor_is_representation(self):
        self.assertTrue(self.represented([
            record("a", "Old"), record("b", "Rejected", supersedes=["a"], lifecycle="rejected"),
            record("c", "Accepted", supersedes=["a"]),
        ]))

    def test_explicit_rejection_of_original_not_overridden(self):
        self.assertFalse(self.represented([
            record("a", "Old", lifecycle="rejected"), record("b", "New", supersedes=["a"]),
        ]))


class SemanticCloseoutIntegrationTests(unittest.TestCase):
    def test_repeated_checkpoint_does_not_resurrect_old_decision(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "agent-tools.json").write_text('{"version":1,"work":{"profile":"research"}}', encoding="utf-8")
            start_task(root, goal="Revise geometry decision", scope=["geometry"])
            align_task(root, no_material_gaps=True)
            subject = "geometry/identity"
            def capture(text):
                update_task(root, add_decisions=[text], semantic_subjects={"decisions": subject})
                candidates = semantic_checkpoint(root)["requiredPromotions"]
                event = next(item for item in candidates if item["text"] == text)
                return remember(root, event_id=event["eventId"])
            old = capture("Old decision")
            new = capture("New decision")
            supersede(root, older_id=old["id"], newer_id=new["id"])
            self.assertTrue(validate_knowledge(root)["ok"])
            before = load_records(root)
            # Same operation as checkpoint --promote-required. Old code would
            # remember the retired decision again and introduce a conflict.
            for _ in range(2):
                for item in semantic_checkpoint(root)["requiredPromotions"]:
                    remember(root, event_id=item["eventId"])
                self.assertTrue(semantic_checkpoint(root)["clean"])
                self.assertTrue(validate_knowledge(root)["ok"])
                self.assertEqual(before, load_records(root))
            set_lifecycle(root, record_id=new["id"], lifecycle_status="rejected")
            self.assertFalse(semantic_checkpoint(root)["clean"])


if __name__ == "__main__":
    unittest.main()
