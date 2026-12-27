"""Rebuildable local shadow classification index and bounded observations.

No contents here are authoritative; legacy retrieval never reads this state.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from agent_devtools.core.config_view import config_text
from pathlib import Path
from typing import Any

from .relevance_shadow import Classification, ScopeMapping

INDEX_VERSION = 1
STATE_VERSION = 1
HISTORY_LIMIT = 64


class RelevanceIndex:
    """Intern by complete classification input, not by record ID.

    Repeated scopes share one classification. Only distinct changed inputs
    need recomputation; the optional disk snapshot is registry-bound.
    """

    def __init__(self, mapping: ScopeMapping, previous: Any = None):
        self.mapping = mapping
        self.previous: dict[tuple[str, ...], dict[str, Any]] = {}
        self.entries: dict[tuple[str, ...], Classification] = {}
        self.local_hits = self.persisted_hits = self.misses = self.invalid = 0
        self.reset = "cold"
        self.allowed_mask = mapping.policy.mask_for(mapping.policy.features)
        if isinstance(previous, dict):
            if type(previous.get("version")) is not int or previous["version"] != INDEX_VERSION:
                self.reset = "version"
            elif previous.get("registryFingerprint") != mapping.fingerprint:
                self.reset = "registry"
            elif not isinstance(previous.get("entries"), list):
                self.reset = "invalid"
            else:
                self.reset = None
                for entry in previous["entries"]:
                    scopes = entry.get("scopes") if isinstance(entry, dict) else None
                    if not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes):
                        self.invalid += 1
                        continue
                    key = tuple(scopes)
                    if key in self.previous:
                        # Duplicate input is malformed; rebuild the whole index.
                        self.previous.clear()
                        self.reset = "invalid"
                        self.invalid += 1
                        break
                    self.previous[key] = entry

    def _decode(self, entry: dict[str, Any]) -> Classification:
        state = entry["state"]
        mask_hex = entry["maskHex"]
        unmapped = entry["unmapped"]
        if (state not in {"SCOPED", "GLOBAL", "UNKNOWN"}
                or not isinstance(mask_hex, str) or not mask_hex.startswith("0x")
                or len(mask_hex) > max(3, len(hex(self.allowed_mask)))
                or not isinstance(unmapped, list) or not all(isinstance(s, str) for s in unmapped)):
            raise ValueError("invalid cached classification")
        mask = int(mask_hex, 16)
        if mask < 0 or mask & ~self.allowed_mask or (state == "SCOPED" and (not mask or unmapped)):
            raise ValueError("invalid cached mask")
        return Classification(mask, state, tuple(unmapped))

    def record(self, record: dict[str, Any]) -> Classification:
        raw = self.mapping.record_scopes(record)
        if not isinstance(raw, (list, tuple)) or not all(isinstance(s, str) for s in raw):
            self.misses += 1
            return self.mapping.record(record)
        key = tuple(raw)
        value = self.entries.get(key)
        if value is not None:
            self.local_hits += 1
            return value
        entry = self.previous.get(key)
        if entry is not None:
            try:
                value = self._decode(entry)
            except (KeyError, TypeError, ValueError):
                self.invalid += 1
            else:
                self.persisted_hits += 1
                self.entries[key] = value
                return value
        self.misses += 1
        value = self.mapping.classify(key)
        self.entries[key] = value
        return value

    def metrics(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "localHits": self.local_hits,
            "persistedHits": self.persisted_hits,
            "misses": self.misses,
            "invalidEntries": self.invalid,
            "prunedInputs": len(self.previous.keys() - self.entries.keys()),
            "uniqueInputs": len(self.entries),
            "resetReason": self.reset,
        }

    def snapshot(self) -> dict[str, Any]:
        return {"version": INDEX_VERSION, "registryFingerprint": self.mapping.fingerprint,
                "entries": [{"scopes": list(key), "state": value.state,
                             "maskHex": hex(value.mask), "unmapped": list(value.unmapped)}
                            for key, value in sorted(self.entries.items())]}


class ShadowState:
    """One replaceable file, bounded history, no new database or CLI command."""

    def __init__(self, path: Path, cache: Any, history: list[dict[str, Any]]):
        self.path = path
        self.cache = cache
        self.history = history

    @classmethod
    def load(cls, path: Path) -> ShadowState:
        try:
            raw = json.loads(config_text(path, encoding="utf-8"))
            if not isinstance(raw, dict) or type(raw.get("version")) is not int or raw["version"] != STATE_VERSION:
                raise ValueError("unknown shadow state version")
            history = raw.get("history")
            if not isinstance(history, list):
                history = []
            return cls(path, raw.get("index"), [x for x in history[-HISTORY_LIMIT:] if isinstance(x, dict)])
        except (OSError, ValueError, UnicodeError):
            return cls(path, None, [])

    def save(self, cache: Any, report: dict[str, Any]) -> None:
        observation = {
            "observedAtUtc": datetime.now(timezone.utc).isoformat(),
            "taskId": report.get("taskId"),
            "projectionId": report.get("projectionId"),
            "stage": report.get("stage"),
            "registryFingerprint": report["registryFingerprint"],
            "dependencyDepth": report["dependencyDepth"],
            "eligibleRecords": report["eligibleRecords"],
            "recordStates": report["recordStates"],
            "scopeOrigins": report.get("scopeOrigins", {}),
            "selectionMode": report.get("selectionMode", "shadow"),
            "changesRetrieval": report.get("changesRetrieval", False),
            "displacedLegacySelectedCount": len(report.get("displacedLegacySelectedIds", [])),
            "relations": report["relations"],
            "expandedRelations": report["expandedRelations"],
            "legacySelectedCount": report["legacySelectedCount"],
            "disjointLegacySelectedCount": len(report["disjointLegacySelectedIds"]),
            "expandedDisjointLegacySelectedCount": len(report["expandedDisjointLegacySelectedIds"]),
            "unknownLegacySelectedCount": len(report["unknownLegacySelectedIds"]),
            "additionalComponentMatchCount": len(report["expandedAdditionalComponentMatchIds"]),
            "index": report["index"],
            "elapsedMs": report["elapsedMs"],
            "prepareMs": report.get("prepareMs"),
            "preferenceMs": report.get("preferenceMs"),
        }
        history = (self.history + [observation])[-HISTORY_LIMIT:]
        payload = {"version": STATE_VERSION, "index": cache, "history": history}
        # Use a unique temporary file so concurrent diagnostic writers cannot
        # replace each other's temporary file. History is still last-writer-wins.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             prefix=".relevance-", delete=False) as handle:
                temp = Path(handle.name)
                json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
                handle.write("\n")
            os.replace(temp, self.path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        self.cache = cache
        self.history = history
