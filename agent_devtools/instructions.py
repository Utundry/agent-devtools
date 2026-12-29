"""Trusted workflow content. Project guidance cannot replace these instructions."""
from __future__ import annotations

import hashlib
import re
from typing import Any

from .onboarding import managed_block
from .work.knowledge_compact import compact_cue

AGENT_JUDGMENT = (
    "DevTools has no built-in AI. Heuristic hints can miss context. "
    "Verify sources and coverage. Tune retrieval on misses. Use English for tool requests and cognition, "
    "the user's language for replies and user-facing docs."
)

# Stable names double as event identifiers. Full text is returned only on expansion.
_RULES = {
    "database": (
        "Check the native migration chain and existing data before schema changes.",
        "Locate the supported schema versions, migration runner, journal and release manifest. "
        "Use the project's native upgrade path. Verify upgrades from supported baselines, "
        "preservation of existing data, interrupted retries and a recovery plan before deployment."
    ),
    "project-initialize": (
        "Ask before installing DevTools in another project.",
        "Report the observed target and its missing runtime. Offer install and configure, install only, "
        "defer, decline or suppress. State the affected files and checks. Record the actual choice with "
        "cue decide. Only use the approved bootstrap within that scope. Verify installation before "
        "marking applied. A stored decision is history and never grants new permission."
    ),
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
        "Write user-facing documentation in the user's language unless explicitly directed otherwise. "
        "Keep original quotations, requirements and identifiers intact. "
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
        'relevant. For implementation links verify symbol:PATH::NAME with symbols PATH and store PATH#symbol:NAME. Improve existing links when using a fact, not by mass classification. Prefer a stable rule and its '
        'source over copying a computed count; qualify historical facts by release/conditions. Optional '
        'compactKnowledge.summary should state the actual reusable invariant; author constraints and exceptions for '
        'essential conditions and bind statementSha256 to the exact statement. An excerpt or a delivered ID is not a '
        'complete condition; do not infer missing semantics from the retrieval score. Do not mass-mark unrelated '
        'documentation. Do not copy the same fact into JSON or journal.'
    ),
    "cognition": (
        "Capture semantic events without duplicating documentation.",
        "Write agent-authored technical observations and tool requests in English. Keep original requirements, "
        "quotes, identifiers and existing knowledge in their source language. "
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
        'An expected negative probe (no search hits or an absent optional path) is a result. '
        'Unexpected execution, permission and environment errors still require recording. '
        'Tool Failure Recovery: record each observed external-tool failure once with `cognition tool-failure`; do not '
        'manually count equivalent attempts. Agent DevTools derives the retry count from the semantic journal using the'
        ' failure fingerprint and stops retrying when the same unresolved fingerprint reaches two observations. A '
        'materially different error or failed precondition is a distinct failure, not another retry of the previous '
        'one. Classify the failure with `--kind`; when it comes from `verify run`, bind the failed evidence with '
        '`--verification-id latest` (or its exact record id). For an executable fallback, run it through `verify run '
        '--fallback-for <fingerprint> -- <command>` so the original failure remains in history and a successful '
        'fallback resolves the matching blocker. For an unrecorded failure already recovered by a later verify run, '
        'use --recovered for consecutive identical commands and labels, or --verification-id FAILED_ID --recovered-by PASS_ID. Do not loop. Optional work may fallback or skip; mandatory work blocks'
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
        "Tune retrieval on misses. Respect locks and compare language changes before adoption.",
        "You own semantic search tuning. Diagnose missing or noisy results using source coverage, lifecycle, "
        "classification, scope, ranking and budget. On AGENT_DIAGNOSIS verify named markers and expected IDs. "
        "Use `config compare --current --stage start --query GOAL --watch ID` before and after authorized changes. "
        "If blocked, report the cause and missing evidence. Compare representative English and user-language queries "
        "and an unrelated control under identical scope, paths, stage and budget. Keep changes only if relevant "
        "constraints survive and noise stays acceptable. Preserve source text. "
        'Best Practices are advisory. Make cheap, authorized, reversible project config or impact improvements when '
        'evidence warrants. Use `config review` for concrete needs. Respect locks and verification/release gates. Never'
        ' change profile to pass. Use `config lock POINTER --reason REASON` for intentional pins and obtain explicit '
        'approval to remove user locks. Set languageProfile from known project languages, never the OS. Before language'
        ' changes run `config compare --language-profile PROFILE.json --query GOAL`. Repeat --query for controls and '
        '--watch ID for expected records, or use --cases FILE with [{"query":"...","expect":["ID"]}] and '
        'an empty expect list for unrelated controls. Compare essential constraints and '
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
        'notes/chat. Optionally repeat `--used-knowledge REF` for facts actually used, especially those found '
        'outside begin. Review possible retrieval gaps before tuning scope, aliases or budget. Supply `work complete --knowledge-review` (updated/unchanged/pending), `--acceptance-review` '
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


# Shared normalization and phrase aliases. Matching a cue never authorizes an action.
_TERMS = {
    "storage": "queue queues очередь очереди очередью хранилище",
    "release": "release publish publishing выпуск выпуска релиз релиза релизов опубликуй опубликовать публикация выпусти архив сборка",
    "deployment": "deployment deploy deployed deploying install разверни развернуть развертывание развёртывание установи установить выложи сервере",
    "database.schema.change": "database migration migrations schema sql ddl миграция миграцию миграций миграции схема таблица таблицы таблицу бд mysql",
    "docs": "doc docs documentation markdown документация документацию документации разметка разметке разметку задокументируй",
    "config": "settings настроек config configuration configure languageprofile env настрой настройки настройка подключи подключить конфигурация конфигурации",
    "verification": "verification verify test testing проверь проверить проверки проверка тестирование протестируй убедись",
    "knowledge": "knowledge supersede знания знаний",
}


def intents(text, paths=(), profile=None):
    from .core.lexical import parse_profile
    profile = profile or parse_profile({"primary": "ru", "languages": ["ru", "en"]})
    terms = profile.features(text)
    found = {name for name, words in _TERMS.items()
             if any(terms.keys() & profile.features(word).keys() for word in words.split())}
    # Multi-word aliases can name either side of an intent.
    for phrase, group in (profile.aliases or {}).items():
        if any(f.channel == "alias" and key.endswith(":" + group)
               for key, features in terms.items() for f in features):
            for name, words in _TERMS.items():
                if any(profile.normalize(w) in phrase for w in words.split()):
                    found.add(name)
    if re.search(r"\b(?:semantic (?:search|retrieval)|knowledge retrieval|семантическ\w* поиск\w*|поиск\w* знаний)\b", text, re.I):
        found.add("retrieval")
    if re.search(r"\.md\b", text, re.I):
        found.add("docs")
    for item in paths:
        path = str(item.get("path", "") if isinstance(item, dict) else item).replace(chr(92), "/").lower()
        base = path.split("/")[-1]
        if base.endswith(".md"):
            found.add("docs")
        if base in ("agent-tools.json", "agent-check.policy.json") or base == ".env" or base.startswith(".env."):
            found.add("config")
        if base.endswith(".sql") or "migrations" in path.split("/") or base in ("schema.prisma", "migration.json"):
            found.add("database.schema.change")
        if base in ("release-deployment.json", "release-build.json", "build-release.php", "build_release.py"):
            found.add("release")
    return found


def entry_cues(entry: dict, profile: str, guidance: dict, *, signals=None) -> list[dict]:
    task = entry.get("task") or {}
    brief = entry.get("brief") or {}
    if signals is None:
        signals = intents(" ".join([task.get("goal") or "", *(task.get("scope") or [])]),
                          brief.get("changedFiles") or (brief.get("git") or {}).get("changedFiles", []))
    names = []
    if not entry.get("alignmentReady"):
        names.append("alignment")
    if any("tool" in str(b).lower() for b in task.get("blockers") or []):
        names.append("failure")
    if signals & {"release", "deployment"}:
        names.append("release")
    if "database.schema.change" in signals:
        names.append("database")
    if "docs" in signals:
        names.append("docs")
    if signals & {"config", "retrieval"} or any(h["id"].startswith(("configuration.", "language.")) for h in guidance.get("hints", [])):
        names.append("config")
    if profile != "development" or "verification" in signals:
        names.append("verification")
    if "knowledge" in signals:
        names.append("knowledge")
    return [cue(name) for name in names]
