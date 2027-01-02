import unittest
from pathlib import Path
from unittest.mock import patch
from agent_devtools import delegate
from agent_devtools.work.state import TaskStateError


class DelegateWaitTests(unittest.TestCase):
    def wait(self, rows, timeout=1, states=None):
        with patch.object(delegate,"load_task_state",side_effect=states or (lambda root:dict(taskId="T"))), \
             patch.object(delegate,"_result",side_effect=rows), patch.object(delegate.time,"sleep"):
            return delegate.wait_for_check(Path("/unused"), "T", timeout=timeout)

    def test_wait_returns_verified_receipt_without_starting_work(self):
        with patch.object(delegate,"_start") as start:
            result=self.wait([dict(job="J",status="running"),dict(job="J",status="pass",checks=2)])
        self.assertEqual(result["status"],"pass")
        start.assert_not_called()

    def test_failed_wait_escalates_cause_without_automatic_retry(self):
        rows=[dict(job="J",status="running"),dict(job="J",status="fail",
              failureExcerpt=dict(text="AssertionError: 6 != 3"))]
        with patch.object(delegate,"_start") as start, self.assertRaisesRegex(TaskStateError,"6 != 3"):
            self.wait(rows)
        start.assert_not_called()

    def test_timeout_preserves_running_job(self):
        with patch.object(delegate,"_start") as start, self.assertRaisesRegex(TaskStateError,"retry complete later"):
            self.wait([dict(job="J",status="running")],timeout=0)
        start.assert_not_called()

    def test_task_or_job_switch_never_accepts_foreign_pass(self):
        with self.assertRaisesRegex(TaskStateError,"task changed"):
            self.wait([],states=lambda root:dict(taskId="OTHER"))
        with self.assertRaisesRegex(TaskStateError,"replaced"):
            self.wait([dict(job="J",status="running"),dict(job="K",status="pass")])
        with self.assertRaisesRegex(TaskStateError,"unavailable"):
            self.wait([None])

    def test_stale_pass_is_returned_for_native_reverification(self):
        result=self.wait([dict(job="J",status="stale")])
        self.assertEqual(result["status"],"stale")

    def test_completed_suppresses_only_current_validated_pass_notice(self):
        import contextlib
        import io
        import tempfile
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)
            (path/"jobs.sqlite").touch()
            for status, visible in (("pass",False),("stale",True),("fail",True)):
                stream=io.StringIO()
                with patch.object(delegate,"_directory",return_value=path), \
                     patch.object(delegate,"_result",return_value=dict(status=status,job="J")) as read, \
                     contextlib.redirect_stderr(stream):
                    delegate.notify(path,completed=True)
                self.assertEqual(bool(stream.getvalue()),visible)
                read.assert_called_once_with(path,consume=True,pending_only=True)
