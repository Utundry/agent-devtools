"""One physical parent invocation, one private channel, no persistent receipt cache."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agent_devtools.core.files import FileInventory
from agent_devtools.core.hashing import stable_fingerprint
from agent_devtools.core.io import atomic_json_write

RUNNER = "ADT_NESTED_RUNNER"
REQUEST = "ADT_NESTED_REQUEST"


def _identity(argv, cwd, env):
    return stable_fingerprint([list(argv), str(cwd), env])


def _execute(name, argv):
    """Run the project's original argv even when the suite is not selected."""
    env = dict(os.environ)
    env.pop(RUNNER, None)
    request = Path(env.pop(REQUEST))
    manifest = json.loads(request.read_text(encoding="utf-8"))
    item = manifest["children"].get(name)
    if not item:
        return subprocess.call(argv, env=env)

    root = Path(manifest["root"])

    def snapshot():
        return FileInventory(root, tuple(manifest["ignore"])).hashes(item["inputs"])

    before = snapshot()
    started = time.monotonic()
    code = subprocess.call(argv, env=env)
    elapsed = time.monotonic() - started
    after = snapshot()
    receipt = {"invocation": item["invocation"], "exitCode": code, "durationSeconds": elapsed,
               "identity": _identity(argv, Path.cwd().resolve(), env),
               "inputs": stable_fingerprint(before) if before and before == after else None}
    # Multiple executions (including failures) cannot certify a unique result.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=request.parent,
                                     prefix=item["prefix"], delete=False) as handle:
        json.dump(receipt, handle)
    return code


@contextmanager
def observe(root, config, plan, children, env, evidence):
    """Bind the physical subcommand to the same suite key used by the normal runner."""
    from .freshness import suite_key, config_identity
    from .runner import _resolved_execution

    if not children or REQUEST in env or RUNNER in env:
        yield env
        return
    with tempfile.TemporaryDirectory(prefix="adt-nested-") as tmp:
        request = Path(tmp) / "request.json"
        specs = {name: {"prefix": f"child-{i}-", "invocation": uuid.uuid4().hex,
                        "inputs": config.commands[name].inputs}
                 for i, name in enumerate(children)}
        initial = FileInventory(root, config.ignore)
        binding = config_identity(root, config)
        keys = {name: suite_key(root, config, plan, name, initial.hashes(item["inputs"]))
                for name, item in specs.items()}
        atomic_json_write(request, {"root": str(root), "ignore": config.ignore, "children": specs})
        yield {**env, REQUEST: str(request), RUNNER: str(Path(__file__).resolve())}
        inventory = FileInventory(root, config.ignore)
        for name, item in specs.items():
            files = list(request.parent.glob(item["prefix"] + "*"))
            if len(files) != 1:
                evidence[name] = {"reason": "ambiguous" if files else "missing"}
                continue
            spec = config.commands[name]
            argv, cwd, expected, _ = _resolved_execution(root, spec, plan)
            hashes = inventory.hashes(spec.inputs)
            reason = "invalid"
            try:
                if files[0].is_symlink() or files[0].stat().st_size > 2048:
                    raise ValueError("invalid receipt")
                data = json.loads(files[0].read_text(encoding="utf-8"))
                if data["invocation"] != item["invocation"]:
                    raise ValueError("foreign receipt")
                elapsed = data["durationSeconds"]
                if type(data["exitCode"]) is not int or data["exitCode"] != 0:
                    reason = "child-failed"
                elif type(elapsed) not in (int, float) or not 0 <= elapsed <= (spec.timeout_seconds or 600):
                    reason = "duration"
                elif data["identity"] != _identity(argv, cwd, expected):
                    reason = "execution-mismatch"
                elif not hashes or data["inputs"] != stable_fingerprint(hashes):
                    reason = "inputs-mismatch"
                elif binding != config_identity(root, config) or keys[name] != suite_key(root, config, plan, name, hashes):
                    reason = "key-changed"
                else:
                    evidence[name] = {"key": keys[name],
                                      "durationSeconds": round(elapsed, 3)}
                    continue
            except (OSError, ValueError, TypeError, KeyError):
                pass
            evidence[name] = {"reason": reason}


if __name__ == "__main__":
    raise SystemExit(_execute(sys.argv[1], sys.argv[2:]))
