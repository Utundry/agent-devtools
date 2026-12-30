"""Bounded OpenAI-compatible requests, without proxies, redirects or retries."""
from __future__ import annotations

import http.client
import ipaddress
import json
import math
import os
import re
from urllib.parse import urlsplit


LIMIT = 256 * 1024
LAN = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))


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


def http_pin(provider):
    url = urlsplit(provider["url"])
    pin = provider.get("httpSyntheticIP", url.hostname if provider.get("autoTrustLan") is True else None)
    if (provider["zone"] != "lan" or url.scheme != "http" or not url.port or not pin
            or pin != url.hostname or "apiKeyEnv" in provider or not _peer_ok("lan", pin)):
        raise ValueError("HTTP requires a matching private LAN IP, explicit port and no credential")
    return pin


def probe(provider, operation):
    model = provider["models"][operation]
    if operation == "generate":
        path = "/chat/completions"
        prompt = "Reply with OK."
        if provider.get("thinking") == "qwen-no-think":
            prompt += " /no_think"
        body = {"messages": [{"role": "user", "content": prompt}], "max_tokens": 64, "stream": False}
    elif operation == "embed":
        path = "/embeddings"
        body = {"input": "Synthetic connectivity test."}
    else:
        raise ValueError("unsupported probe operation")
    return _validate(_post(provider, model, path, body), model, operation)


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
    if zone not in ("local", "lan") or url.scheme not in ("http", "https"):
        raise ValueError("only local or LAN probes are supported")
    pin = http_pin(provider) if zone == "lan" and url.scheme == "http" else None
    headers = {"Content-Type": "application/json", "Connection": "close"}
    if "apiKeyEnv" in provider:
        token = os.environ.get(provider["apiKeyEnv"], "")
        if not re.fullmatch(r"[!-~]{1,4096}", token):
            raise ValueError("missing or invalid provider credential")
        headers["Authorization"] = "Bearer " + token
    transport = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = transport(url.hostname, port=url.port, timeout=timeout)
    try:
        conn.connect()
        conn.auto_open = False
        address = conn.sock.getpeername()[0]
        if not _peer_ok(zone, address) or (pin and ipaddress.ip_address(pin) != ipaddress.ip_address(address)):
            raise ValueError("server address outside provider zone")
        conn.request("POST", url.path.rstrip("/") + path, json.dumps({"model": model, **body}), headers)
        with conn.getresponse() as response:
            if response.status != 200:
                raise ValueError(f"probe returned HTTP {response.status}")
            raw = response.read(LIMIT + 1)
            if len(raw) > LIMIT:
                raise ValueError("probe response exceeds 256 KiB")
    except (OSError, http.client.HTTPException, UnicodeError):
        raise ValueError("probe connection, TLS or HTTP failure") from None
    finally:
        conn.close()
    return raw
