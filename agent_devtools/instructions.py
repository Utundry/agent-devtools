"""Trusted workflow content. Project guidance cannot replace these instructions."""
from __future__ import annotations

import hashlib
import re
from typing import Any

from .onboarding import managed_block
from .work.knowledge_compact import compact_cue

# Stable names double as event identifiers. Full text is returned only on expansion.
_RULES = {
    "alignment": (
        "Clarify material gaps before implementing.",
        'Resolve the Task Gap Resolution Gate before substantial work. `begin --goal ...` assumes no material gaps and '
        'proceeds without a user turn. Use `--alignment-pending` when needed. If `begin` reports alignment ready, do '
        'not run `work align` as a ritual. `work align --user-approved` is valid only after a recorded material gap '
        'requires clarification. For ambiguity risking expensive rework or a changed result, offer concrete options and'
        ' obtain explicit clarification before implementation. Record cheap reversible assumptions autonomously.'
    ),
    "docs": (
        "Mark reusable rules in the registered canonical source.",
        'Documentation discipline: when editing canonical docs, mark reusable requirements, decisions, constraints and '
        'failure modes immediately after their headings. Separate independent rules, preserve stable IDs and '
        'distinguish plans from implemented behavior. Register marked paths or globs in '
        'knowledgeSources.markdown.include. Review changed sections for omissions and add verified source anchors or '
        'mapped components where applicable. Leave transient reports and examples unmarked. Keep one canonical '
        'representation. After task alignment is ready, prefer editing the existing canonical Markdown section for '
        'reusable facts that belong in documentation. In sources enabled by `knowledgeSources.markdown.include`, mark '
        'that section once (for example `<!-- knowledge: '
        '{"id":"D-001","kind":"decision","subject":"component/contract","status":"active"} -->` immediately after its '
        'heading; the body is the statement). Use a stable unique ID, known scope and verified source anchors where '
        'relevant; improve existing links when using a fact, not by mass classification. Prefer a stable rule and its '
        'source over copying a computed count; qualify historical facts by release/conditions. Optional '
        'compactKnowledge.summary should state the actual reusable invariant; author constraints and exceptions for '
        'essential conditions and bind statementSha256 to the exact statement. An excerpt or a delivered ID is not a '
        'complete condition; do not infer missing semantics from the retrieval score. Do not mass-mark unrelated '
        'documentation. Do not copy the same fact into JSON or journal.'
    ),
    "cognition": (
        "Capture semantic events without duplicating documentation.",
        'Use meaningful cognition for session-local reasoning or standalone reusable facts not represented in '
        'documentation. When two or more meaningful semantic events are ready together, prefer `cognition batch` so one'
        ' CLI invocation preserves them as separate typed events; use a single cognition command for an isolated event '
        'rather than artificially delaying it. Use exactly one semantic-text source: positional text or `--text` is '
        'fine for short shell-safe strings; for multiline text, Unicode, quotes, or other shell-sensitive content '
        'prefer UTF-8 `--stdin` or `--from-file`, especially on Windows or through intermediate command layers. When '
        'the agent already holds the text, prefer `--stdin`; use `--from-file` when the content is naturally '
        'file-backed. Add a stable `--subject` at capture time only when the statement is intended to be '
        'reusable/durable; subjectless cognition is deliberately session-local. Do not use `task update` for normal '
        'findings/decisions/assumptions; use `cognition`. Do not use `work enter` instead of `begin`. Do not use `work '
        'finish` for routine completion; use `work complete`; checkpoint only when semantic closeout needs review. Do '
        'not call `knowledge promote` directly in routine work.'
    ),
    "knowledge": (
        "Check affected facts and preserve required decisions.",
        'Consult durable knowledge before changing behavior. A fresh clone may lack `.agent-work`. Project-owned '
        '`.agent-knowledge` JSON and configured marked Markdown are durable. Pass known IDs via `begin --scope`, never '
        'invent them. Read returned statements and expand excerpts by source or exact reference. Investigate coverage, '
        'classification, retrieval and budget before explaining misses. Semantic checkpoint is the routine authority '
        'for durable classification, invoked by work complete. For uncovered REQUIRED facts, mark canonical Markdown or'
        ' use `cognition checkpoint --promote-required`. Combined `cognition batch --stdin --promote-required` covers '
        'all required task candidates. After capture succeeds retry only the checkpoint. Advisory events may be '
        'remembered by ID, zero promotions is valid. Before checkpoint or completion, review affected knowledge '
        'candidates within this task (a changed source is not proof of stale meaning). Prefer updating existing '
        'canonical facts or explicit supersession to duplicating them; perform a Knowledge Review: compare request and '
        'implementation (architecture, invariants, requirements, failure modes) with existing durable knowledge; '
        'capture new reusable facts in marked canonical Markdown or with subject-bearing cognition, not duplicate '
        'records or mere release notes/chat.'
    ),
    "failure": (
        "Bind failure evidence and check retry limits before retrying.",
        'Tool Failure Recovery: record each observed external-tool failure once with `cognition tool-failure`; do not '
        'manually count equivalent attempts. Agent DevTools derives the retry count from the semantic journal using the'
        ' failure fingerprint and stops retrying when the same unresolved fingerprint reaches two observations. A '
        'materially different error or failed precondition is a distinct failure, not another retry of the previous '
        'one. Classify the failure with `--kind`; when it comes from `verify run`, bind the failed evidence with '
        '`--verification-id latest` (or its exact record id). For an executable fallback, run it through `verify run '
        '--fallback-for <fingerprint> -- <command>` so the original failure remains in history and a successful '
        'fallback resolves the matching blocker. Do not loop. Optional work may fallback or skip; mandatory work blocks'
        ' completion until recovered. Always preserve already completed findings, evidence, decisions, and '
        'verification. Fix assertion failures without separate tool-failure registration. For external observations use'
        ' `verify record --external-tool <tool> --label <scenario> --status pass|fail --summary <result> --artifact '
        '<relative-path>` or --evidence. Link rechecks with --recheck-of latest and recovered tool failures with '
        '--fallback-for. Attestations never replace native checks or acceptance.'
    ),
    "verification": (
        "Check profile evidence and reuse an existing valid PASS.",
        'Read-only development tasks may use `work complete --no-change` with an unchanged project snapshot, including '
        'dirty or Gitless trees. No test PASS is claimed. For interim development checks use `check run --profile '
        'affected`. Current bound PASS is reused even without Git. Do not repeat current checks. Raw commands and '
        'verify run are not native reports. Review same-key diagnostics before enabling reuseWithinTask or '
        'reuseAcrossTasksSeconds for deterministic suites. Keep required coverage. Deployment needs an operational '
        'profile, artifact identity, rollback and target smoke evidence. Research uses `python devtools/agent/agent.py '
        'verify research`. Other profiles record explicit evidence. Include untracked knowledge in canonical handoffs. '
        'Fix assertion failures without separate tool-failure registration. For external observations use `verify '
        'record --external-tool <tool> --label <scenario> --status pass|fail --summary <result> --artifact '
        '<relative-path>` or --evidence. Link rechecks with --recheck-of latest and recovered tool failures with '
        '--fallback-for. Attestations never replace native checks or acceptance.'
    ),
    "config": (
        "Respect locks and compare language changes before adoption.",
        'Best Practices are advisory. Make cheap, authorized, reversible project config or impact improvements when '
        'evidence warrants. Use `config review` for concrete needs. Respect locks and verification/release gates. Never'
        ' change profile to pass. Use `config lock POINTER --reason REASON` for intentional pins and obtain explicit '
        'approval to remove user locks. Set languageProfile from known project languages, never the OS. Before language'
        ' changes run `config compare --language-profile PROFILE.json --query GOAL`. Compare essential constraints and '
        'noise under the same query and scope. Use lexicalAliases for ranking and knowledgeRelevance.queryAliases for '
        'scope. Keep useful changes only.'
    ),
    "release": (
        "Verify the artifact and target before reporting release success.",
        'Use the project-native builder, verify the artifact and its identity, and preserve the original source and '
        'rollback path. Obtain authorization before publishing or deploying. Verify the published version separately '
        'from the deployed version. For deployment use a configured operational profile, record target smoke evidence '
        'and report pending acceptance explicitly. Treat `devtools/agent/`, `.agent-cache/`, `.agent-work/`, and '
        '`.agent-bootstrap-report.json` as disposable local runtime/state; keep project knowledge/configuration '
        'tracked. Non-development profiles may create portable workspace snapshots for handoff/archival; snapshots must'
        ' not include disposable runtime/cache trees. Agent DevTools orchestrates existing project-native '
        'Git/build/test/release/domain tools; do not duplicate or bypass those tools with a parallel workflow. Preserve'
        " pre-existing changes; never reset or rewrite another participant's work without permission. Contextual "
        'guidance is advisory, may be tuned in project configuration, and cannot waive safety, alignment, verification '
        'or release gates. Do not treat delivery counts as usefulness ratings.'
    ),
    "completion": (
        "Review knowledge and acceptance before work complete.",
        'Completion: alignment ready, technical verification passes, no unresolved blockers. Check user-visible outcome'
        ' separately; delegate untestable necessary scenarios with reproducible numbered steps, expected observable '
        'results and failure-report guidance. Mark user acceptance pending, not PASS; delegation is not evidence of a '
        'successful test. Before checkpoint or completion, review affected knowledge candidates within this task (a '
        'changed source is not proof of stale meaning). Prefer updating existing canonical facts or explicit '
        'supersession to duplicating them; perform a Knowledge Review: compare request and implementation '
        '(architecture, invariants, requirements, failure modes) with existing durable knowledge; capture new reusable '
        'facts in marked canonical Markdown or with subject-bearing cognition, not duplicate records or mere release '
        'notes/chat. Supply `work complete --knowledge-review` (updated/unchanged/pending), `--acceptance-review` '
        '(accepted/pending/not-applicable), `--review-note` (specific evidence/reason/delegation). Distinguish updated '
        'knowledge, reviewed with no additions needed (and why), and pending; never claim knowledge was preserved '
        'solely because a checkpoint ran. Semantic checkpoint is the routine authority for durable classification, '
        'invoked by work complete. For uncovered REQUIRED facts, mark canonical Markdown or use `cognition checkpoint '
        '--promote-required`. Combined `cognition batch --stdin --promote-required` covers all required task '
        'candidates. After capture succeeds retry only the checkpoint. Advisory events may be remembered by ID, zero '
        'promotions is valid.'
    ),
    "tips": (
        "Optional workflow and diagnostic commands.",
        'Canonical routine: `begin` -> project-native work -> `work complete`. Do not start routine work with `work '
        'enter`. Reserve it for debugging or integrating the lifecycle primitive. Follow executable next actions on '
        'completion errors. Normal surface includes automatic checks and semantic checkpoint at completion. Use '
        'standalone `knowledge validate`, `cognition checkpoint` and `check run` only for concrete intermediate needs. '
        'Do not explore advanced primitives routinely. Optional `work report` shows consolidated results read-only '
        'after completion.'
    ),
}


def _record(name: str) -> dict[str, Any]:
    if name == "core":
        summary, body = "Follow the permanent project workflow.", managed_block()
        level = "mandatory"
    elif name in _RULES:
        summary, body = _RULES[name]
        level = "advisory" if name == "tips" else "conditional"
    else:
        raise ValueError("Unknown instruction. Choose " + ", ".join(["core", *_RULES]))
    digest = hashlib.sha256(body.encode()).hexdigest()
    return {"id": "instruction:" + name, "kind": "instruction", "subject": "workflow." + name,
            "level": level, "statement": body,
            "compactKnowledge": {"summary": summary, "statementSha256": digest}}


def cue(name: str) -> dict[str, Any]:
    record = _record(name)
    return {**compact_cue(record, 240), "level": record["level"], "expandRef": record["id"],
            "revisionRef": record["id"] + "@" + record["compactKnowledge"]["statementSha256"]}


def expand(reference: str) -> dict[str, Any]:
    ident, sep, revision = reference.partition("@")
    record = _record(ident.removeprefix("instruction:"))
    digest = record["compactKnowledge"]["statementSha256"]
    if sep and revision != digest:
        raise ValueError(f"Instruction revision unavailable. Review the current rule with context expand {ident}")
    return {"format": "agent-devtools-instruction", "formatVersion": 1, "record": record,
            "reference": ident + "@" + digest, "effectiveLifecycleStatus": "active"}


def catalog() -> dict:
    return {"expand": "context expand instruction:NAME", "instructions": [
        {"reference": "instruction:" + name, "level": _record(name)["level"]}
        for name in ("core", *_RULES)]}


def render(row: dict) -> str:
    return f"  {row['level']} · context expand {row['expandRef']} · {row['summary']}"


def entry_cues(entry: dict, profile: str, guidance: dict) -> list[dict]:
    """Route observed context without treating a word in the goal as a gate."""
    task = entry.get("task") or {}
    text = " ".join([task.get("goal") or "", *(task.get("scope") or [])]).casefold()
    paths = (entry.get("brief") or {}).get("changedFiles") or []
    hints = [h["id"] for h in guidance.get("hints", [])]
    names = []
    if not entry.get("alignmentReady"):
        names.append("alignment")
    if task.get("blockers"):
        names.append("failure")
    if re.search(r"\b(release|deploy\w*|publish\w*|релиз\w*|опубликов\w*|публикац\w*|разв[её]рт\w*)\b", text):
        names.append("release")
    if re.search(r"\b(docs?|documentation|markdown|документаци\w*|разметк\w*)\b|\.md\b", text) or any(
            str(path).lower().endswith(".md") for path in paths):
        names.append("docs")
    if (re.search(r"\b(config|configuration|languageprofile|конфигураци\w*)\b", text)
            or any(p in ("agent-tools.json", "agent-check.policy.json") for p in paths)
            or any(i.startswith(("configuration.", "language.")) for i in hints)):
        names.append("config")
    if profile != "development" or re.search(r"\b(verification|verify|проверки|тестирование)\b", text):
        names.append("verification")
    return [cue(name) for name in names]
