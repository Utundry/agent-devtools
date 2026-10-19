from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_devtools import handoff_tasks as tasks


class HandoffReceiptRetryTests(unittest.TestCase):
    def test_failed_receipt_write_is_recoverable_without_changing_result(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            original = tasks.create(root, goal='Test UI', kind='delegation')
            claimed = tasks.claim(root, original['id'], 'local-tester')
            receipt = root / 'outgoing.json'
            original_write = tasks.atomic_json_write

            def fail_receipt(path, payload):
                if Path(path) == receipt:
                    raise PermissionError('simulated receipt failure')
                return original_write(path, payload)

            with patch.object(tasks, 'atomic_json_write', side_effect=fail_receipt):
                with self.assertRaises(PermissionError):
                    tasks.complete(root, original['id'], claim_id=claimed['claimId'],
                                   outcome='fail', summary='Reproducible UI bug', receipt_out=receipt)

            saved = tasks.load(root, original['id'])
            self.assertEqual(saved['status'], 'result-ready')
            recovered = tasks.complete(root, original['id'], claim_id=claimed['claimId'],
                                       outcome='fail', summary='Reproducible UI bug', receipt_out=receipt)
            self.assertEqual(saved['result'], recovered)
            self.assertEqual(tasks.load(root, original['id']), saved)
            self.assertTrue(receipt.is_file())
            with self.assertRaises(tasks.TaskHandoffError):
                tasks.complete(root, original['id'], claim_id=claimed['claimId'],
                               outcome='pass', summary='Changed result')
            self.assertEqual(tasks.load(root, original['id']), saved)

    def test_failed_claim_token_cannot_reissue_receipt(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            original = tasks.create(root, goal='Test UI')
            claimed = tasks.claim(root, original['id'], 'tester')
            tasks.complete(root, original['id'], claim_id=claimed['claimId'],
                           outcome='pass', summary='OK')
            with self.assertRaises(tasks.TaskHandoffError):
                tasks.complete(root, original['id'], claim_id='wrong',
                               outcome='pass', summary='OK', receipt_out=root / 'receipt.json')
            self.assertFalse((root / 'receipt.json').exists())


if __name__ == '__main__':
    unittest.main()
