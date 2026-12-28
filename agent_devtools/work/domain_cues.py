"""Bounded advisory links over the current projection. Never change selection."""
from __future__ import annotations

import re
from pathlib import Path

from ..check.config import load_check_config
from ..check.policy import load_policy
from ..core.pathmatch import matches_any
from .knowledge_maintenance import _anchor
from .scenario_cues import candidates


def _domain(subject):
    parts = re.split(r"[./]", subject.removeprefix("project.").removeprefix("project/"))
    if (len(parts) > 1 or subject.startswith(("project.", "project/"))) and re.fullmatch(r"[\w-]{2,64}", parts[0]):
        return parts[0].lower()


def _links(root, domain, records, config, policy, mapping):
    links = []
    seen = set()

    def add(suite, basis, **details):
        if suite in config.commands and suite not in seen and len(links) < 3:
            seen.add(suite)
            links.append(dict(suite=suite, basis=basis, **details))

    def by_feature(mask, ref, **details):
        features = policy.names_for_mask(mask, include_reserved=False)
        for suite, spec in policy.suites.items():
            hits = sorted(set(spec.impact).intersection(features))
            if hits:
                add(suite, "impact", knowledge=ref, components=hits[:4], **details)

    for record in records:
        ref = "knowledge:" + record["id"]
        if mapping is not None and mapping.selection_mode != "shadow":
            classified = mapping.record(record)
            if classified.state == "SCOPED":
                by_feature(mapping.expand(classified), ref, scope=mapping.record_scopes(record))
        for anchor in record.get("anchors", [])[:6]:
            parsed = _anchor(anchor)
            if not parsed:
                continue
            path = parsed[0]
            target = root / path
            if (not target.resolve().is_relative_to(root) or not target.is_file()
                    or matches_any(path, config.ignore)):
                continue
            mask, _ = policy.classify([path])
            if not mask & (policy.unknown_bit | policy.global_bit):
                by_feature(policy.expand(mask)[0], ref, path=path)
            for suite, cmd in config.commands.items():
                if matches_any(path, cmd.inputs):
                    add(suite, "input", path=path, knowledge=ref)

    # A literal input sharing a subject token is only a lead. Never expand globs
    # or assume a suite invokes a file because it hashes that file.
    if len(domain) >= 3:
        for suite, cmd in config.commands.items():
            if suite in seen or len(links) >= 3:
                continue
            for path in cmd.inputs[:128]:
                if domain not in re.split(r"[^\w]+|_", Path(path).stem.lower()) or not _anchor(path):
                    continue
                target = root / path
                if target.resolve().is_relative_to(root) and target.is_file() and not matches_any(path, config.ignore):
                    add(suite, "input-name", path=path)
                    break
    return links


def domain_cues(root, selected, admitted, mapping, *, query=""):
    groups = {}
    for item in selected:
        record = admitted.get(item["id"])
        if not record:
            continue
        name = _domain(record["subject"])
        if name:
            groups.setdefault(name, []).append(record)
    if not groups:
        return []
    ordered = sorted(groups, key=lambda name: -len(groups[name]))[:10]
    rows = [dict(domain=name, matches=len(groups[name]),
                 references=["knowledge:" + r["id"] for r in groups[name][:3]], checks=[])
            for name in ordered]
    try:
        config = load_check_config(root)
        policy = mapping.policy if mapping else load_policy(config.policy_path)
        for row in rows:
            name = row["domain"]
            row["checks"] = _links(root, name, groups[name], config, policy, mapping)
    except (OSError, RuntimeError, ValueError):
        # Knowledge remains useful in an unconfigured project.
        for row in rows:
            row["linksUnavailable"] = True
    rows.sort(key=lambda row: (-row["matches"], not row["checks"]))
    rows = rows[:3]
    if query:
        from .adaptive_ranking import rank
        rank(root, query, rows, groups)
    for row in rows:
        if not row.get("linksUnavailable"):
            try:
                row["scenarioPaths"] = candidates(root, row["domain"], row["checks"], config, groups[row["domain"]])
            except (OSError, RuntimeError):
                row["linksUnavailable"] = True
    return rows
