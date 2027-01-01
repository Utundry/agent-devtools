import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent_devtools import cli, inference, maiden
from agent_devtools.core import inference_fixtures as fixtures


class InfrastructureFixtures(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.root = home / "repo"
        self.root.mkdir()
        (self.root / "agent-tools.json").write_text(json.dumps(dict(version=1,
            inference=dict(allowZones=[], allowData=[]))))
        self.path = home / "extensions/inference-fixtures.v1.json"
        self.path.parent.mkdir()
        env = patch.dict(os.environ, AGENT_DEVTOOLS_HOME=str(home))
        env.start()
        self.addCleanup(env.stop)
        self.provider = dict(zone="lan", url="https://192.168.10.1/v1",
                             apiKeyFile="secrets/test.key", models=dict(generate="tiny", embed="small"))
        self.save()

    def save(self, **changes):
        config = dict(version=1, providers=dict(server=dict(self.provider, **changes)))
        self.path.write_text(json.dumps(config))

    def test_isolated_offline_plan_and_no_heartbeat(self):
        output = io.StringIO()
        with patch.object(cli, "discover_project_root", return_value=self.root), contextlib.redirect_stdout(output), \
                patch.object(maiden, "pulse") as pulse, patch("agent_devtools.core.inference_client._credential") as key:
            self.assertEqual(cli.main(["inference","plan","--infra","--operation","embed",
                                       "--data","synthetic","--json"]), 0)
            pulse.assert_not_called()
            key.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())["providers"][0]["model"], "small")
        for data in inference.DATA:
            self.assertFalse(inference.plan(self.root, "embed", data)["providers"])
            if data != "synthetic":
                with self.assertRaises(ValueError):
                    fixtures.plan(self.root, "embed", data)
        with self.assertRaises(ValueError):
            maiden.route_for(self.root, "server", synthetic=True)

    def test_private_targets_only(self):
        for changes in (dict(zone="cloud"), dict(url="https://8.8.8.8/v1"),
                        dict(url="http://192.168.10.1:1234/v1",autoTrustLan=True),
                        dict(zone="local",url="http://localhost/v1"),
                        dict(models=dict(rerank="tiny")), dict(ssh={}), dict(apiKeyEnv="FOO")):
            self.save(**changes)
            with self.assertRaises(ValueError):
                fixtures.plan(self.root, "generate", "synthetic")
        self.save()
        with self.assertRaises(ValueError):
            fixtures.plan(self.path.parent.parent, "embed", "synthetic")

    def test_revocation_stops_before_next_pair(self):
        def revoke(route, pair):
            self.path.unlink()
            return "distinct", "test"
        with patch.object(maiden, "review", side_effect=revoke) as model:
            with self.assertRaisesRegex(ValueError, "profile changed"):
                fixtures.generation(self.root, "server", False)
            model.assert_called_once()

    def test_probe_cooldown_and_fixed_body(self):
        payload = b'{"model":"small","data":[{"embedding":[1,2]}]}'
        with patch("agent_devtools.core.inference_client._request", return_value=payload) as sent:
            fixtures.probe(self.root, "server", "embed")
            self.assertEqual(sent.call_args.args[3], {"input": "Synthetic connectivity test."})
            with self.assertRaisesRegex(ValueError, "cooldown"):
                fixtures.probe(self.root, "server", "embed")
            sent.assert_called_once()

    def test_busy_foreground_prevents_send(self):
        with maiden.database() as db:
            db.execute("UPDATE control SET cooldown=9999999999")
        with patch.object(fixtures.time, "monotonic", side_effect=[0,121]), patch.object(maiden, "review") as model:
            with self.assertRaisesRegex(ValueError, "foreground workload"):
                fixtures.generation(self.root, "server", False)
            model.assert_not_called()
