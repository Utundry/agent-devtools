"""Explicit, lossless delta between two saved context projections.

The caller owns the baseline. This module never assumes that a model remembers
an earlier projection. It neither mutates work state nor runs retrieval.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

FORMAT = "agent-devtools-context-delta"
SECTIONS = ("knowledge", "possiblyRelated")
MAPS = ("task", "operational")


def _bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def fingerprint(value: Any) -> str:
    return hashlib.sha256(_bytes(value)).hexdigest()


def _valid(value: Any) -> bool:
    return (isinstance(value, dict)
            and value.get("format") == "agent-devtools-context-projection"
            and type(value.get("formatVersion")) is int and value["formatVersion"] == 1
            and isinstance(value.get("task"), dict))


def _items(value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(value, list):
        raise ValueError("projection section must be a list")
    result = {}
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"] or item["id"] in result:
            raise ValueError("projection item IDs must be unique nonempty strings")
        result[item["id"]] = item
    return result


def build_delta(base: Any, target: dict[str, Any]) -> dict[str, Any]:
    if not _valid(target):
        raise ValueError("invalid target projection")
    common = {"format": FORMAT, "formatVersion": 1,
              "targetFingerprint": fingerprint(target)}

    def full(reason: str) -> dict[str, Any]:
        return {**common, "mode": "full", "reason": reason, "projection": target}

    if (not _valid(base) or not isinstance(base["task"].get("taskId"), str)
            or not base["task"]["taskId"] or base["task"]["taskId"] != target["task"].get("taskId")):

        return full("no-compatible-baseline")
    try:
        baseline_hash = fingerprint(base)
    except (ValueError, TypeError):
        return full("invalid-baseline")
    changes = {}
    maps = {}
    for key, value in target.items():
        if key in SECTIONS or (key in base and _bytes(base[key]) == _bytes(value)):
            continue
        if key in MAPS and isinstance(value, dict) and isinstance(base.get(key), dict):
            previous = base[key]
            maps[key] = {"set": {k: v for k, v in value.items()
                                  if k not in previous or _bytes(previous[k]) != _bytes(v)},
                         "remove": sorted(set(previous) - set(value))}
        else:
            changes[key] = value
    removed = sorted(set(base) - set(target))
    sections = {}
    try:
        for name in SECTIONS:
            if name not in target:
                continue
            old = _items(base.get(name, []))
            new = _items(target[name])
            upsert = [v for k, v in new.items() if k not in old or _bytes(old[k]) != _bytes(v)]
            order = list(new)
            if upsert or list(old) != order or name not in base:
                sections[name] = {"upsert": upsert, "order": order}
    except ValueError:
        return full("noncanonical-items")
    delta = {**common, "mode": "delta", "baseFingerprint": baseline_hash,
             "set": changes, "remove": removed, "maps": maps, "sections": sections}
    # Compare complete wire envelopes, not only body sizes.
    return delta if len(_bytes(delta)) < len(_bytes(target)) else full("delta-not-smaller")


def apply_delta(base: Any, envelope: dict[str, Any]) -> dict[str, Any]:
    if (envelope.get("format") != FORMAT or type(envelope.get("formatVersion")) is not int
            or envelope["formatVersion"] != 1):
        raise ValueError("invalid delta envelope")
    if envelope.get("mode") == "full":
        result = envelope["projection"]
    elif envelope.get("mode") == "delta":
        if not _valid(base) or fingerprint(base) != envelope.get("baseFingerprint"):
            raise ValueError("baseline fingerprint mismatch; request a full projection")
        result = dict(base)
        for key in envelope["remove"]:
            result.pop(key, None)
        result.update(envelope["set"])
        for name, change in envelope["maps"].items():
            if name not in MAPS or not isinstance(result.get(name), dict):
                raise ValueError("invalid map section")
            updated = dict(result[name])
            for key in change["remove"]:
                updated.pop(key, None)
            updated.update(change["set"])
            result[name] = updated
        for name, change in envelope["sections"].items():
            if name not in SECTIONS:
                raise ValueError("invalid section")
            items = _items(result.get(name, []))
            items.update(_items(change["upsert"]))
            result[name] = [items[k] for k in change["order"]]
    else:
        raise ValueError("unknown delta mode")
    if not _valid(result) or fingerprint(result) != envelope.get("targetFingerprint"):
        raise ValueError("target fingerprint mismatch; request a full projection")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path, help="explicit saved baseline projection")
    parser.add_argument("target", type=Path, help="new projection (or delta with --apply)")
    parser.add_argument("--apply", action="store_true", help="reconstruct and verify the target")
    args = parser.parse_args()
    try:
        try:
            base = json.loads(args.base.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            base = None
        target = json.loads(args.target.read_text(encoding="utf-8"))
        result = apply_delta(base, target) if args.apply else build_delta(base, target)
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f"context delta: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
