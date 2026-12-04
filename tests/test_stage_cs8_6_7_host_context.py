from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agent_devtools.work.host_context import HostContextAdapter, HostContextError, _project
from agent_devtools.work.projection_delta import fingerprint


def history_pair(index):
    return [{"role": "user", "content": f"Old request {index}: " + "x" * 400},
            {"role": "assistant", "content": f"Old answer {index}: " + "y" * 600}]


def approval(plan):
    return {"planFingerprint": plan["planFingerprint"], "scopeCurrent": True,
            "historyRetained": True, "reason": "Fixture: omitted turns captured in the retained transcript and reviewed context"}


def simulated(request):
    return {"mode": "simulated", "stateless": True, "requestFingerprint": fingerprint(request)}


def preview():
    return {"format": "agent-devtools-layered-working-set-preview", "formatVersion": 1,
            "taskId": "task-one", "task": {"currentObjective": "Edit docs", "constraints": ["Keep original"]},
            "operational": {"requiredPromotions": []}, "pendingTaskBoundaries": [],
            "pinnedKnowledge": [{"id": "global", "statement": "Preserve requirements"}],
            "protectedKnowledge": [{"id": "local", "statement": "Current design"}],
            "knowledge": [], "possiblyRelated": [], "deferredReferences": [],
            "reserveSummary": {"count": 100, "fingerprint": "a" * 64, "recovery": "retained-local-exact-revisions"},
            "restoreWhen": ["scope-overlap"], "levels": {"L0": ["task", "pinnedKnowledge"], "L1": ["protectedKnowledge"]}}


class HostContextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.working = preview()
        self.task_hash = "b" * 64
        mocked = patch("agent_devtools.work.host_context._project", side_effect=lambda *a, **k: (deepcopy(self.working), self.task_hash))
        self.project = mocked.start()
        self.addCleanup(mocked.stop)
        self.original = history_pair(1) + history_pair(2) + [{"role": "user", "content": "Latest user request"}]
        self.host = HostContextAdapter(self.root, instructions="Trusted instructions.\nKeep this exact.", history=self.original)

    def test_prepare_is_not_replacement_and_keeps_history(self):
        plan = self.host.prepare(keep_from=4)
        self.assertIsNone(self.host.active_input)
        self.assertFalse(plan["changesHostContext"])
        self.assertEqual("prepared", plan["status"])
        self.assertEqual(self.original, self.host.history)
        self.assertEqual(self.original[-1:], plan["request"]["messages"])
        self.assertEqual(self.working, plan["request"]["contextData"])
        self.assertEqual("Trusted instructions.\nKeep this exact.", plan["request"]["instructions"])
        self.assertEqual(fingerprint(self.original[:4]), plan["excludedPrefixFingerprint"])
        self.assertEqual(fingerprint(plan["request"]), plan["requestFingerprint"])
        self.assertNotIn("Old request", json.dumps(plan))
        self.assertGreater(plan["volumes"]["utf8BytesSaved"], 0)
        self.assertIsNone(plan["actualModelUsage"])

    def test_local_replacement_is_not_delivery(self):
        plan = self.host.prepare(keep_from=4)
        receipt = self.host.replace(plan, approval=approval(plan))
        self.assertEqual("local-input-replaced", receipt["status"])
        self.assertEqual("initial", receipt["replacementKind"])
        self.assertEqual("not-attempted", receipt["delivery"]["status"])
        self.assertEqual(plan["request"], self.host.active_input)
        self.assertEqual(self.original, self.host.history)
        self.assertEqual(2, self.project.call_count)

    def test_two_replacements_submit_only_new_complete_input(self):
        sent = []
        def transport(request):
            sent.append(deepcopy(request))
            return simulated(request)
        first = self.host.prepare()
        r1 = self.host.replace(first, approval=approval(first), transport=transport)
        self.host.append("assistant", "First response")
        self.host.append("user", "Second request")
        self.working["task"]["constraints"].append("New constraint")
        second = self.host.prepare(keep_from=6)
        r2 = self.host.replace(second, approval=approval(second), transport=transport)
        self.assertEqual(2, len(sent))
        self.assertEqual(first["request"], sent[0])
        self.assertEqual(second["request"], sent[1])
        self.assertEqual([{"role": "user", "content": "Second request"}], sent[1]["messages"])
        self.assertNotIn("previous_response_id", sent[1])
        self.assertNotIn("First response", json.dumps(sent[1]))
        self.assertEqual(r1["requestFingerprint"], r2["previousInputFingerprint"])
        self.assertEqual("changed", r2["replacementKind"])
        self.assertEqual("simulated", r2["delivery"]["status"])
        self.assertIsNone(r2["delivery"]["actualModelUsage"])
        self.assertEqual(7, len(self.host.history))
        self.assertFalse(r2["delivery"]["providerContextVerified"])

    def test_approval_and_exact_revision_required(self):
        plan = self.host.prepare(keep_from=4)
        for overrides in ({"scopeCurrent": False}, {"historyRetained": False}, {"planFingerprint": "x"}, {"reason": " "}):
            with self.subTest(overrides=overrides):
                with self.assertRaises(HostContextError):
                    self.host.replace(plan, approval={**approval(plan), **overrides}, transport=self.fail)
        self.assertIsNone(self.host.active_input)
        self.host.replace(plan, approval=approval(plan))
        with self.assertRaisesRegex(HostContextError, "stale or foreign"):
            self.host.replace(plan, approval=approval(plan), transport=self.fail)
        self.assertEqual(plan["request"], self.host.active_input)

    def test_modified_plan_even_with_recomputed_hash_is_rejected(self):
        plan = self.host.prepare(keep_from=4)
        plan["request"]["instructions"] = "Replace trusted instructions"
        plan["requestFingerprint"] = fingerprint(plan["request"])
        plan["planFingerprint"] = fingerprint({k: v for k, v in plan.items() if k != "planFingerprint"})
        with self.assertRaisesRegex(HostContextError, "stale or modified"):
            self.host.replace(plan, approval=approval(plan), transport=self.fail)
        self.assertIsNone(self.host.active_input)

    def test_changed_task_and_projection_reject_plan_preserving_old_input(self):
        initial = self.host.prepare()
        self.host.replace(initial, approval=approval(initial))
        for change in ("task", "projection"):
            plan = self.host.prepare(keep_from=4)
            if change == "task":
                self.task_hash = "c" * 64
            else:
                self.working["pinnedKnowledge"][0]["statement"] = "Updated invariant"
            with self.assertRaisesRegex(HostContextError, "stale or modified"):
                self.host.replace(plan, approval=approval(plan), transport=self.fail)
            self.assertEqual(initial["request"], self.host.active_input)

    def test_history_drift_and_foreign_session_rejected(self):
        plan = self.host.prepare(keep_from=4)
        foreign = HostContextAdapter(self.root, instructions="Trusted instructions.\nKeep this exact.", history=self.original)
        with self.assertRaisesRegex(HostContextError, "stale or foreign"):
            foreign.replace(plan, approval=approval(plan), transport=self.fail)
        self.host.append("assistant", "A")
        self.host.append("user", "B")
        with self.assertRaisesRegex(HostContextError, "stale or foreign"):
            self.host.replace(plan, approval=approval(plan), transport=self.fail)

    def test_no_truncation_or_unsupported_transcript(self):
        for boundary in (-1, 1, 3, 5, True):
            with self.subTest(boundary=boundary), self.assertRaises(HostContextError):
                self.host.prepare(keep_from=boundary)
        with self.assertRaisesRegex(HostContextError, "exceeds byte budget"):
            self.host.prepare(max_request_bytes=1024)
        with self.assertRaises(HostContextError):
            HostContextAdapter(self.root, instructions="", history=[{"role": "tool", "content": "data"}])
        self.host.append("assistant", "Done")
        with self.assertRaisesRegex(HostContextError, "pending user"):
            self.host.prepare()
        self.assertIsNone(self.host.active_input)

    def test_unknown_delivery_is_not_retry_or_rollback(self):
        plan = self.host.prepare(keep_from=4)
        attempted = []
        def failed(request):
            attempted.append(request)
            raise TimeoutError("sensitive transport detail")
        receipt = self.host.replace(plan, approval=approval(plan), transport=failed)
        self.assertEqual(1, len(attempted))
        self.assertEqual("unknown", receipt["delivery"]["status"])
        self.assertNotIn("sensitive transport detail", json.dumps(receipt))
        self.assertEqual(plan["request"], self.host.active_input)
        with self.assertRaises(HostContextError):
            self.host.replace(plan, approval=approval(plan), transport=failed)
        self.assertEqual(1, len(attempted))

    def test_ack_binding_simulated_usage_and_mutated_input(self):
        def mutation(request):
            request["messages"].clear()
            return simulated(request)
        for transport in (lambda r: {**simulated(r), "requestFingerprint": "bad"},
                          lambda r: {**simulated(r), "stateless": False},
                          lambda r: {**simulated(r), "usage": {"inputTokens": 1}}, mutation):
            plan = self.host.prepare(keep_from=4)
            receipt = self.host.replace(plan, approval=approval(plan), transport=transport)
            self.assertEqual("unknown", receipt["delivery"]["status"])
            self.assertIsNone(receipt["delivery"]["actualModelUsage"])
            self.assertEqual(plan["request"], self.host.active_input)

    def test_host_attested_usage_is_distinguished_from_verified_provider_context(self):
        plan = self.host.prepare(keep_from=4)
        def ack(request):
            return {"mode": "host-attested", "stateless": True, "requestFingerprint": fingerprint(request),
                    "providerRequestId": "fixture-provider-id", "usage": {"inputTokens": 7, "outputTokens": 3, "cachedInputTokens": 2}}
        receipt = self.host.replace(plan, approval=approval(plan), transport=ack)
        self.assertEqual("host-attested", receipt["delivery"]["status"])
        self.assertEqual(7, receipt["delivery"]["actualModelUsage"]["inputTokens"])
        self.assertFalse(receipt["delivery"]["providerContextVerified"])

    def test_copies_do_not_mutate_visible_history_or_active_input(self):
        self.original[0]["content"] = "mutated caller object"
        self.host.history[0]["content"] = "mutated view"
        self.assertIn("Old request", self.host.history[0]["content"])
        plan = self.host.prepare(keep_from=4)
        self.host.replace(plan, approval=approval(plan))
        self.host.active_input["messages"].clear()
        plan["request"]["messages"].clear()
        self.assertEqual(1, len(self.host.active_input["messages"]))

    def test_long_transcript_does_not_accumulate_active_inputs(self):
        host = HostContextAdapter(self.root, instructions="Original instructions")
        input_sizes, full_sizes = [], []
        for i in range(100):
            host.append("user", f"Request {i:03d}: " + "x" * 400)
            plan = host.prepare(keep_from=max(0, 2 * i - 2))
            receipt = host.replace(plan, approval=approval(plan), transport=simulated)
            self.assertEqual("simulated", receipt["delivery"]["status"])
            self.assertLessEqual(len(host.active_input["messages"]), 3)
            input_sizes.append(plan["volumes"]["candidateInputBytes"])
            full_sizes.append(plan["volumes"]["fullTranscriptInputBytes"])
            host.append("assistant", f"Answer {i:03d}: " + "y" * 600)
        self.assertEqual(200, len(host.history))
        self.assertEqual(1, len(set(input_sizes[1:])))
        self.assertGreater(full_sizes[-1], 20 * input_sizes[-1])


class ProjectGateTests(unittest.TestCase):
    def test_canonical_layered_preview_gate_and_task_race(self):
        task = {"taskId": "task-one", "goal": "Edit docs"}
        report = {"status": "ok", "changesHostContext": False, "counts": {"unaccountedLosses": 0},
                  "protected": {"overflow": False}, "preview": preview()}
        calls = []
        def loader(*args, **kwargs):
            calls.append(kwargs)
            return deepcopy(report)
        module = SimpleNamespace(prepare_context=loader)
        root = Path(".")
        with patch.dict(sys.modules, {"agent_devtools.work.context_projection": module}):
            with patch("agent_devtools.work.host_context.load_task_state", return_value=task):
                result, digest = _project(root, budget=1400, protected_budget=4000)
                self.assertEqual(preview(), result)
                self.assertEqual(fingerprint(task), digest)
                self.assertEqual({"include_preview": True, "residency_root": root, "layered": True, "protected_budget": 4000}, calls[0]["sanitation"])
                for invalid in ({"status": "blocked"}, {"counts": {"unaccountedLosses": 1}}, {"protected": {"overflow": True}}, {"preview": {"format": "legacy"}}):
                    with self.subTest(invalid=invalid), patch.object(module, "prepare_context", return_value={**report, **invalid}):
                        with self.assertRaises(HostContextError):
                            _project(root, budget=1400, protected_budget=4000)
            with patch("agent_devtools.work.host_context.load_task_state", side_effect=[task, {**task, "goal": "Changed"}]):
                with self.assertRaisesRegex(HostContextError, "task changed"):
                    _project(root, budget=1400, protected_budget=4000)


class LayeredRoundTripTests(unittest.TestCase):
    def test_real_retained_revision_returns_to_resident_input(self):
        # Use the actual SQLite retention and layered producer. Only the outer
        # retrieval facade is substituted with a deterministic test fixture.
        from agent_devtools.work.context_residency import retain_knowledge
        from agent_devtools.work.context_sanitation import build_sanitation
        from agent_devtools.work.knowledge import (KNOWLEDGE_FORMAT, KNOWLEDGE_VERSION, load_records,
                                                  effective_statuses, effective_lifecycle_statuses)
        from agent_devtools.work.state import start_task, align_task, load_task_state, update_task
        from agent_devtools.work.task_history import pending_boundaries
        import os

        class Policy:
            global_bit, unknown_bit = 4, 8

            def classify(self, paths):
                mask = 0
                for path in paths:
                    mask |= {"docs/a.md": 1, "release/pack.py": 2}.get(path, self.unknown_bit)
                return mask, {}

            def expand(self, mask):
                return mask, ()

        class Mapping:
            policy = Policy()

            def classify(self, scopes):
                bits = {"docs": 1, "release": 2}
                mask = 0
                for scope in scopes:
                    mask |= bits.get(scope, 8)
                return SimpleNamespace(state="UNKNOWN" if not mask or mask & 8 else "SCOPED", mask=mask)

            def record(self, record):
                return self.classify(record["scope"])

            def expand(self, classification):
                return classification.mask

        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""}):
            root = Path(td)
            start_task(root, goal="Review typography", scope=["docs"])
            align_task(root, no_material_gaps=True)
            path = root / ".agent-knowledge/decisions/packaging.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({
                "format": KNOWLEDGE_FORMAT, "formatVersion": KNOWLEDGE_VERSION,
                "id": "packaging", "kind": "decision", "subject": "release/packaging",
                "statement": "Preserve packaging signature.", "scope": ["release"],
                "status": "active", "lifecycleStatus": "active", "sourceSession": {},
                "anchors": [], "sourceRefs": [], "evidenceRefs": [], "supersedes": [], "changedFiles": [],
            }), encoding="utf-8")
            record = load_records(root)[0]
            ref = f"knowledge:packaging@{fingerprint(record)}"
            retain_knowledge(root, [ref], reason="Reviewed: release packaging only")

            def loader(project_root, *, budget, sanitation):
                state = load_task_state(project_root)
                records = load_records(project_root)
                baseline = {"task": {"taskId": state["taskId"], "currentObjective": state["goal"],
                                     "activeScope": state["scope"]},
                            "operational": {}, "scope": state["scope"], "paths": state["changedFiles"],
                            "knowledge": [], "possiblyRelated": []}
                return build_sanitation(baseline=baseline, records=records,
                                        lifecycle=effective_lifecycle_statuses(records),
                                        statuses=effective_statuses(records), state=state,
                                        closeout={"taskId": state["taskId"], "requiredPromotions": []},
                                        pending_tasks=pending_boundaries(project_root, current_task_id=state["taskId"]),
                                        mapping=Mapping(), residency_matches=set(), **sanitation)

            host = HostContextAdapter(root, instructions="Original instructions",
                                      history=history_pair(1) + [{"role": "user", "content": "Continue typography"}])
            module = SimpleNamespace(prepare_context=loader)
            with patch.dict(sys.modules, {"agent_devtools.work.context_projection": module}):
                first = host.prepare(keep_from=2)
                self.assertEqual(1, first["request"]["contextData"]["reserveSummary"]["count"])
                self.assertNotIn("Preserve packaging signature.", json.dumps(first["request"]))
                host.replace(first, approval=approval(first), transport=simulated)
                stale = host.prepare(keep_from=2)
                update_task(root, changed_files=["release/pack.py"])
                with self.assertRaisesRegex(HostContextError, "stale or modified"):
                    host.replace(stale, approval=approval(stale), transport=self.fail)
                self.assertEqual(first["request"], host.active_input)
                fresh = host.prepare(keep_from=2)
                host.replace(fresh, approval=approval(fresh), transport=simulated)
                self.assertEqual(0, host.active_input["contextData"]["reserveSummary"]["count"])
                self.assertIn("Preserve packaging signature.", json.dumps(host.active_input))
                self.assertNotIn("Old request", json.dumps(host.active_input))
                self.assertEqual(3, len(host.history))


if __name__ == "__main__":
    unittest.main()
