import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from agent_devtools.core import embedding_cache as cache
from agent_devtools.work.context_projection import prepare_context
from agent_devtools.work.knowledge_inventory import project_records

SCRIPT = Path(__file__).resolve().parents[1] / "agent.py"


class EmbeddingCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.root = home / "repo"
        self.root.mkdir()
        env = patch.dict(os.environ, AGENT_DEVTOOLS_HOME=str(home))
        env.start()
        self.addCleanup(env.stop)
        self.file = home / "inference.json"
        self.provider = {"zone": "local", "url": "http://127.0.0.1:1234/v1", "models": {"embed": "small"}}
        self.config = {"version": 1, "knowledgeSources": {"markdown": {"include": ["rules.md"]}},
                       "runtimeUpdate": {"mode": "off"},
                       "inference": {"allowZones": ["local"], "allowData": ["knowledge", "task-query"],
                                     "retrieval": {"provider": "lm", "prefix": "qwen3", "minScore": 0.6}}}
        self.grants = [dict(provider="lm", operation="embed", root=str(self.root), data=kind, automatic=True)
                       for kind in ("knowledge", "task-query")]
        self.save()
        self.rules = self.root / "rules.md"
        self.rules.write_text(
            '# One\n<!-- knowledge: {"id":"D-ONE","kind":"decision","subject":"fixture/first","status":"active"} -->\n\nLamp.\n\n'
            '# Two\n<!-- knowledge: {"id":"D-TWO","kind":"decision","subject":"fixture/second","status":"active"} -->\n\nBook.\n')

    def save(self):
        self.file.write_text(json.dumps(dict(version=1, providers={"lm": self.provider}, grants=self.grants)))
        (self.root / "agent-tools.json").write_text(json.dumps(self.config))

    def test_two_large_vector_leads_fit_as_references(self):
        from agent_devtools.work.agent_context_view import render_brief, render_item
        self.rules.write_text(self.rules.read_text().replace("Lamp.", "Lamp."*50).replace("Book.", "Book."*50))
        result = self.entry(preview=True, preview_embeddings=({"D-ONE": .91, "D-TWO": .90}, "supplemental"))
        leads = result["possiblyRelated"]
        self.assertEqual([x["id"] for x in leads], ["D-ONE", "D-TWO"])
        self.assertLessEqual(result["relatedEstimatedTokens"], 240)
        self.assertIn("Expand before use", render_item(leads[0]))
        self.assertNotIn("Lamp.", render_brief(result))
        self.assertEqual(json.loads(render_brief(result, True))["possiblyRelated"][1]["ref"], "knowledge:D-TWO")

    def refresh(self):
        return cache.refresh(self.root, self.provider, "qwen3", name="lm")

    def entry(self, **kwargs):
        return prepare_context(self.root, task="mystery", stage="start", entry_catalogue=True, **kwargs)

    def trust_directory(self):
        self.provider.update(zone="lan", url="http://192.168.1.12:1234/v1", autoTrustLan=True)
        self.grants = []
        del self.config["inference"]
        self.save()
        self.trust = self.file.with_name("trusted-local.json")
        self.rule = dict(version=1, directories=[str(self.root.parent)], provider="lm",
                         zone="lan", url=self.provider["url"], automatic=True, prefix="qwen3", minScore=0.55)
        self.trust.write_text(json.dumps(self.rule))

    def provider_rule(self, **changes):
        return {**{k: v for k, v in self.rule.items() if k != "version"},
                "allowData": ["knowledge", "task-query", "comparison-query"], **changes}

    def policies(self, *rules):
        self.file.with_name("trusted-providers.json").write_text(json.dumps(dict(version=1, rules=rules)))

    def test_compare_requires_every_transmitted_class(self):
        from agent_devtools import inference
        from argparse import Namespace
        self.trust_directory()
        args = Namespace(inference_command="compare", provider="lm", query=["lamp"], prefix="none",
                         cached=True, preview=False, json_output=True)
        with patch("agent_devtools.core.inference_benchmark.compare_knowledge", return_value={}) as send, \
                patch("builtins.print"):
            self.assertEqual(2, inference.main(self.root, args))
            self.policies(self.provider_rule(automatic=False, allowData=["comparison-query"]))
            self.assertEqual(0, inference.main(self.root, args))
            args.cached = False
            self.assertEqual(2, inference.main(self.root, args))
            send.assert_called_once()
            self.policies(self.provider_rule())
            self.assertEqual(0, inference.main(self.root, args))
            self.config["inference"] = {"allowZones": ["lan"], "allowData": ["knowledge"],
                                        "allowHttpKnowledge": True}
            self.save()
            self.assertEqual(2, inference.main(self.root, args))
            self.assertEqual(2, send.call_count)

    def test_provider_rules_isolate_grants_and_disable_legacy_fallback(self):
        from agent_devtools.inference import _authorized, _retrieval_settings
        self.trust_directory()
        other = dict(self.provider, url="http://192.168.1.13:1234/v1")
        self.file.write_text(json.dumps(dict(version=1, providers={"lm": self.provider, "other": other}, grants=[])))
        self.policies(self.provider_rule(allowData=["knowledge", "task-query"]),
                      self.provider_rule(provider="other", url=other["url"], automatic=False,
                                         allowData=["comparison-query"]))
        self.assertEqual("lm", _retrieval_settings(self.root, {})["provider"])
        self.assertEqual(other, _authorized(self.root, "other", "embed", "comparison-query"))
        for name, kind in (("other", "knowledge"), ("lm", "comparison-query"), ("lm", "code"), ("lm", "logs")):
            with self.assertRaises(ValueError):
                _authorized(self.root, name, "embed", kind)
        with self.assertRaises(ValueError):
            _authorized(self.root, "other", "embed", "comparison-query", automatic=True)
        self.policies()
        self.assertIsNone(_retrieval_settings(self.root, {}))
        for rules in [[], [self.provider_rule(allowData=["logs"])], [self.provider_rule(url=other["url"])],
                      [self.provider_rule(), self.provider_rule()],
                      [self.provider_rule(), self.provider_rule(provider="other", url=other["url"])]]:
            self.policies(*rules)
            with self.assertRaises(ValueError):
                _authorized(self.root, "lm", "embed", "knowledge")

    def test_inherited_retrieval_and_revocation(self):
        self.trust_directory()
        with patch.object(cache, "launch", return_value={"status": "started"}) as launch:
            self.assertEqual("started", self.entry()["retrievalDiagnostics"]["embeddings"]["refresh"])
            launch.assert_called_once_with(self.root, "lm", "qwen3")
        with patch.object(cache, "_vectors", return_value=[[1., 0.], [0., 1.]]):
            self.refresh()
        with patch.object(cache, "_query", return_value=[1., 0.]) as query:
            self.assertEqual("ready", self.entry()["retrievalDiagnostics"]["embeddings"]["status"])
            self.trust.unlink()
            self.assertFalse(self.entry()["retrievalDiagnostics"].get("embeddings"))
            query.assert_called_once()

    def test_directory_scope_and_provider_pin(self):
        from agent_devtools.inference import _authorized
        self.trust_directory()
        nested = self.root / "future" / "repo"
        nested.mkdir(parents=True)
        self.rule["directories"] = [str(self.root)]
        self.trust.write_text(json.dumps(self.rule))
        sibling = self.root.with_name("repo-other")
        sibling.mkdir()
        link = self.root / "link"
        link.symlink_to(sibling, target_is_directory=True)
        for checkout in (self.root, sibling, link):
            with self.assertRaises(ValueError):
                _authorized(checkout, "lm", "embed", "knowledge", automatic=True)
        for kind in ("knowledge", "task-query"):
            self.assertEqual(self.provider, _authorized(nested, "lm", "embed", kind, automatic=True))
        for kind in ("logs", "code", "synthetic"):
            with self.assertRaises(ValueError):
                _authorized(nested, "lm", "embed", kind)
        self.provider["url"] = "http://192.168.1.13:1234/v1"
        self.save()
        with self.assertRaises(ValueError):
            _authorized(nested, "lm", "embed", "knowledge")

    def test_trust_respects_explicit_project_policy(self):
        from agent_devtools.inference import _authorized
        self.trust_directory()
        for policy in ({}, {"allowZones": ["lan"], "allowData": ["knowledge"]},
                       {"allowZones": [], "allowData": ["knowledge"], "allowHttpKnowledge": True}):
            self.config["inference"] = policy
            self.save()
            with self.assertRaises(ValueError):
                _authorized(self.root, "lm", "embed", "knowledge")
            with patch.object(cache, "launch") as launch:
                self.entry()
                launch.assert_not_called()

    def test_invalid_trust_fails_closed(self):
        from agent_devtools.inference import _authorized
        self.trust_directory()
        for override in ({"zone": "cloud"}, {"directories": ["/"]}, {"directories": ["relative"]},
                         {"automatic": 1}, {"allowData": ["code"]}):
            self.trust.write_text(json.dumps({**self.rule, **override}))
            with self.assertRaises(ValueError):
                _authorized(self.root, "lm", "embed", "knowledge")
        self.trust.unlink()
        self.trust.symlink_to(self.file)
        with self.assertRaises(ValueError):
            _authorized(self.root, "lm", "embed", "knowledge")

    def test_refresh_isolated_across_endpoints_and_prefixes(self):
        first = self.provider
        records = project_records(self.root)
        with patch.object(cache, "_vectors", return_value=[[1., 0.], [0., 1.]]) as embed:
            self.refresh()
            self.provider = dict(first, url="http://127.0.0.1:2345/v1")
            self.save()
            embed.return_value = [[0., 1.], [1., 0.]]
            self.assertEqual(0, self.refresh()["removed"])
            cache.refresh(self.root, self.provider, "none", name="lm")
            self.assertEqual(2, self.refresh()["reused"])
            self.rules.write_text(self.rules.read_text().split("# Two")[0])
            self.assertEqual(1, self.refresh()["removed"])
            self.assertEqual(2, len(cache.lookup(self.root, self.provider, "none", records)))
            self.assertEqual((1., 0.), cache.lookup(self.root, first, "qwen3", records)["D-ONE"])
            self.assertEqual(2, len(cache.lookup(self.root, first, "qwen3", records)))

    def test_legacy_cache_survives_other_provider_and_incomplete_batch(self):
        import struct
        from contextlib import closing
        first = self.provider
        records = project_records(self.root)
        inputs = cache._inputs(self.root, first, "qwen3", records)
        db = cache._db(self.root)
        db.parent.mkdir(exist_ok=True)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("CREATE TABLE embeddings(digest TEXT PRIMARY KEY, vector BLOB NOT NULL)")
            conn.executemany("INSERT INTO embeddings VALUES (?,?)",
                             [(key, struct.pack("<2f", 1., 0.)) for key, _ in inputs.values()])
        self.assertEqual(2, len(cache.lookup(self.root, first, "qwen3", records)))
        self.provider = dict(first, models={"embed":"other"})
        self.save()
        with patch.object(cache, "_vectors", return_value=[[1., 0.]]) as embed:
            with self.assertRaisesRegex(ValueError, "incomplete"):
                self.refresh()
            self.assertEqual(2, len(cache.lookup(self.root, first, "qwen3", records)))
            embed.return_value = [[1., 0.], [0., 1.]]
            self.refresh()
            self.provider = first
            self.save()
            self.assertEqual(2, self.refresh()["reused"])
            self.assertEqual(2, embed.call_count)

    def test_worker_outcome_even_without_model_request(self):
        from agent_devtools.core.inference_history import history
        cmd = [sys.executable, str(SCRIPT), "inference", "refresh", "--provider", "lm", "--worker"]
        self.rules.write_text("")
        subprocess.run(cmd, cwd=self.root, capture_output=True, check=True)
        self.assertEqual("ok", history(self.root, 1)[0]["status"])
        self.grants.clear()
        self.save()
        self.assertNotEqual(0, subprocess.run(cmd, cwd=self.root, capture_output=True).returncode)
        row = history(self.root, 1)[0]
        self.assertEqual(("refresh", "failed", "policy-denied"), (row["operation"], row["status"], row["reason"]))

    def test_hash_reuse_scope_pruning_and_atomicity(self):
        with patch.object(cache, "_vectors", return_value=[[1., 0.], [0., 1.]]) as embed:
            self.assertEqual(self.refresh()["embedded"], 2)
            self.assertEqual(self.refresh()["reused"], 2)
            self.assertEqual(embed.call_count, 1)
            rows = project_records(self.root)
            self.assertEqual({}, cache.lookup(self.root, self.provider, "none", rows))
            self.assertEqual({}, cache.lookup(self.root, dict(self.provider, models={"embed":"other"}), "qwen3", rows))
            self.rules.write_text(self.rules.read_text().replace("Lamp.", "Bulb."))
            embed.side_effect = ValueError("provider offline")
            with self.assertRaises(ValueError):
                self.refresh()
            self.assertEqual(2, len(cache.lookup(self.root, self.provider, "qwen3", rows)))
            self.assertEqual(["D-TWO"], list(cache.lookup(self.root, self.provider, "qwen3", project_records(self.root))))
            embed.side_effect = None
            embed.return_value = [[1., 0.]]
            changed = self.refresh()
            self.assertEqual((1, 1, 1), (changed["embedded"], changed["reused"], changed["removed"]))
            self.assertEqual(1, len(embed.call_args.args[1]))
            self.rules.write_text(self.rules.read_text().split("# Two")[0])
            self.assertEqual(1, self.refresh()["removed"])
            self.assertNotIn(b"Bulb.", cache._db(self.root).read_bytes())

    def test_hybrid_reading_order_preserves_protected_rows_and_budget(self):
        from agent_devtools.work.context_projection import _reading_order
        from agent_devtools.work.cli import _render_begin_knowledge
        import contextlib
        import io
        primary = [dict(id=k, mode="cue", reason=[]) for k in ("PIN", "EXACT", "A", "B")]
        related = [dict(id="WEAK", mode="cue", reason=["related:embedding:0.910"])]
        candidates = [dict(record=dict(id=r["id"], kind="decision"), reason=[]) for r in primary]
        candidates[0]["applicability"] = "direct"
        candidates[1]["exactIdentifiers"] = ["Foo"]
        order = _reading_order(primary, related, candidates, {"B": .99, "WEAK": .91})
        self.assertEqual(["PIN", "EXACT", "B", "A", "WEAK"], order)
        order = _reading_order(primary, related, candidates, {"WEAK": .91})
        self.assertEqual(["PIN", "EXACT", "A", "WEAK", "B"], order)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            _render_begin_knowledge(dict(knowledge=primary, possiblyRelated=related,
                retrievalDiagnostics=dict(embeddings=dict(status="ready", ranking="hybrid",
                                                           readingOrder=order, relatedDelivered=1))), brief=True)
        text = out.getvalue()
        self.assertLess(text.index("possibly related"), text.index("WEAK ·"))
        self.assertLess(text.index("WEAK ·"), text.index("B ·"))
        self.assertIn("durable context", text.split("WEAK ·")[1])
        self.assertEqual(1, text.count("WEAK ·"))
        self.assertEqual(["PIN", "EXACT", "A", "B"], [r["id"] for r in primary])

    def test_hybrid_opt_in_and_fallback(self):
        with patch.object(cache, "_vectors", return_value=[[1., 0.], [0., 1.]]):
            self.refresh()
        with patch.object(cache, "_query", return_value=[1., 0.]) as query:
            baseline = self.entry(scope=["D-TWO"])
            self.assertNotIn("readingOrder", baseline["retrievalDiagnostics"]["embeddings"])
            self.config["inference"]["retrieval"]["ranking"] = "hybrid"
            self.save()
            hybrid = self.entry(scope=["D-TWO"])
            self.assertEqual(["D-TWO", "D-ONE"], hybrid["retrievalDiagnostics"]["embeddings"]["readingOrder"])
            for field in ("knowledge", "possiblyRelated", "estimatedTokens", "relatedEstimatedTokens"):
                self.assertEqual(baseline[field], hybrid[field])
            self.assertEqual(2, query.call_count)
            self.config["inference"]["retrieval"]["ranking"] = "unknown"
            self.save()
            self.assertEqual("fallback", self.entry()["retrievalDiagnostics"]["embeddings"]["status"])
            self.assertEqual(2, query.call_count)
        self.trust_directory()
        self.policies(self.provider_rule(ranking="hybrid"))
        from agent_devtools.inference import _retrieval_settings
        self.assertEqual("hybrid", _retrieval_settings(self.root, {})["ranking"])

    def test_begin_enrichment_fallback_and_consent(self):
        with patch.object(cache, "_vectors", return_value=[[1., 0.], [0., 1.]]):
            self.refresh()
        with patch.object(cache, "_query", return_value=[1., 0.]) as query:
            self.entry(preview=True)
            query.assert_not_called()
            p = self.entry(scope=["D-TWO"])
            self.assertIn("D-TWO", [item["id"] for item in p["knowledge"]])
            self.assertEqual(["D-ONE"], [item["id"] for item in p["possiblyRelated"]])
            self.assertIn("related:embedding:1.000", p["possiblyRelated"][0]["reason"])
            self.assertEqual(1, p["retrievalDiagnostics"]["embeddings"]["relatedDelivered"])
            self.assertEqual(0, self.entry(scope=["D-ONE"])["retrievalDiagnostics"]["embeddings"]["relatedDelivered"])
            p = self.entry()
            self.assertNotIn("D-ONE", [item["id"] for item in p.get("entryCatalogue", [])])
            query.return_value = None
            fallback = self.entry()
            self.assertEqual("fallback", fallback["retrievalDiagnostics"]["embeddings"]["status"])
            query.reset_mock()
            self.grants[-1].pop("automatic")
            self.save()
            self.assertEqual(fallback["knowledge"], self.entry()["knowledge"])
            query.assert_not_called()
            self.file.write_text("{")
            self.assertEqual("fallback", self.entry()["retrievalDiagnostics"]["embeddings"]["status"])

    def test_worker_and_begin_with_loopback(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from threading import Thread
        rows = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                texts = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["input"]
                rows.extend(texts)
                vectors = [dict(index=i, embedding=[0, 1] if "Book." in t else [1, 0]) for i,t in enumerate(texts)]
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(dict(model="small", data=vectors)).encode())

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        self.provider["url"] = f"http://127.0.0.1:{server.server_port}/v1"
        self.config["inference"]["retrieval"]["background"] = True
        self.save()

        def begin(*args):
            data = subprocess.check_output([sys.executable, str(SCRIPT), "begin", *args, "--json"],
                                           cwd=self.root, timeout=15)
            return json.loads(data)["contextProjection"]

        first = begin("mystery")
        self.assertEqual("started", first["retrievalDiagnostics"]["embeddings"]["refresh"])
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            try:
                if len(cache.lookup(self.root, self.provider, "qwen3", project_records(self.root))) == 2:
                    break
            except sqlite3.OperationalError:
                pass
            time.sleep(0.05)
        else:
            self.fail("background refresh did not populate cache")
        resumed = begin()
        self.assertEqual(["D-ONE"], [item["id"] for item in resumed["possiblyRelated"]])
        self.assertEqual(3, len(rows))
        self.assertTrue(rows[-1].endswith("Query:mystery"))

    def test_manual_grants_do_not_start_worker_or_send_query(self):
        for grant in self.grants:
            grant.pop("automatic")
        self.config["inference"]["retrieval"]["background"] = True
        self.save()
        with patch.object(cache, "launch") as launch, patch.object(cache, "_query") as query:
            self.entry()
            launch.assert_not_called()
            query.assert_not_called()
            with patch.object(cache, "_vectors", return_value=[[1., 0.], [0., 1.]]):
                self.refresh()
            self.entry()
            launch.assert_not_called()
            query.assert_not_called()
            cache._db(self.root).write_bytes(b"invalid sqlite")
            self.assertEqual("fallback", self.entry()["retrievalDiagnostics"]["embeddings"]["status"])

    def test_cached_comparison_sends_only_queries(self):
        from agent_devtools.core.inference_benchmark import compare_knowledge
        with patch.object(cache, "_vectors", return_value=[[1., 0.], [0., 1.]]):
            self.refresh()
        with patch("agent_devtools.core.inference_benchmark._vectors", return_value=[[1., 0.]]) as embed:
            args = (self.root, self.provider, ["demo"], "qwen3")
            preview = compare_knowledge(*args, preview=True, cached=True)
            result = compare_knowledge(*args, cached=True)
            embed.assert_called_once_with(self.provider, preview["inputs"])
            self.assertEqual(1, len(preview["inputs"]))
            self.assertEqual("D-ONE", result["results"][0]["vector"][0])
            self.rules.write_text(self.rules.read_text().replace("Book.", "Novel."))
            with self.assertRaisesRegex(ValueError, "incomplete cache"):
                compare_knowledge(*args, cached=True)
            self.assertEqual(1, embed.call_count)

    def test_query_route_includes_actual_backend_without_url_or_text(self):
        import errno
        with patch.object(cache, "_vectors", return_value=[[1.,0.],[0.,1.]]):
            self.refresh()
        for result, status in [([[1.,0.]], "ok"), (OSError(errno.EROFS,"private"),"read-only"),
                               (PermissionError("private"),"permission-denied")]:
            with patch.object(cache, "_vectors", side_effect=[result]):
                facts = self.entry()["retrievalDiagnostics"]["embeddings"]
                self.assertEqual(facts["queryRoute"],[dict(provider="lm", backend="local", status=status)])

    def test_fallback_reason_without_sensitive_text(self):
        with patch.object(cache, "_vectors", return_value=[[1.,0.],[0.,1.]]):
            self.refresh()
        for error, reason in [(TimeoutError("secret"),"query-timeout"),
                              (ConnectionError("secret"),"connection-failed"),
                              (ValueError("probe returned HTTP 503"),"provider-http"),
                              (ValueError("secret"),"invalid-response")]:
            with patch.object(cache, "_vectors", side_effect=error):
                facts = self.entry()["retrievalDiagnostics"]["embeddings"]
                self.assertEqual(facts["reason"], reason)
                self.assertEqual(facts["status"], "fallback")
                self.assertNotIn("secret", str(facts))
        with patch.object(cache,"_query",return_value=[1.]):
            self.assertEqual(self.entry()["retrievalDiagnostics"]["embeddings"]["reason"],"dimension-mismatch")
        self.grants[-1].pop("automatic")
        self.save()
        self.assertEqual(self.entry()["retrievalDiagnostics"]["embeddings"]["reason"],"query-authorization")

    def test_first_refresh_failure_allows_background_recovery(self):
        self.config["inference"]["retrieval"]["background"] = True
        self.save()
        with patch.object(cache, "_vectors", side_effect=ValueError("provider offline")):
            with self.assertRaises(ValueError):
                self.refresh()
        self.assertTrue(cache._db(self.root).exists())
        with patch.object(cache, "launch",return_value={"status":"started"}) as launch:
            result = self.entry()["retrievalDiagnostics"]["embeddings"]
            self.assertEqual(result["reason"],"empty-cache")
            launch.assert_called_once()
        with patch.object(cache, "_vectors", return_value=[[1.,0.],[0.,1.]]):
            self.assertEqual(self.refresh()["embedded"],2)
