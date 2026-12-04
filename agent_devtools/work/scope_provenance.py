"""Scope provenance is a hint, never a proof of exhaustive applicability."""
from __future__ import annotations

from typing import Any, Iterable

ORIGINS = ("explicit", "event-task", "promotion-task", "subject-fallback")


def _scopes(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(str(v).strip() for v in values if str(v).strip()))


def resolve_scope(explicit: Iterable[str], task: dict[str, Any],
                  event: dict[str, Any] | None) -> tuple[list[str], dict[str, str]]:
    scope = _scopes(explicit)
    if scope:
        origin = "explicit"
    else:
        metadata = (event or {}).get("metadata")
        captured = metadata.get("taskScope") if isinstance(metadata, dict) else None
        if isinstance(captured, list) and all(isinstance(v, str) for v in captured):
            scope = _scopes(captured)
            origin = "event-task"
        else:
            scope = _scopes(task.get("scope", []))
            origin = "promotion-task"
        if not scope:
            # Keep the canonical scope empty; retrieval already falls back to subject.
            origin = "subject-fallback"
    return scope, {"origin": origin, "coverage": "unconfirmed"}


def scope_origin(record: dict[str, Any]) -> str:
    value = record.get("scopeProvenance")
    if isinstance(value, dict) and value.get("origin") in ORIGINS:
        return value["origin"]
    return "legacy"
