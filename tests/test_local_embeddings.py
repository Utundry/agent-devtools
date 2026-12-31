import concurrent.futures
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from agent_devtools import inference
from agent_devtools.core import inference_client, local_embeddings as local


def provider():
    return dict(zone="local", url="http://localhost/v1", models={"embed":"tiny"},
                localRuntime=dict(build="llama-b123", modelFile="tiny.gguf", idleSeconds=5))


class LocalEmbeddingTests(unittest.TestCase):
    def test_strict_user_runtime(self):
        p = provider()
        inference._provider(p)
        for override in (dict(url="http://127.0.0.1:8080/v1"), dict(zone="lan"),
                         dict(models={"generate":"bad"}), dict(apiKeyEnv="TOKEN")):
            with self.assertRaises(ValueError):
                inference._provider(dict(p, **override))
        for override in (dict(build="../runtime"), dict(modelFile="../secret.gguf"),
                         dict(threads=True), dict(backend="shell"), dict(args=["--host"]),
                         dict(idleSeconds=0)):
            with self.assertRaises(ValueError):
                inference._provider(dict(p, localRuntime=dict(p["localRuntime"], **override)))

    @unittest.skipUnless(os.name == "posix", "private Unix sockets")
    def test_private_socket_lifecycle(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp, patch.dict(os.environ, AGENT_DEVTOOLS_HOME=tmp):
            p = provider()
            binary, weights, directory = local._paths(Path(tmp).resolve(), p)
            binary.parent.mkdir(parents=True, mode=0o700)
            binary.parent.parent.chmod(0o700)
            weights.parent.mkdir(mode=0o700)
            weights.write_bytes(b"fixture")
            weights.chmod(0o600)
            binary.write_text('''#!/usr/bin/env python3
from http.server import BaseHTTPRequestHandler
import sys, socketserver, json, os
from pathlib import Path
assert "PRIVATE_API_KEY" not in os.environ
assert "--offline" in sys.argv and "--embedding" in sys.argv
class Request(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
    def do_POST(self):
        data=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path=="/v1/embeddings" and data["model"]=="tiny"
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"model":"tiny","data":[{"embedding":[1,0]}]}')
    def log_message(self,*args): pass
with Path("launches").open("a") as fp: fp.write("start\\n")
with socketserver.UnixStreamServer(sys.argv[sys.argv.index("--host")+1],Request) as server:
    server.serve_forever()
''')
            binary.chmod(0o700)
            with patch.dict(os.environ, PRIVATE_API_KEY="test"), concurrent.futures.ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda _: inference_client.probe(p,"embed"), range(2)))
            self.assertEqual(results, [{"dimensions":2}]*2)
            self.assertEqual((directory/"launches").read_text().splitlines(), ["start"])
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            path = directory/"api.sock"
            self.assertTrue(path.is_socket())
            os.utime(directory/"activity", (1,1))
            end = time.monotonic()+4
            while path.exists() and time.monotonic()<end:
                time.sleep(.05)
            self.assertFalse(path.exists())
            binary.chmod(0o777)
            with self.assertRaisesRegex(ValueError,"unsafe owner"):
                inference_client.probe(p,"embed")
