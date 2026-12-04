"""CS9.2: observed prospective intent and sticky revision-bound revocation."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from scripts.qualify_context_runtime import init_workspace, knowledge_record, approval, protected_rows
from agent_devtools.handoff import create_handoff, resume_handoff
from agent_devtools.work.context_recovery import rehydrate
from agent_devtools.work.context_residency import ResidencyError, retain_knowledge, revoke_applicability
from agent_devtools.work.context_units import resolve_unit
from agent_devtools.work.history_transfer import HistoryTransferError, decode_history, export_history
from agent_devtools.work.host_context import HostContextAdapter, HostContextError
from agent_devtools.work.journal import SemanticJournalError, append_event, journal_path
from agent_devtools.work.projection_delta import fingerprint
from agent_devtools.work.state import start_task, align_task, load_task_state, update_task, utc_now


def simulated(request):
    return {"mode": "simulated", "stateless": True, "requestFingerprint": fingerprint(request)}


class IntentTransitionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""})
        env.start()
        self.addCleanup(env.stop)
        self.base = Path(temp.name)
        self.root = self.base / "source"
        init_workspace(self.root)
        start_task(self.root, goal="Typography layout", scope=["docs"])
        align_task(self.root, no_material_gaps=True)
        self.reference = knowledge_record(self.root, "packaging", "release", "Preserve packaging signature.")
        retain_knowledge(self.root, [self.reference], reason="Reviewed packaging scope")
        self.host = HostContextAdapter(self.root, instructions="Original instructions", history=[
            {"role": "user", "content": "Continue typography"}])

    def deliver(self, plan):
        return self.host.replace(plan, approval=approval(plan), transport=simulated)

    def test_pre_action_path_restores_before_any_change(self):
        before = load_task_state(self.root)
        ordinary = self.host.prepare()
        self.assertEqual(1, ordinary["request"]["contextData"]["reserveSummary"]["count"], ordinary)
        self.deliver(ordinary)
        with self.assertRaisesRegex(HostContextError, "no matching"):
            self.host.assert_action_context(action_paths=["release/pack.py"])
        planned = self.host.prepare(action_paths=["release/pack.py"])
        self.assertIn("packaging", protected_rows(planned["request"]))
        self.assertEqual(["release/pack.py"], planned["request"]["contextData"]["actionIntent"]["paths"])
        self.assertIn("--path=release/pack.py", planned["request"]["contextData"]["reserveSummary"]["manifestCommand"])
        self.assertEqual(before, load_task_state(self.root))
        self.assertFalse((self.root / "release/pack.py").exists())
        self.deliver(planned)
        receipt = self.host.assert_action_context(action_paths=["release/pack.py"])
        self.assertEqual("fresh-local-input", receipt["status"])
        self.assertEqual("simulated", receipt["deliveryStatus"])
        self.assertFalse(receipt["providerContextVerified"])
        self.assertEqual(before, load_task_state(self.root))
        with self.assertRaisesRegex(HostContextError, "no matching"):
            self.host.assert_action_context(action_paths=["docs/a.md"])

    def test_scope_and_unknown_path_are_conservative(self):
        for kw in ({"action_scopes": ["release"]}, {"action_scopes": ["unmapped"]},
                   {"action_paths": ["unmapped/a.txt"]}):
            with self.subTest(kw=kw):
                plan = self.host.prepare(**kw)
                self.assertIn("packaging", protected_rows(plan["request"]))
                self.deliver(plan)
                self.assertEqual("fresh-local-input", self.host.assert_action_context(**kw)["status"])
        self.assertEqual(["docs"], load_task_state(self.root)["scope"])

    def test_changed_task_and_new_user_turn_invalidate_action_binding(self):
        intent = {"action_paths": ["release/pack.py"]}
        self.deliver(self.host.prepare(**intent))
        update_task(self.root, add_scope=["release"])
        with self.assertRaisesRegex(HostContextError, "stale"):
            self.host.assert_action_context(**intent)
        self.deliver(self.host.prepare(**intent))
        self.host.append("assistant", "Reviewed")
        self.host.append("user", "Another request")
        with self.assertRaisesRegex(HostContextError, "no matching"):
            self.host.assert_action_context(**intent)

    def test_invalid_targets_and_unacknowledged_delivery(self):
        for kw in ({"action_paths": ["../escape"]}, {"action_paths": ["/etc/config"]},
                   {"action_paths": "release/a.py"}, {"action_scopes": [" "]},
                   {"action_paths": ["release/**"]}, {"action_scopes": ["x"] * 65}):
            with self.subTest(kw=kw), self.assertRaises(HostContextError):
                self.host.prepare(**kw)
        intent = {"action_paths": ["release/pack.py"]}
        plan = self.host.prepare(**intent)
        self.host.replace(plan, approval=approval(plan))
        with self.assertRaisesRegex(HostContextError, "not acknowledged"):
            self.host.assert_action_context(**intent)
        plan = self.host.prepare(**intent)
        def fail(_):
            raise TimeoutError("fixture transport timeout")
        receipt = self.host.replace(plan, approval=approval(plan), transport=fail)
        self.assertEqual("unknown", receipt["delivery"]["status"])
        with self.assertRaisesRegex(HostContextError, "not acknowledged"):
            self.host.assert_action_context(**intent)

    def test_revocation_is_sticky_and_preserves_exact_content(self):
        before = resolve_unit(self.root, self.reference, include_content=True)
        first = revoke_applicability(self.root, self.reference, reason="Applies beyond packaging")
        self.assertTrue(first["added"])
        self.assertFalse(revoke_applicability(self.root, self.reference, reason="Applies beyond packaging")["added"])
        with self.assertRaisesRegex(ResidencyError, "different reason"):
            revoke_applicability(self.root, self.reference, reason="Other reason")
        with self.assertRaisesRegex(ResidencyError, "revoked"):
            retain_knowledge(self.root, [self.reference], reason="Do not silently reattest")
        current = resolve_unit(self.root, self.reference, include_content=True)
        self.assertEqual(before["content"], current["content"])
        self.assertEqual("retained", current["recovery"])
        self.assertEqual("revoked", current["scopeAttestation"])
        self.assertEqual(first["revocation"], current["applicabilityRevocation"])
        preview = self.host.prepare()["request"]["contextData"]
        self.assertEqual(0, preview["reserveSummary"]["count"])
        self.assertEqual("revoked", next(r for r in preview["pinnedKnowledge"] if r["id"] == "packaging")["scopeAttestation"])
        corrected = knowledge_record(self.root, "packaging", "release", "Revised: protect all packaging outputs.")
        self.assertNotEqual(self.reference, corrected)
        self.assertEqual("historical-retained-revision", resolve_unit(self.root, self.reference)["validity"])
        self.assertEqual(1, retain_knowledge(self.root, [corrected], reason="Reviewed corrected revision")["added"])

    def test_revocation_invalidates_prepared_and_delivered_action_context(self):
        intent = {"action_paths": ["docs/layout.md"]}
        first = self.host.prepare(**intent)
        self.deliver(first)
        self.assertEqual(1, self.host.active_input["contextData"]["reserveSummary"]["count"])
        stale = self.host.prepare(**intent)
        revoke_applicability(self.root, self.reference, reason="Applies to document provenance too")
        with self.assertRaisesRegex(HostContextError, "stale"):
            self.host.assert_action_context(**intent)
        with self.assertRaisesRegex(HostContextError, "stale or modified"):
            self.deliver(stale)
        self.assertEqual(first["request"], self.host.active_input)
        fresh = self.host.prepare(**intent)
        self.deliver(fresh)
        self.assertIn("packaging", protected_rows(self.host.active_input))
        self.assertEqual("fresh-local-input", self.host.assert_action_context(**intent)["status"])

    def test_history_transfer_preserves_revocation(self):
        receipt = revoke_applicability(self.root, self.reference, reason="Coverage was incomplete")
        bundle = self.base / "handoff.zip"
        create_handoff(self.root, out=bundle, include_context=False)
        target = self.base / "target"
        target.mkdir()
        resume_handoff(target, bundle, include_context=False)
        self.assertEqual(export_history(self.root), export_history(target))
        self.assertEqual(resolve_unit(self.root, self.reference, include_content=True),
                         resolve_unit(target, self.reference, include_content=True))
        self.assertEqual("ok", rehydrate(target, [self.reference])["status"])
        self.assertEqual("ok", resolve_unit(target, receipt["revocation"]["eventReference"])["status"])
        other = HostContextAdapter(target, instructions="Restored", history=self.host.history)
        self.assertIn("packaging", protected_rows(other.prepare()["request"]))

    def test_revocation_validation_and_corruption_fail_closed(self):
        with self.assertRaises(ResidencyError):
            revoke_applicability(self.root, "knowledge:packaging", reason="Missing digest")
        with self.assertRaises(ResidencyError):
            revoke_applicability(self.root, "knowledge:missing@" + "0" * 64, reason="Unknown revision")
        with self.assertRaises(SemanticJournalError):
            append_event(self.root, task_id=load_task_state(self.root)["taskId"],
                         kind="applicability-revocation", text="Bypass", created_at_utc=utc_now())
        revoke_applicability(self.root, self.reference, reason="Incorrect scope")
        data = decode_history(export_history(self.root))
        data["retained"] = []
        with self.assertRaises(HistoryTransferError):
            decode_history(json.dumps(data).encode())
        with closing(sqlite3.connect(journal_path(self.root))) as conn, conn:
            conn.execute("UPDATE semantic_events SET metadata_json='{}' WHERE kind='applicability-revocation'")
        with self.assertRaisesRegex(HostContextError, "retained residency unavailable"):
            self.host.prepare()
        self.assertEqual("unavailable", resolve_unit(self.root, self.reference)["status"])


if __name__ == "__main__":
    unittest.main()
