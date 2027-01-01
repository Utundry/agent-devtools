"""Bounded OpenAI-compatible requests, without proxies, redirects or retries."""
from __future__ import annotations

import http.client
import ipaddress
import json
import math
import os
import re
import ssl
import stat
from urllib.parse import urlsplit


LIMIT = 256 * 1024
LAN = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))


class Unavailable(ValueError):
    """Retryable transport or availability failure, never an authorization error."""


def generation_options(provider, body):
    if "reasoning_effort" in provider:
        body["reasoning_effort"] = provider["reasoning_effort"]


def _peer_ok(zone, address):
    peer = ipaddress.ip_address(address)
    if isinstance(peer, ipaddress.IPv6Address) and peer.ipv4_mapped:
        peer = peer.ipv4_mapped
    if zone == "local":
        return peer.is_loopback
    return zone == "lan" and any(peer in network for network in LAN)


def _validate(raw, model, operation):
    try:
        result = json.loads(raw.decode("utf-8"))
        if result.get("model") != model or "error" in result:
            raise ValueError
        if operation == "embed":
            vector = result["data"][0]["embedding"]
            if not isinstance(vector, list) or not vector or not all(
                    type(v) in (int, float) and math.isfinite(v) for v in vector):
                raise ValueError
            return {"dimensions": len(vector)}
        text = result["choices"][0]["message"]["content"]
        if not isinstance(text, str) or not text.strip():
            raise ValueError
        return {"responseCharacters": len(text)}
    except (ValueError, KeyError, IndexError, AttributeError, TypeError, RecursionError, OverflowError):
        raise ValueError("invalid probe response or unexpected model") from None


def key_filename(provider):
    path = provider.get("apiKeyFile")
    if ("apiKeyEnv" in provider or urlsplit(provider["url"]).scheme != "https"
            or not isinstance(path, str) or not re.fullmatch(r"secrets/[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,126}\.key", path)):
        raise ValueError("expected apiKeyFile secrets/NAME.key for HTTPS without apiKeyEnv")
    return path.split("/")[1]


def _file_token(provider):
    from .. import projects

    name = key_filename(provider)
    if os.name != "posix":
        raise ValueError("apiKeyFile requires POSIX permissions; use apiKeyEnv")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    directory = os.open(projects.home() / "secrets", flags | os.O_DIRECTORY)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("expected private secrets directory (0700)")
        fd = os.open(name, flags, dir_fd=directory)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.geteuid() or info.st_mode & 0o177 or info.st_size > 4098):
                raise ValueError("expected private credential file (0600)")
            return os.read(fd, 4099).decode("ascii").removesuffix("\n").removesuffix("\r")
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def _credential(provider):
    if "apiKeyFile" in provider:
        try:
            token = _file_token(provider)
        except (OSError, UnicodeError):
            raise ValueError("provider credential file unavailable or invalid") from None
    elif "apiKeyEnv" in provider:
        token = os.environ.get(provider["apiKeyEnv"], "")
    else:
        return None
    if not re.fullmatch(r"[!-~]{1,4096}", token):
        raise ValueError("missing or invalid provider credential")
    return token


def http_pin(provider):
    url = urlsplit(provider["url"])
    pin = provider.get("httpSyntheticIP", url.hostname if provider.get("autoTrustLan") is True else None)
    if (provider["zone"] != "lan" or url.scheme != "http" or not url.port or not pin
            or pin != url.hostname or "apiKeyEnv" in provider or "apiKeyFile" in provider or not _peer_ok("lan", pin)):
        raise ValueError("HTTP requires a matching private LAN IP, explicit port and no credential")
    return pin


def probe(provider, operation, *, background=False):
    model = provider["models"][operation]
    if operation == "generate":
        path = "/chat/completions"
        prompt = "Reply with OK."
        if provider.get("thinking") == "qwen-no-think":
            prompt += " /no_think"
        body = {"messages": [{"role": "user", "content": prompt}], "max_tokens": 64, "stream": False}
        generation_options(provider, body)
    elif operation == "embed":
        path = "/embeddings"
        body = {"input": "Synthetic connectivity test."}
    else:
        raise ValueError("unsupported probe operation")
    from .inference_history import manual_attempt
    with manual_attempt(provider, operation):
        return _validate(_post(provider, model, path, body, background=background), model, operation)


def _post(provider, model, path, body, *, timeout=15, background=False):
    if background:
        return _request(provider, model, path, body, timeout=timeout)
    from ..maiden import foreground, COOLDOWN
    foreground(timeout + COOLDOWN)
    try:
        return _request(provider, model, path, body, timeout=timeout)
    finally:
        foreground(COOLDOWN)


def _request(provider, model, path, body, *, timeout):
    zone = provider["zone"]
    url = urlsplit(provider["url"])
    ssh = url.scheme == "ssh" and "ssh" in provider
    if zone not in ("local", "lan") or (not ssh and url.scheme not in ("http", "https")):
        raise ValueError("only local or LAN probes are supported")
    pin = http_pin(provider) if zone == "lan" and url.scheme == "http" else None
    headers = {"Content-Type": "application/json", "Connection": "close"}
    token = _credential(provider)
    if token:
        headers["Authorization"] = "Bearer " + token
    transport = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    if ssh:
        from .inference_ssh import Tunnel
        conn = Tunnel(provider, timeout)
    elif "localRuntime" in provider:
        from .local_embeddings import LocalConnection
        conn = LocalConnection(provider, timeout)
    else:
        conn = transport(url.hostname, port=url.port, timeout=timeout)
    try:
        conn.connect()
        conn.auto_open = False
        if not ssh and "localRuntime" not in provider:
            address = conn.sock.getpeername()[0]
            if not _peer_ok(zone, address) or (pin and ipaddress.ip_address(pin) != ipaddress.ip_address(address)):
                raise ValueError("server address outside provider zone")
        conn.request("POST", url.path.rstrip("/") + path, json.dumps({"model": model, **body}), headers)
        with conn.getresponse() as response:
            if response.status != 200:
                error = Unavailable if response.status in (408, 429, 500, 502, 503, 504) else ValueError
                raise error(f"probe returned HTTP {response.status}")
            raw = response.read(LIMIT + 1)
            if len(raw) > LIMIT:
                raise ValueError("probe response exceeds 256 KiB")
    except ssl.SSLCertVerificationError as exc:
        raise ValueError(f"TLS certificate verification failed ({exc.verify_code}); run inference doctor") from None
    except ssl.SSLError:
        raise ValueError("probe TLS failure") from None
    except PermissionError:
        raise ValueError("probe connection denied") from None
    except OSError:
        if ssh:
            raise conn.failure() from None
        raise Unavailable("probe connection, TLS or HTTP failure") from None
    except (http.client.HTTPException, UnicodeError):
        if ssh:
            raise conn.failure() from None
        raise ValueError("probe connection, TLS or HTTP failure") from None
    finally:
        if ssh:
            conn.finish()
        else:
            conn.close()
    return raw


def tls_report(provider):
    """Check transport only. Never send HTTP headers, project data or credentials."""
    url = urlsplit(provider["url"])
    zone = provider["zone"]
    if url.scheme != "https" or zone not in ("lan", "local"):
        raise ValueError("doctor requires a local or LAN HTTPS provider")
    try:
        report = {"credential": "present" if _credential(provider) else "not-required"}
    except ValueError:
        report = {"credential": "missing-or-invalid"}

    def handshake(context):
        conn = http.client.HTTPSConnection(url.hostname, port=url.port, timeout=5, context=context)
        try:
            conn.connect()
            if not _peer_ok(zone, conn.sock.getpeername()[0]):
                raise ValueError("server address outside provider zone")
            return conn.sock.version()
        finally:
            conn.close()

    context = ssl.create_default_context()
    stage = "tls"
    try:
        report[stage] = handshake(context)
        stage = "fullChain"
        partial = getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
        if context.verify_flags & partial:
            context.verify_flags &= ~partial
            handshake(context)
        report[stage] = "pass"
    except ssl.SSLCertVerificationError as exc:
        report[stage] = f"certificate-error-{exc.verify_code}"
        report["reason"] = exc.verify_message
        warning = stage == "fullChain" and report["credential"] != "missing-or-invalid"
        return dict(report, status="warning" if warning else "failed")
    except (OSError, http.client.HTTPException) as exc:
        report[stage] = type(exc).__name__
        return dict(report, status="failed")
    return dict(report, status="failed" if report["credential"] == "missing-or-invalid" else "pass")
