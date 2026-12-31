"""Opt-in llama.cpp over a private Unix socket, with one idle supervisor per runtime."""
from __future__ import annotations

import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import time


def validate(provider):
    options = provider["localRuntime"]
    if (provider["zone"] != "local" or provider["url"] != "http://localhost/v1"
            or set(provider["models"]) != {"embed"}
            or set(provider) - {"zone", "url", "models", "embeddingSpace", "localRuntime"}
            or not isinstance(options, dict) or set(options) - {"build", "modelFile", "backend", "idleSeconds", "threads"}):
        raise ValueError("expected local embedding-only runtime on http://localhost/v1")
    for field, pattern in (("build", r"llama-b[0-9]{1,9}(-vulkan)?"),
                           ("modelFile", r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,156}\.gguf")):
        if not isinstance(options.get(field), str) or not re.fullmatch(pattern, options[field]):
            raise ValueError("invalid local runtime build or model file")
    idle, threads = options.get("idleSeconds", 300), options.get("threads", 4)
    if (type(idle) is not int or not 5 <= idle <= 3600 or type(threads) is not int or not 1 <= threads <= 64
            or options.get("backend", "cpu") not in ("cpu", "vulkan")):
        raise ValueError("invalid local runtime limits or backend")


def _paths(home, provider):
    validate(provider)
    opts = provider["localRuntime"]
    binary = home / "runtime" / opts["build"] / "llama-server"
    weights = home / "models" / opts["modelFile"]
    identity = json.dumps([opts, provider["models"]["embed"]], sort_keys=True).encode()
    directory = home / ("embed-" + hashlib.sha256(identity).hexdigest()[:16])
    return binary, weights, directory


def _check_path(path):
    if path.resolve() != path or not path.is_file():
        raise ValueError("missing or linked local embedding file")
    for item in (path, path.parent, path.parent.parent):
        info = item.stat()
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ValueError("unsafe owner or permissions for local embedding file")


def _launch(home, provider, directory):
    import fcntl
    lock = directory / "lease"
    with os.fdopen(os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+b") as lease:
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        path = directory / "api.sock"
        if path.exists():
            if not stat.S_ISSOCK(path.lstat().st_mode):
                raise ValueError("unexpected file in local runtime directory")
            path.unlink()
        env = {k: os.environ[k] for k in ("HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR") if k in os.environ}
        process = subprocess.Popen(
            [sys.executable, "-I", str(Path(__file__).resolve()), str(home), json.dumps(provider), str(lease.fileno())],
            cwd=directory, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            pass_fds=(lease.fileno(),), start_new_session=True)
        # Reap the supervisor in long-lived callers. Short CLI processes may exit before it.
        import threading
        threading.Thread(target=process.wait, daemon=True).start()
        return process


def _supervise(home, provider, lease):
    binary, weights, directory = _paths(home, provider)
    _check_path(binary)
    _check_path(weights)
    opts = provider["localRuntime"]
    path = directory / "api.sock"
    os.umask(0o077)
    args = [str(binary), "-m", str(weights), "--alias", provider["models"]["embed"],
            "--host", str(path), "--offline", "--no-webui", "--embedding", "--pooling", "last",
            "-t", str(opts.get("threads", 4)), "-np", "1", "-c", "2048", "-b", "2048", "-ub", "2048"]
    args += ["-ngl", "99", "--device", "Vulkan0"] if opts.get("backend") == "vulkan" else ["-ngl", "0"]
    child = subprocess.Popen(args, pass_fds=(lease,))
    try:
        while child.poll() is None:
            if time.time() - (directory / "activity").stat().st_mtime >= opts.get("idleSeconds", 300):
                break
            time.sleep(1)
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        path.unlink(missing_ok=True)


class Starting(ValueError):
    """Cold start in progress. Try another permitted provider without a cooldown."""


class LocalConnection(http.client.HTTPConnection):
    def __init__(self, provider, timeout):
        super().__init__("localhost", timeout=timeout)
        self.provider = provider
        self.activity = None

    def connect(self):
        from .. import projects
        if os.name != "posix":
            raise ValueError("localRuntime requires POSIX")
        home = projects.home()
        binary, weights, directory = _paths(home, self.provider)
        _check_path(binary)
        _check_path(weights)
        directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("expected private embedding runtime directory")
        path = directory / "api.sock"
        if len(os.fsencode(path)) > 103:
            raise ValueError("local runtime socket path too long")
        self.activity = directory / "activity"
        self.activity.touch(mode=0o600)
        deadline = time.monotonic() + (min(0.1, self.timeout) if self.timeout < 1 else self.timeout)
        process = _launch(home, self.provider, directory)
        while True:
            if process and process.poll() is not None:
                raise ConnectionRefusedError("local embedding runtime exited")
            if time.monotonic() >= deadline:
                raise Starting("local embedding runtime starting")
            try:
                with socket.socket(socket.AF_UNIX) as probe:
                    probe.settimeout(max(.01, deadline - time.monotonic()))
                    probe.connect(str(path))
                    health = http.client.HTTPConnection("localhost")
                    health.sock = probe
                    health.auto_open = False
                    health.request("GET", "/health")
                    with health.getresponse() as response:
                        if response.status == 200:
                            break
            except (FileNotFoundError, ConnectionRefusedError, http.client.RemoteDisconnected):
                pass
            time.sleep(.02)
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(path))

    def close(self):
        super().close()
        if self.activity is not None:
            try:
                os.utime(self.activity, None)
            except OSError:
                pass


if __name__ == "__main__":
    _supervise(Path(sys.argv[1]), json.loads(sys.argv[2]), int(sys.argv[3]))
