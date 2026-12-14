"""Local, versioned recommendation catalogue. Not a source of effective settings.

Only observed configuration and existing diagnostic facts are evaluated. A
reviewed exception is an attestation, not a proof of optimality or a gate waiver.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
import json

from .configuration import CONFIG, ConfigurationError, lock_status, lock_scope, read_config
from .hashing import stable_fingerprint
from .lexical import parse_profile, LexicalProfileError
from .workspace import default_work_root

CATALOG_REVISION = 1
# Stable practice IDs and independent revisions. Bump a revision when its
# applicability, recommendation, verification or interpretation changes.
PRACTICES = {
    "BP-LANGUAGE-001": {
        "revision": 1, "introducedIn": "0.17.9", "title": "Project language profile",
        "file": CONFIG, "pointer": "/languageProfile", "guidanceId": "language.profile-opportunity",
        "applicability": "Known project languages; mixed scripts alone do not establish developer preferences.",
        "action": "If languages are known, set languageProfile once, e.g. {\"primary\":\"ru\",\"languages\":[\"ru\",\"en\"]}; preserve project overrides.",
        "verify": "agent config compare --language-profile PROFILE.json --query GOAL; inspect required content and noise before retaining the setting.",
    },
    "BP-LANGUAGE-002": {
        "revision": 1, "introducedIn": "0.17.9", "title": "Local terminology adaptation",
        "file": CONFIG, "pointer": "/languageProfile/overrides", "guidanceId": "language.common-terms",
        "applicability": "Observed common terms and actual retrieval noise or missing domain terminology.",
        "action": "Use bounded overrides.stopWords.add/remove, protectedTerms, termWeights or lexicalAliases; never remove a domain term solely because it is frequent.",
        "verify": "Compare the same query/corpus and a different holdout query; retain only a useful local delta.",
    },
    "BP-RETRIEVAL-001": {
        "revision": 1, "introducedIn": "0.17.9", "title": "Constraint-aware disclosure",
        "applicability": "A delivered decision/requirement cue is not a complete statement.",
        "action": "Read exact knowledge before relying on it; author compactKnowledge.summary, constraints, exceptions and statementSha256 for reusable important conditions.",
        "verify": "Check actual delivered constraints, not only selected IDs; inspect undelivered/stale diagnostics.",
    },
    "BP-KNOWLEDGE-001": {
        "revision": 1, "introducedIn": "0.17.9", "title": "Canonical knowledge sources",
        "file": CONFIG, "pointer": "/knowledgeSources/markdown",
        "applicability": "Project maintains reusable Markdown documentation.",
        "action": "Use configured knowledgeSources.markdown.include and explicit knowledge markers for canonical sections; do not mirror the same fact into JSON.",
        "verify": "Use normal knowledge validation/closeout; configured files alone do not establish semantic coverage.",
    },
    "BP-KNOWLEDGE-002": {
        "revision": 1, "introducedIn": "0.17.9", "title": "Link used knowledge to implementation",
        "applicability": "An actually used record lacks known implementation linkage.",
        "action": "Add a supported source anchor or existing mapped scope to the canonical record only after identifying the implementation; no mass classification.",
        "verify": "Inspect knowledgeLinkage and Affected Knowledge; linkage does not prove semantic freshness.",
    },
    "BP-IMPACT-001": {
        "revision": 1, "introducedIn": "0.17.9", "title": "Classify unknown paths conservatively",
        "policy": True, "pointer": "/sources", "guidanceId": "configuration.unknown-paths",
        "applicability": "A native plan observed unknown source classification.",
        "action": "Review the actual path and existing impact policy; classify only when real suite coverage is established; never classify source as docs merely to narrow checks.",
        "verify": "Compare check plans for the same changed paths, verify actual coverage, retain full fallback when uncertain.",
    },
    "BP-VERIFY-001": {
        "revision": 1, "introducedIn": "0.17.9", "title": "Safe task-local verification reuse",
        "file": CONFIG, "pointer": "/check/commands", "guidanceId": "verification.reuse-opportunity",
        "applicability": "An observed prior PASS has the same key but task reuse is not allowed.",
        "action": "Inspect declared inputs, environment, tool, evidence and suite contract before opting in to reuseWithinTask; matching keys alone do not establish sufficient binding.",
        "verify": "Compare a physical rerun and task reuse with identical inputs; retain no-cache/release behavior and do not weaken gates.",
    },
    "BP-VERIFY-002": {
        "revision": 1, "introducedIn": "0.17.9", "title": "Qualify the actual production artifact",
        "applicability": "A production release is part of the task.",
        "action": "Use native release qualification and bind evidence to the artifact; creating ZIP never grants deployment authorization.",
        "verify": "Check exact release provenance and required acceptance; do not substitute a task-only diff for release certification.",
    },
    "BP-WORKFLOW-001": {
        "revision": 1, "introducedIn": "0.17.9", "title": "Minimal routine workflow",
        "applicability": "Ordinary active work.",
        "action": "begin -> native work -> work complete; separate validate/checkpoint/check only for a concrete need.",
        "verify": "Review actual evidence and closeout; no additional mandatory administrative command.",
    },
    "BP-AUTONOMY-001": {
        "revision": 1, "introducedIn": "0.17.9", "title": "Offline local work",
        "applicability": "Network freshness cannot be established.",
        "action": "Use the local runtime and catalogue; preserve the freshness warning, do not claim remote version is current.",
        "verify": "Local begin and native work remain available; actual release/deployment requirements are unchanged.",
    },
}


def last_projection(root: Path) -> dict:
    # Diagnostic snapshot only, never current project authority.
    try:
        raw = json.loads((default_work_root(root) / "last-context-projection.json").read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError, UnicodeError):
        return {}


def _decision(config: dict, ident: str, revision: int, fingerprint: str) -> dict | None:
    decisions = config.get("practiceDecisions", {})
    if not isinstance(decisions, dict) or len(decisions) > 128:
        return None
    row = decisions.get(ident)
    if (isinstance(row, dict) and type(row.get("revision")) is int and row.get("revision") == revision and
            row.get("observationFingerprint") == fingerprint and
            row.get("disposition") in ("adopted", "exception", "deferred") and
            isinstance(row.get("reason"), str) and row["reason"].strip() and len(row["reason"]) <= 500):
        return {"disposition": row["disposition"], "reason": row["reason"], "provenance": "project-attestation"}
    return None


def _snapshot(config: dict, ident: str, observation: Any, file: str | None) -> str:
    # Only relevant configuration and observed evidence affect reconsideration.
    # Do not expose configuration contents (which may contain secrets).
    relevant = {"BP-LANGUAGE-001": config.get("languageProfile"),
                "BP-LANGUAGE-002": config.get("languageProfile"),
                "BP-KNOWLEDGE-001": config.get("knowledgeSources"),
                "BP-VERIFY-001": config.get("check")}.get(ident)
    return stable_fingerprint([ident, PRACTICES[ident]["revision"], file, relevant, observation])


def review(root: Path, *, projection: dict | None = None, facts: dict | None = None,
           verification_report: dict | None = None) -> dict:
    """Read-only catalogue evaluation. `unknown` is not a negative judgement."""
    config = read_config(root)
    locks = lock_status(root, config)
    snapshot = last_projection(root) if projection is None else projection
    if facts is None:
        try:
            state = json.loads((default_work_root(root) / "guidance-v1.json").read_text(encoding="utf-8"))
            facts = (state.get("task") or {}).get("practiceFacts") or {}
        except (OSError, ValueError, UnicodeError, AttributeError):
            facts = {}
    lexical = (snapshot.get("retrievalDiagnostics") or {}).get("lexicalAnalysis") or {}
    linkage = snapshot.get("knowledgeLinkage") or {}
    coverage = snapshot.get("knowledgeCoverage") or {}
    delivery = snapshot.get("deliveryDiagnostics") or {}
    report = verification_report or {}
    selection = report.get("selection") or report.get("plan") or {}
    classification = selection.get("sourceClassification") or report.get("sourceClassification") or {}
    unknown_paths = sorted(p for p, names in classification.items() if isinstance(names, list) and "unknown" in names)
    if not unknown_paths:
        unknown_paths = sorted(facts.get("unknownPaths") or [])
    unknown_paths = unknown_paths[:32]
    policy_name = (config.get("check") or {}).get("policy") if isinstance(config.get("check"), dict) else None
    profile_state = "unknown"
    if "languageProfile" in config:
        try:
            parse_profile(config["languageProfile"])
            profile_state = "configured"  # syntax only, not verified benefit
        except LexicalProfileError:
            profile_state = "invalid"
    elif facts.get("mixedScriptWithoutProfile") or (lexical.get("mode") == "legacy" and lexical.get("mixedScriptEvidence")):
        profile_state = "not_configured"
    common = sorted(facts.get("commonLexicalTerms") or lexical.get("lowDiscriminationTerms") or [])[:8]
    reuse = sorted(facts.get("reuseDisabledSuites") or [])[:16]
    unlinked = (linkage.get("selectedWithoutKnownLinks") or [])[:4]
    cues = (delivery.get("unreviewedCues") or [])[:8]
    # No judgement of semantics, test coverage, or language preferences.
    observations = {
        "BP-LANGUAGE-001": (profile_state, {"mixedScriptEvidence": profile_state == "not_configured"}),
        "BP-LANGUAGE-002": ("opportunity" if common else "unknown", common),
        "BP-RETRIEVAL-001": ("opportunity" if cues else "unknown", cues),
        "BP-KNOWLEDGE-001": ("configured" if coverage.get("markdownConfigured") else "unknown", coverage.get("markdownConfigured")),
        "BP-KNOWLEDGE-002": ("opportunity" if unlinked else "unknown", unlinked),
        "BP-IMPACT-001": ("opportunity" if unknown_paths else "unknown", unknown_paths),
        "BP-VERIFY-001": ("opportunity" if reuse else "unknown", reuse),
    }
    rows = []
    for ident, practice in PRACTICES.items():
        status, observation = observations.get(ident, ("unknown", None))
        file = policy_name if practice.get("policy") else practice.get("file")
        if ident == "BP-IMPACT-001" and isinstance(file, str) and unknown_paths:
            # Include policy identity without exposing contents.
            from .configuration import _document
            try:
                observation = {"paths": unknown_paths, "policyFingerprint": stable_fingerprint(_document(root, config, file))}
            except ConfigurationError:
                observation = {"paths": unknown_paths, "policyFingerprint": None}
        key = _snapshot(config, ident, observation, file)
        decision = _decision(config, ident, practice["revision"], key)
        lock = lock_scope(locks, file, practice["pointer"]) if file and practice.get("pointer") else "none"
        locked = lock == "full"
        row = {"id": ident, **practice, "status": status, "observation": observation,
               "observationFingerprint": key, "locked": locked, "lockScope": lock, "reviewed": decision}
        previous = config.get("practiceDecisions")
        previous = previous.get(ident) if isinstance(previous, dict) else None
        if isinstance(previous, dict) and decision is None:
            row["priorReview"] = "practice-revised" if previous.get("revision") != practice["revision"] else "observation-changed-or-invalid"
        if file:
            row["file"] = file
        if locked and status in {"not_configured", "opportunity", "invalid"}:
            row["status"] = "locked"
        rows.append(row)
    return {"catalogRevision": CATALOG_REVISION, "practices": rows, "locks": locks,
            "basis": "current-config-and-observed-diagnostics", "semanticOptimality": "not-inferred"}


def remember_review(root: Path, ident: str, *, revision: int, observation_fingerprint: str,
                    disposition: str, reason: str) -> dict:
    """Record an explicit, version-bound project attestation, not a new gate."""
    from .configuration import require_locks
    from .io import atomic_json_write
    import re
    config = read_config(root)
    require_locks(root, config)
    if not (root / CONFIG).is_file():
        raise ConfigurationError("project configuration required")
    if (ident not in PRACTICES or revision != PRACTICES[ident]["revision"] or
            not re.fullmatch(r"[0-9a-f]{64}", observation_fingerprint) or
            disposition not in {"adopted", "exception", "deferred"} or not reason.strip() or len(reason) > 500):
        raise ConfigurationError("invalid or outdated practice decision; use current config review")
    current = next(row for row in review(root)["practices"] if row["id"] == ident)
    if current["observationFingerprint"] != observation_fingerprint:
        raise ConfigurationError("practice observation changed; use current config review")
    decisions = config.setdefault("practiceDecisions", {})
    if not isinstance(decisions, dict) or (ident not in decisions and len(decisions) >= 128):
        raise ConfigurationError("invalid practiceDecisions collection")
    decisions[ident] = {"revision": revision, "observationFingerprint": observation_fingerprint,
                        "disposition": disposition, "reason": reason}
    atomic_json_write(root / CONFIG, config)
    return {"id": ident, **decisions[ident], "provenance": "project-attestation"}
