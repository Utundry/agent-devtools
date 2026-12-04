"""CS9.3 reference host: typed transcript and atomic tool-group replacement."""
from __future__ import annotations

from copy import deepcopy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_devtools.work.host_context import HostContextAdapter, HostContextError
from agent_devtools.work.projection_delta import fingerprint


def simulated(request):
    return {"mode": "simulated", "stateless": True, "requestFingerprint": fingerprint(request)}


def approval(plan):
    return {"planFingerprint": plan["planFingerprint"], "scopeCurrent": True,
            "historyRetained": True, "reason": "Fixture: omitted groups reviewed and exact originals retained"}


def call(ident, **args):
    return {"id": ident, "name": "read_file", "arguments": args}


def summary(ref, text="Reviewed exact tool output; relevant finding retained."):
    return {"reference": ref, "summary": text}


class TypedHostTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.working = {"taskId": "task-one", "task": {"constraints": ["Keep original"]}}
        mocked = patch("agent_devtools.work.host_context._project", side_effect=lambda *a, **k: (deepcopy(self.working), "a" * 64))
        self.project = mocked.start()
        self.addCleanup(mocked.stop)
        self.host = HostContextAdapter(self.root, instructions="Original instructions", event_mode=True)
        self.host.append("user", "Read the relevant sources")

    def deliver(self, plan):
        return self.host.replace(plan, approval=approval(plan), transport=simulated)

    def complete_group(self, ident="call-a", body="file contents"):
        self.host.append_tool_calls([call(ident, path="src/a.py")])
        self.host.append_tool_result(ident, body)
        return self.host.tool_groups()["groups"][-1]["reference"]

    def test_text_mode_remains_v1(self):
        host = HostContextAdapter(self.root, instructions="Original instructions", history=self.host.history)
        plan = host.prepare()
        self.assertEqual(1, plan["request"]["formatVersion"])
        self.assertNotIn("eventProjection", plan)
        self.assertNotIn("tool_summaries", plan["parameters"])
        with self.assertRaises(HostContextError):
            host.append_tool_calls([call("a")])
        with self.assertRaises(HostContextError):
            host.tool_groups()
        with self.assertRaises(HostContextError):
            host.prepare(tool_summaries=[summary("tool-group:a@" + "0" * 64)])

    def test_parallel_group_pending_and_out_of_order_results(self):
        original = self.host.prepare()
        self.deliver(original)
        self.host.append_tool_calls([call("a", path="a"), call("b", path="b")])
        self.host.append_tool_result("b", "B")
        self.assertEqual({"groups": [], "pendingCallIds": ["a"]}, self.host.tool_groups())
        before = self.host.history
        for invalid in (lambda: self.host.prepare(), lambda: self.host.append("assistant", "premature"),
                        lambda: self.host.append("user", "new task"), lambda: self.host.append_tool_calls([call("c")]),
                        lambda: self.host.append_tool_result("b", "duplicate"),
                        lambda: self.host.append_tool_result("unknown", "orphan"),
                        lambda: self.host.append_tool_result("a", "uncertain", status="unknown")):
            with self.assertRaises(HostContextError):
                invalid()
            self.assertEqual(before, self.host.history)
            self.assertEqual(original["request"], self.host.active_input)
        self.host.append_tool_result("a", "A", status="error")
        self.assertEqual([], self.host.tool_groups()["pendingCallIds"])
        ref = self.host.tool_groups()["groups"][0]["reference"]
        recovered = self.host.recover_tool_group(ref)
        self.assertEqual(before[1:], recovered["content"]["events"][:-1])
        plan = self.host.prepare()
        self.assertEqual(2, plan["request"]["formatVersion"])
        self.assertEqual(self.host.history, plan["request"]["messages"])
        self.assertEqual(0, plan["eventProjection"]["summarizedGroups"])
        self.deliver(plan)
        self.host.append("assistant", "Done")
        self.host.append("user", "Next")
        with self.assertRaisesRegex(HostContextError, "cannot be reused"):
            self.host.append_tool_calls([call("a")])

    def test_large_result_replaced_atomically_with_authored_summary(self):
        body = "原始 source contents\n" * 10000
        ref = self.complete_group(body=body)
        full = self.host.history
        plan = self.host.prepare(tool_summaries=[summary(ref, "Preserve exact signature; original accessible.")])
        request = plan["request"]
        self.assertEqual(["user", "tool-group-summary"], [r["role"] for r in request["messages"]])
        self.assertEqual(ref, request["messages"][1]["reference"])
        self.assertNotIn(body, json.dumps(request, ensure_ascii=False))
        self.assertEqual(full, self.host.history)
        self.assertIsNone(self.host.active_input)
        sent = []
        receipt = self.host.replace(plan, approval=approval(plan), transport=lambda r: (sent.append(deepcopy(r)), simulated(r))[1])
        self.assertEqual([request], sent)
        self.assertEqual(full, self.host.history)
        self.assertEqual({"summarizedGroups": 1, "summarizedOriginalEvents": 2,
                          "projectedEvents": 2, "recovery": "host-transcript"}, receipt["eventProjection"])
        self.assertGreater(plan["volumes"]["utf8BytesSaved"], 100000)
        self.assertEqual(full[1:], self.host.recover_tool_group(ref)["content"]["events"])
        # Explicit choice, not sticky omission: the next unsummarized plan has the originals.
        self.assertEqual(full, self.host.prepare()["request"]["messages"])

    def test_parallel_summary_contains_neither_call_nor_results(self):
        self.host.append_tool_calls([call("a"), call("b")])
        self.host.append_tool_result("b", "B")
        self.host.append_tool_result("a", "", status="cancelled")
        ref = self.host.tool_groups()["groups"][0]["reference"]
        plan = self.host.prepare(tool_summaries=[summary(ref)])
        self.assertEqual(3, plan["eventProjection"]["summarizedOriginalEvents"])
        self.assertEqual(["user", "tool-group-summary"], [r["role"] for r in plan["request"]["messages"]])
        self.assertEqual(3, len(self.host.recover_tool_group(ref)["content"]["events"]))

    def test_multiple_groups_current_turn_and_suffix_boundary(self):
        self.host.append_tool_calls([call("a"), call("a-parallel")])
        self.host.append_tool_result("a", "A")
        self.host.append_tool_result("a-parallel", "B")
        a = self.host.tool_groups()["groups"][0]["reference"]
        b = self.complete_group("b")
        plan = self.host.prepare(tool_summaries=[summary(b), summary(a)])
        self.assertEqual([a, b], [r["reference"] for r in plan["request"]["messages"][1:]])
        self.assertEqual(2, plan["eventProjection"]["summarizedGroups"])
        self.host.append("assistant", "Done")
        index = len(self.host.history)
        self.host.append("user", "Next task")
        c = self.complete_group("c")
        # An odd index is valid in typed mode if it points to a user event.
        self.assertEqual(1, index % 2)
        self.assertEqual(["user", "tool-group-summary"], [r["role"] for r in self.host.prepare(keep_from=index, tool_summaries=[summary(c)])["request"]["messages"]])
        with self.assertRaisesRegex(HostContextError, "excluded group"):
            self.host.prepare(keep_from=index, tool_summaries=[summary(a)])
        for bad in (1, 2, index + 1):
            with self.assertRaises(HostContextError):
                self.host.prepare(keep_from=bad)
        self.assertEqual("ok", self.host.recover_tool_group(b)["status"])

    def test_history_restart_recovery_and_copies(self):
        calls = [call("a", path="src/a.py", flags=[1, True, None])]
        self.host.append_tool_calls(calls)
        calls[0]["arguments"]["flags"].clear()
        self.host.append_tool_result("a", "original")
        ref = self.host.tool_groups()["groups"][0]["reference"]
        original = self.host.recover_tool_group(ref)
        saved = json.loads(json.dumps(self.host.history))
        restored = HostContextAdapter(self.root, instructions="Restored", event_mode=True, history=saved)
        saved[1]["toolCalls"].clear()
        restored.history[1]["toolCalls"].clear()
        restored.recover_tool_group(ref)["content"]["events"].clear()
        self.assertEqual(original, restored.recover_tool_group(ref))
        plan = self.host.prepare(tool_summaries=[summary(ref)])
        with self.assertRaisesRegex(HostContextError, "stale or foreign"):
            restored.replace(plan, approval=approval(plan))
        self.assertEqual("ok", restored.recover_tool_group(ref)["status"])

    def test_pending_survives_restart(self):
        self.host.append_tool_calls([call("a"), call("b")])
        self.host.append_tool_result("b", "B")
        restored = HostContextAdapter(self.root, instructions="Restored", history=self.host.history, event_mode=True)
        self.assertEqual(["a"], restored.tool_groups()["pendingCallIds"])
        with self.assertRaisesRegex(HostContextError, "pending tool operation"):
            restored.prepare()
        restored.append_tool_result("a", "A")
        self.assertEqual(4, len(restored.prepare()["request"]["messages"]))

    def test_mismatch_and_invalid_summaries_fail_without_replacement(self):
        ref = self.complete_group("a")
        original = self.host.prepare()
        self.deliver(original)
        stale = ref.rsplit("@", 1)[0] + "@" + "0" * 64
        for refs in ([summary(stale)], [summary("tool-group:missing@" + "0" * 64)],
                     [summary(ref), summary(ref)], [summary(ref, " ")], [summary(ref, "x" * 4097)],
                     [{"reference": ref, "summary": "x", "extra": True}]):
            with self.subTest(refs=refs[:1]), self.assertRaises(HostContextError):
                self.host.prepare(tool_summaries=refs)
            self.assertEqual(original["request"], self.host.active_input)
        with self.assertRaisesRegex(HostContextError, "revision mismatch"):
            self.host.recover_tool_group(stale)
        with self.assertRaisesRegex(HostContextError, "unavailable"):
            self.host.recover_tool_group("tool-group:missing@" + "0" * 64)

    def test_pending_and_malformed_history_rejected_at_ingress(self):
        invalid = [[{"role": "tool", "callId": "x", "status": "ok", "content": "orphan"}],
                   [{"role": "user", "content": "a"}, {"role": "tool-group-summary", "reference": "x", "content": "fake"}],
                   [{"role": "user", "content": "a"}, {"role": "assistant", "toolCalls": [call("a"), call("a")]}],
                   [{"role": "user", "content": "a"}, {"role": "assistant", "toolCalls": [call("a", val=float("nan"))]}],
                   [{"role": "user", "content": "a"}, {"role": "assistant", "toolCalls": [call("a", val={1: "x"})]}],
                   [{"role": "user", "content": "a"}, {"role": "assistant", "toolCalls": [call("a", val=(1, 2))]}]]
        for history in invalid:
            with self.subTest(history=history), self.assertRaises(HostContextError):
                HostContextAdapter(self.root, instructions="", event_mode=True, history=history)
        before = self.host.history
        for calls in ([], [call("a"), call("a")], [call("a", val=float("inf"))], [call(str(i)) for i in range(33)]):
            with self.assertRaises(HostContextError):
                self.host.append_tool_calls(calls)
            self.assertEqual(before, self.host.history)

    def test_budget_refusal_and_no_partial_recovery(self):
        ref = self.complete_group(body="x" * 10000)
        with self.assertRaisesRegex(HostContextError, "byte budget"):
            self.host.prepare(max_request_bytes=1024)
        with self.assertRaisesRegex(HostContextError, "byte budget"):
            self.host.recover_tool_group(ref, max_bytes=1024)
        self.assertIsNone(self.host.active_input)
        plan = self.host.prepare(tool_summaries=[summary(ref)])
        self.assertEqual("ok", self.host.recover_tool_group(ref)["status"])
        self.deliver(plan)

    def test_summary_requires_recoverable_exact_group(self):
        ref = self.complete_group(body="x" * 4000)
        with patch("agent_devtools.work.agent_events.MAX_RECOVERY_BYTES", 1024):
            with self.assertRaisesRegex(HostContextError, "exact recovery limit"):
                self.host.prepare(tool_summaries=[summary(ref)])
        self.assertIsNone(self.host.active_input)
        self.assertEqual("ok", self.host.recover_tool_group(ref)["status"])

    def test_tampered_plan_and_changed_history_rejected(self):
        ref = self.complete_group()
        first = self.host.prepare(tool_summaries=[summary(ref)])
        self.deliver(first)
        modified = self.host.prepare(tool_summaries=[summary(ref)])
        modified["request"]["messages"][1]["content"] = "altered summary"
        modified["requestFingerprint"] = fingerprint(modified["request"])
        modified["planFingerprint"] = fingerprint({k: v for k, v in modified.items() if k != "planFingerprint"})
        with self.assertRaisesRegex(HostContextError, "stale or modified"):
            self.host.replace(modified, approval=approval(modified), transport=self.fail)
        stale = self.host.prepare(tool_summaries=[summary(ref)])
        self.host.append_tool_calls([call("b")])
        with self.assertRaisesRegex(HostContextError, "stale or foreign"):
            self.host.replace(stale, approval=approval(stale), transport=self.fail)
        self.assertEqual(first["request"], self.host.active_input)

    def test_unknown_transport_and_busy_state(self):
        ref = self.complete_group()
        plan = self.host.prepare(tool_summaries=[summary(ref)])
        attempted = []
        def transport(request):
            attempted.append(request)
            with self.assertRaisesRegex(HostContextError, "replacement in progress"):
                self.host.append_tool_calls([call("during-send")])
            raise TimeoutError("sensitive response")
        receipt = self.host.replace(plan, approval=approval(plan), transport=transport)
        self.assertEqual("unknown", receipt["delivery"]["status"])
        self.assertNotIn("sensitive response", json.dumps(receipt))
        self.assertEqual(1, len(attempted))
        self.assertEqual("ok", self.host.recover_tool_group(ref)["status"])
        with self.assertRaises(HostContextError):
            self.host.replace(plan, approval=approval(plan), transport=transport)
        self.assertEqual(1, len(attempted))


class TypedRuntimeIntegrationTests(unittest.TestCase):
    def test_prospective_scope_and_tool_groups_use_same_runtime(self):
        from scripts.qualify_context_runtime import init_workspace, knowledge_record, protected_rows
        from agent_devtools.work.context_residency import retain_knowledge
        from agent_devtools.work.state import start_task, align_task, load_task_state
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"AGENT_DEVTOOLS_WORK_ROOT": ""}):
            root = Path(td) / "workspace"
            init_workspace(root)
            start_task(root, goal="Typography layout", scope=["docs"])
            align_task(root, no_material_gaps=True)
            ref = knowledge_record(root, "packaging", "release", "Preserve packaging signature.")
            retain_knowledge(root, [ref], reason="Reviewed packaging scope")
            host = HostContextAdapter(root, instructions="Trusted instructions", event_mode=True)
            host.append("user", "Continue typography")
            host.append_tool_calls([call("read", path="docs/layout.md")])
            host.append_tool_result("read", "layout investigation\n" * 1000)
            tool_ref = host.tool_groups()["groups"][0]["reference"]
            before = load_task_state(root)
            first = host.prepare(tool_summaries=[summary(tool_ref)])
            self.assertEqual(1, first["request"]["contextData"]["reserveSummary"]["count"], first)
            intent = {"action_paths": ["release/pack.py"]}
            fresh = host.prepare(tool_summaries=[summary(tool_ref)], **intent)
            self.assertIn("packaging", protected_rows(fresh["request"]))
            self.assertEqual(before, load_task_state(root))
            host.replace(fresh, approval=approval(fresh), transport=simulated)
            self.assertEqual("fresh-local-input", host.assert_action_context(**intent)["status"])
            host.append_tool_calls([call("edit", path="release/pack.py")])
            with self.assertRaises(HostContextError):
                host.assert_action_context(**intent)
            with self.assertRaisesRegex(HostContextError, "pending tool operation"):
                host.prepare(tool_summaries=[summary(tool_ref)], **intent)
            host.append_tool_result("edit", "No write performed; fixture only", status="cancelled")
            fresh = host.prepare(tool_summaries=[summary(tool_ref)], **intent)
            self.assertIn("packaging", protected_rows(fresh["request"]))
            self.assertEqual(4, fresh["eventProjection"]["projectedEvents"])
            self.assertEqual("ok", host.recover_tool_group(tool_ref)["status"])


if __name__ == "__main__":
    unittest.main()
