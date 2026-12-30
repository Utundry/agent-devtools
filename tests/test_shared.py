import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agent_devtools import shared


class SharedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        env = patch.dict(os.environ, AGENT_DEVTOOLS_HOME=str(base / "private"))
        env.start()
        self.addCleanup(env.stop)
        self.parser = argparse.ArgumentParser()
        shared.configure(self.parser)
        self.pro = base / "pro"
        self.id = base / "id"
        self.personal = base / "personal"
        for root, name in [(self.pro, "gipric.pro"), (self.id, "gipric.id"), (self.personal, None)]:
            root.mkdir()
            config = {"version": 1, "work": {"profile": "general"}}
            if name:
                config["projectId"] = name
            (root / "agent-tools.json").write_text(json.dumps(config))

    def cmd(self, root, *args):
        return shared.execute(root, self.parser.parse_args(args))

    def cli(self, root, *args, expected=0):
        proc = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / "agent.py"), *args],
                              cwd=root, capture_output=True, text=True)
        self.assertEqual(expected, proc.returncode, proc.stderr + proc.stdout[:300])
        return json.loads(proc.stdout) if "--json" in args and not expected else proc.stdout

    def propose(self, subject="style", text="Prefer declarative definitions", *args):
        return self.cmd(self.pro, "propose", "preference", subject, text, "--evidence", "example", *args)["id"]

    def confirm(self, ident, rev="1"):
        return self.cmd(self.personal, "confirm", ident, "--revision", rev, "--user-approved")

    def test_revision_and_explicit_authority(self):
        ident = self.propose("style", "Prefer declarative definitions", "--observed")
        self.assertFalse(shared.entry(self.id, "gipric.id", "style"))
        self.cli(self.pro, "shared", "confirm", ident, "--revision", "1", expected=2)
        self.assertEqual("pending", self.cmd(self.id, "read", ident)["status"])
        self.assertEqual(ident, self.propose())
        self.confirm(ident)
        self.assertEqual("observed", self.cmd(self.id, "read", ident)["source"])
        self.cmd(self.pro, "revise", ident, "Use a table for routing", "--revision", "1", "--evidence", "review")
        self.assertEqual(1, shared.entry(self.id, "gipric.id", "")["items"][0]["revision"])
        with self.assertRaises(ValueError):
            self.confirm(ident)
        self.confirm(ident, "2")
        self.assertEqual("superseded", self.cmd(self.id, "read", ident, "--revision", "1")["status"])
        self.assertEqual(2, shared.entry(self.id, "gipric.id", "")["items"][0]["revision"])
        self.cmd(self.id, "deprecate", ident, "--revision", "2", "--user-approved")
        self.assertFalse(shared.entry(self.id, "gipric.id", ""))

    def test_scope_and_feedback_never_apply_configuration(self):
        ident = self.cmd(self.pro, "propose", "configuration", "threshold", "Evaluate 0.49",
                         "--evidence", "14 questions", "--tag", "php", "--tag", "web",
                         "--target", "gipric.id")["id"]
        self.confirm(ident)
        self.assertFalse(shared.entry(self.id, "gipric.id", "threshold"))
        path = self.id / "agent-tools.json"
        config = json.loads(path.read_text())
        config["sharedKnowledge"] = {"tags": ["php", "web"]}
        path.write_text(json.dumps(config))
        before = path.read_bytes()
        self.assertFalse(shared.entry(self.id, "other", "threshold"))
        self.assertEqual(ident, shared.entry(self.id, "gipric.id", "")["items"][0]["id"])
        self.cmd(self.id, "feedback", ident, "--revision", "1", "--result", "limited", "--evidence", "Extra noise")
        row = self.cmd(self.pro, "read", ident)
        self.assertEqual("limited", row["feedback"]["gipric.id"]["result"])
        self.assertEqual(before, path.read_bytes())
        config["sharedKnowledge"]["enabled"] = False
        path.write_text(json.dumps(config))
        self.assertFalse(shared.entry(self.id, "gipric.id", "threshold"))

    def test_begin_no_context_budget_and_private_evidence(self):
        for i in range(4):
            self.confirm(self.propose(f"style{i}", f"Recommendation {i}"))
        first = self.cli(self.personal, "begin", "--goal", "Read project", "--no-context", "--json")
        self.assertNotIn("sharedKnowledge", first)
        result = self.cli(self.personal, "begin", "--json")["sharedKnowledge"]
        self.assertEqual((3, 1), (len(result["items"]), result["omitted"]))
        self.assertNotIn("evidence", result["items"][0])
        self.assertIn("Shared advice", self.cli(self.personal, "begin"))
        self.assertEqual(4, self.cmd(self.personal, "search", "EXAMPLE")["total"])

    def test_completion_captures_only_an_explicit_successful_draft(self):
        self.cli(self.id, "begin", "--goal", "Inspect callback")
        option = ["--suggest-practice", "oidc-flow", "Check callback state", "Two tests passed"]
        self.cli(self.id, "work", "complete", *option, expected=2)
        self.assertFalse(shared._path(self.id).exists())
        result = self.cli(self.id, "complete", "unchanged", "not-applicable", "Inspection only",
                          *option, "--json", "--verify", "--", sys.executable, "-c", "print(42)")
        suggestion = result["sharedSuggestion"]
        self.assertEqual("pending", suggestion["status"])
        self.assertFalse(shared.entry(self.pro, "gipric.pro", "callback"))
        self.confirm(suggestion["id"])
        self.assertFalse(shared.entry(self.pro, "gipric.pro", "materials"))
        self.assertEqual(suggestion["id"], shared.entry(self.pro, "gipric.pro", "OIDC callback")["items"][0]["id"])

    def test_local_feedback_and_deduplication(self):
        args = ["propose", "practice", "navigation", "Read symbols first", "--evidence", "12 lines"]
        item = self.cmd(self.pro, *args)
        ident = item["id"]
        self.confirm(ident)
        self.assertTrue(self.cmd(self.id, *args)["duplicate"])
        self.cmd(self.id, "feedback", ident, "--revision", "1", "--result", "unsuitable",
                 "--evidence", "No symbol index")
        self.assertFalse(shared.entry(self.id, "gipric.id", "navigation"))
        self.assertIn("items", shared.entry(self.pro, "gipric.pro", "navigation"))
        self.cmd(self.pro, "revise", ident, "Read symbols if indexed", "--evidence", "fallback tested",
                 "--revision", "1")
        self.confirm(ident, "2")
        self.assertIn("items", shared.entry(self.id, "gipric.id", "navigation"))
        self.assertEqual({}, self.cmd(self.id, "read", ident)["feedback"])

    def test_invalid_store_fails_soft_without_replacement(self):
        path = shared._path(self.id)
        self.assertFalse(shared.entry(self.id, "gipric.id", ""))
        self.assertFalse(path.exists())
        path.parent.mkdir(parents=True)
        path.write_text('{"version":42,"records":[]}')
        self.assertIn("warning", self.cli(self.id, "begin", "--goal", "test", "--json")["sharedKnowledge"])
        with self.assertRaises(ValueError):
            self.propose()
        self.assertEqual('{"version":42,"records":[]}', path.read_text())

    def configure_trials(self, root):
        config = root / "agent-tools.json"
        data = json.loads(config.read_text())
        data.update(knowledgeSources={"markdown": {"include": ["rules.md"]}},
                    languageProfile={"primary": "en", "languages": ["en", "ru"]},
                    ui={"verbosity": "verbose"},
                    inference={"retrieval": {"provider": "private-host", "prefix": "qwen3", "minScore": 0.55}})
        config.write_text(json.dumps(data))
        (root / "rules.md").write_text(
            '# One\n<!-- knowledge: {"id":"D-TEST","kind":"decision","subject":"fixture/navigation","status":"active"} -->\n\n'
            'Resolve symbolic references.\n')
        cases = root / "cases.json"
        cases.write_text(json.dumps([{"query": "unshared secret phrase", "expect": ["D-TEST"]},
                                     {"query": "other negative control", "expect": []}]))
        return str(cases)

    def test_scored_settings_replay_without_exporting_cases_or_provider(self):
        from agent_devtools.core import shared_settings as settings
        source = self.configure_trials(self.pro)
        destination = self.configure_trials(self.id)
        provider = dict(url="http://private-host:1234/v1", models={"embed": "private-model"})
        args = ["benchmark", settings.THRESHOLD, "0.49", "--cases", source, "--save"]
        before = (self.id / "agent-tools.json").read_bytes()
        with patch("agent_devtools.inference._authorized", return_value=provider) as auth, \
                patch("agent_devtools.core.inference_benchmark.cached_vectors",
                      return_value=[[1., 0.], [.5, .866], [.46, .888]]) as vectors:
            with self.assertRaisesRegex(ValueError, "send-queries"):
                self.cmd(self.pro, *args)
            vectors.assert_not_called()
            result = self.cmd(self.pro, *args, "--also", "0.4", "--send-queries")
            vectors.assert_called_once()
            self.assertTrue(any(c.args[-1] == "comparison-query" for c in auth.call_args_list))
            self.assertEqual([2], result["alternatives"][0]["regressions"])
            self.assertEqual([1], result["improvements"])
            self.assertEqual(.49, result["trial"]["value"])
            ident = result["proposal"]["id"]
            self.assertFalse(shared.entry(self.id, "gipric.id", "retrieval"))
            self.confirm(ident)
            self.assertEqual(ident, shared.entry(self.id, "gipric.id", "retrieval")["items"][0]["id"])
            self.assertEqual(1, vectors.call_count)
            compare = ["compare", ident, "--revision", "1"]
            retest = self.cmd(self.id, *compare, "--cases", destination, "--send-queries")
            self.assertTrue(retest["local"]["eligible"])
            self.assertEqual(2, vectors.call_count)
            provider["models"]["embed"] = "different"
            self.assertFalse(self.cmd(self.id, *compare)["compatible"])
            self.assertFalse(shared.entry(self.id, "gipric.id", "retrieval"))
            with self.assertRaisesRegex(ValueError, "incompatible"):
                self.cmd(self.id, *compare, "--cases", destination, "--send-queries")
            self.assertEqual(2, vectors.call_count)
        self.assertEqual(before, (self.id / "agent-tools.json").read_bytes())
        stored = shared._path(self.id).read_text()
        for value in ("private-host", "private-model", "http:", "D-TEST", "secret phrase",
                      "negative control", str(self.pro), "Resolve symbolic references"):
            self.assertNotIn(value, stored)

    def test_offline_trials_and_no_improvement(self):
        cases = self.configure_trials(self.pro)
        Path(cases).write_text(json.dumps([{"query": "D-TEST", "expect": ["D-TEST"]}]))
        with patch("agent_devtools.core.inference_benchmark._vectors") as vectors:
            result = self.cli(self.pro, "shared", "benchmark", "ui.verbosity", "compact",
                              "--cases", cases, "--save", "--json")
            self.assertTrue(result["eligible"])
            self.assertEqual("pending", result["proposal"]["status"])
            budget = self.cmd(self.pro, "benchmark", "begin.budget", "1300", "--cases", cases, "--save")
            self.assertIn("skipped", budget)
            group = '{"routing":["symbolic references","named locations"]}'
            alias = self.cmd(self.pro, "benchmark", "languageProfile.overrides.lexicalAliases", group,
                             "--cases", cases)
            self.assertFalse(alias["writesProjectConfiguration"])
            vectors.assert_not_called()
        self.assertFalse((self.pro / ".agent-work" / "last-context-projection.json").exists())
        self.assertEqual(1, self.cmd(self.id, "list", "--status", "all")["total"])

    def test_unsafe_values_and_denied_query(self):
        from agent_devtools.core import shared_settings as settings
        cases = self.configure_trials(self.pro)
        for key, value in (("inference.allowData", "knowledge"), ("check.commands", "test"),
                           (settings.ALIASES, {"nav": ["~/secret", "source"]}),
                           (settings.ALIASES, {"nav": ["local", "http://example.test"]}),
                           (settings.THRESHOLD, True), (settings.THRESHOLD, float("nan")),
                           (settings.BUDGET, 0), (settings.VERBOSITY, "http://example.test")):
            with self.assertRaises(ValueError):
                settings.benchmark(self.pro, key, value, cases, False)
        def allowed(root, name, operation, kind):
            if kind == "comparison-query":
                raise ValueError("denied")
            return {"models": {"embed": "local"}}
        with patch("agent_devtools.inference._authorized", side_effect=allowed), \
                patch("agent_devtools.core.inference_benchmark.cached_vectors") as vectors:
            with self.assertRaisesRegex(ValueError, "denied"):
                settings.benchmark(self.pro, settings.RANKING, "hybrid", cases, True)
            vectors.assert_not_called()
        self.assertFalse(shared._path(self.id).exists())
