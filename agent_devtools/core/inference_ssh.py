"""One private OpenSSH stdio channel per request. No listener and no remote shell."""
import http.client
import os
import re
import socket
import subprocess
import sys
import threading
from urllib.parse import urlsplit

from .. import projects
from .inference_client import _peer_ok, Unavailable


def validate(provider):
    url = urlsplit(provider["url"])
    spec = provider.get("ssh")
    if (provider["zone"] != "lan" or url.scheme != "ssh" or not url.port
            or "%" in url.hostname or not _peer_ok("lan", url.hostname) or url.path != "/v1"
            or set(provider) - {"zone","url","ssh","models","embeddingSpace","thinking","reasoning_effort"}
            or not isinstance(spec, dict) or set(spec) != {"user","identity","knownHosts","apiPort"}
            or type(spec["apiPort"]) is not int or not 1 <= spec["apiPort"] <= 65535
            or any(not isinstance(spec[k],str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,95}",spec[k])
                   for k in ("user","identity","knownHosts"))
            or spec["identity"] == spec["knownHosts"]):
        raise ValueError("invalid SSH inference profile")


def _file(name):
    folder = projects.home() / "secrets"
    path = folder / name
    # OpenSSH expands configuration tokens. Only plain absolute paths are allowed.
    if (path.resolve() != path or not re.fullmatch(r"/[\w./-]+",str(path))
            or not folder.is_dir() or not path.is_file()):
        raise ValueError("invalid SSH credential path")
    for item in (folder, path):
        st = item.stat()
        if st.st_uid != os.geteuid() or st.st_mode & 0o077:
            raise ValueError("SSH files require private user permissions")
    return str(path)


def arguments(provider):
    validate(provider)
    if not sys.platform.startswith("linux"):
        raise ValueError("SSH inference requires Linux OpenSSH")
    spec = provider["ssh"]
    url = urlsplit(provider["url"])
    return ["/usr/bin/ssh", "-F", "/dev/null", "-T", "-a", "-x",
            "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oUpdateHostKeys=no",
            "-oGlobalKnownHostsFile=/dev/null", "-oUserKnownHostsFile="+_file(spec["knownHosts"]),
            "-oIdentitiesOnly=yes", "-oIdentityAgent=none", "-oPreferredAuthentications=publickey",
            "-i", _file(spec["identity"]), "-p", str(url.port), "-l", spec["user"],
            "-W", "127.0.0.1:"+str(spec["apiPort"]), url.hostname]


class Tunnel(http.client.HTTPConnection):
    def __init__(self, provider, timeout):
        super().__init__("127.0.0.1", provider["ssh"]["apiPort"], timeout=timeout)
        self.args = arguments(provider)
        self.process = self.timer = None
        self.expired = False
        self.diagnostic = bytearray()
        self.reader = None
        self.auto_open = False

    def connect(self):
        client, channel = socket.socketpair()
        self.sock = client
        client.settimeout(self.timeout)
        with channel:
            self.process = subprocess.Popen(
                self.args, stdin=channel, stdout=channel, stderr=subprocess.PIPE,
                env={"LC_ALL":"C","PATH":"/usr/bin:/bin"}, cwd="/", close_fds=True)
        self.reader = threading.Thread(target=self._drain, daemon=True)
        self.reader.start()
        self.timer = threading.Timer(self.timeout, self._expire)
        self.timer.daemon = True
        self.timer.start()

    def _drain(self):
        while True:
            chunk = self.process.stderr.read(1024)
            if not chunk:
                break
            self.diagnostic.extend(chunk[:max(0, 8192-len(self.diagnostic))])

    def failure(self):
        if self.reader:
            self.reader.join(timeout=.2)
        text = self.diagnostic.decode("ascii", errors="replace")
        # Only known OpenSSH transport failures may select another provider.
        network = re.search(
            r"(?m)^(?:ssh: connect to host [^\r\n]+ port [0-9]+: "
            r"(?:Connection refused|Connection timed out|No route to host|Network is unreachable)"
            r"|channel [0-9]+: open failed: connect failed: "
            r"(?:Connection refused|Connection timed out|No route to host|Network is unreachable))\r?$", text)
        if network or (self.expired and not text.strip()):
            return Unavailable("SSH transport unavailable")
        return ValueError("SSH channel failed")

    def _expire(self):
        self.expired = True
        self.process.kill()

    def finish(self):
        if self.timer:
            self.timer.cancel()
            self.timer.join()
        self.close()
        if self.process:
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait()
            if self.reader:
                self.reader.join()
            if self.process.stderr:
                self.process.stderr.close()
