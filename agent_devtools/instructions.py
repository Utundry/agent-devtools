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

_REVIEW = (
    "Before checkpoint or completion, compare the request and implementation (architecture, invariants, "
    "requirements, failure modes) with durable knowledge. Use delegate review to prioritize affected records and MAIDEN findings. Source changes alone "
    "do not prove staleness. Update or supersede canonical facts. Capture new rules once in marked Markdown "
    "or subject-bearing cognition. Chat and release notes alone are insufficient.\n"
    "work complete runs the semantic checkpoint for durable classification. For uncovered REQUIRED facts, "
    "mark canonical Markdown or use `cognition checkpoint --promote-required`. "
    "`cognition batch --stdin --promote-required` covers all required task candidates. After successful capture "
    "retry only the checkpoint. Advisory events may be remembered by ID. Zero promotions is valid."
)

_EVIDENCE = (
    "Treat assertion failures as verification results. Fix their causes without tool-failure registration. For external evidence use "
    "`verify record --external-tool TOOL --label SCENARIO --status pass|fail --summary RESULT --artifact PATH` "
    "(relative path) or --evidence. Link rechecks with --recheck-of latest and recovery with --fallback-for. "
    "Attestations never replace native checks or acceptance."
)

_SHARED = {"knowledge": _REVIEW, "completion": _REVIEW, "failure": _EVIDENCE, "verification": _EVIDENCE}


def batch_statements(items):
    """Only factor explicitly shared suffixes within this one text response."""
    shown = {}
    for item in items:
        record = item["record"]
        text = record["statement"]
        block = _SHARED.get(record["id"].removeprefix("instruction:"))
        if block and text.endswith("\n" + block):
            first = shown.setdefault(block, record["id"])
            if first != record["id"]:
                text = text.removesuffix(block) + f"Shared rules: see {first} above."
        yield item["reference"], text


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
        "After alignment edit canonical Markdown in the user's language unless instructed otherwise. Preserve "
        "quotes, requirements and IDs. Register paths in knowledgeSources.markdown.include. Mark each reusable "
        "requirement, decision, constraint or failure mode once below its heading, e.g. <!-- knowledge: "
        "{\"id\":\"D-001\",\"kind\":\"decision\",\"subject\":\"component/contract\",\"status\":\"active\"} -->. Keep IDs unique "
        "and stable. The body is the statement. Add known scope and verified anchors or components. Verify with "
        "symbols PATH before storing PATH#symbol:NAME. Review omissions and improve links as used. Avoid bulk "
        "marking and duplicate JSON/journal entries. Leave examples and temporary reports unmarked. Separate plans "
        "from shipped behavior. Prefer sourced rules over counts. Qualify history by release/conditions. Optional "
        "compactKnowledge.summary must retain constraints and exceptions, with statementSha256 bound to the exact "
        "statement. Never infer missing conditions from scores, IDs or excerpts."
    ),
    "cognition": (
        "Capture semantic events without duplicating documentation.",
        "Write tool requests and technical observations in English. Capture meaningful session events or "
        "undocumented reusable facts. Prefer cognition batch for multiple ready events, single commands otherwise. "
        "Use one text source. Positional text or --text for short safe strings, for multiline text, Unicode, "
        "quotes, or other shell-sensitive content prefer UTF-8 `--stdin` or `--from-file`, especially on Windows "
        "or through intermediate command layers. When the agent already holds the text, prefer `--stdin`. Use "
        "stable --subject only for durable statements. Subjectless events are session-local. Leave normal task "
        "updates to the lifecycle. Use checkpoint only when semantic closeout needs review. Avoid direct knowledge "
        "promote in routine work."
    ),
    "knowledge": (
        "Check affected facts and preserve required decisions.",
        "Before changing behavior consult project .agent-knowledge JSON and registered Markdown. "
        "A fresh clone may lack .agent-work. Pass only known IDs via begin --scope. Read statements, "
        "expand excerpts by source or exact reference. Check coverage, classification, retrieval and budget "
        "before explaining misses."
    ),
    "failure": (
        "Bind failure evidence and check retry limits before retrying.",
        "Expected misses are results. Native delegate timeouts with a timeouts receipt are already recorded. "
        "Do not duplicate these via cognition. Stop at two matching timeouts. Record other unexpected tool, environment or permission failures once via "
        "cognition tool-failure --kind, do not manually count equivalent attempts. ADT stops retries after two "
        "unresolved observations per journal fingerprint. A materially different error or failed precondition is a "
        "distinct failure. Bind failed verify run via --verification-id latest or exact ID. Recover via verify run "
        "--fallback-for FINGERPRINT -- COMMAND. PASS resolves the matching blocker. For prior recovery use "
        "--recovered for consecutive identical commands and labels or --verification-id FAILED_ID --recovered-by "
        "PASS_ID. Never loop. Optional work may fallback or skip, mandatory work blocks completion until "
        "recovered. Always preserve already completed findings, evidence, decisions and verification."
    ),
    "verification": (
        "Check profile evidence and reuse an existing valid PASS.",
        "Development: use `check run --profile affected` or `delegate check --background` for interim checks. Reuse current bound PASS even without Git. "
        "Raw commands and verify run cannot replace native reports. Read-only work with an unchanged snapshot "
        "(including dirty or Gitless trees) permits `work complete --no-change` without claiming test PASS. "
        "Check same-key diagnostics before enabling reuseWithinTask or reuseAcrossTasksSeconds for deterministic suites. "
        "Preserve coverage. Deployment requires an operational profile, artifact identity, rollback and target smoke evidence. "
        "Research: `python devtools/agent/agent.py verify research`. Other profiles need explicit evidence. "
        "Include untracked knowledge in canonical handoffs."
    ),
    "config": (
        "Tune retrieval on misses. Respect locks and compare language changes before adoption.",
        "You own semantic search tuning. Check coverage, lifecycle, classification, scope, ranking and budget. On "
        "AGENT_DIAGNOSIS verify named markers and expected IDs. Run config compare --current --stage start --query "
        "GOAL --watch ID before and after authorized changes. Report blockers and missing evidence. Compare "
        "English and user-language queries plus an unrelated control under identical scope, paths, stage and "
        "budget. Preserve source, essential constraints and acceptable noise. Best Practices are advisory. Use "
        "config review for concrete needs. Make only justified, cheap, reversible, authorized adjustments. Respect "
        "locks and verification/release gates. Never change profile to pass. Pin via config lock POINTER --reason "
        "REASON. Removing user locks requires explicit approval. Derive languageProfile from project languages, "
        "never OS. First run config compare --language-profile PROFILE.json --query GOAL. Repeat --query and "
        "--watch ID or use --cases FILE with [{\"query\":\"...\",\"expect\":[\"ID\"]}], [] for controls. lexicalAliases "
        "affects ranking, knowledgeRelevance.queryAliases scope."
    ),
    "release": (
        "Verify the artifact and target before reporting release success.",
        "Obtain authorization before publishing or deploying. Use native Git/build/test/release/domain tools "
        "through ADT without duplicating or bypassing them. Verify artifact identity, publication and deployment "
        "separately. Deployment requires an operational profile, target smoke evidence and explicit pending "
        "acceptance. Preserve source, rollback path and existing changes. Never reset or rewrite others' work "
        "without permission. Track project knowledge/configuration. Exclude disposable devtools/agent/, "
        ".agent-cache/, .agent-work/ and .agent-bootstrap-report.json from portable non-development snapshots. "
        "Project guidance is tunable advice. Never waive safety, alignment, verification or release gates. "
        "Delivery counts do not measure usefulness."
    ),
    "completion": (
        "Review knowledge and acceptance before work complete.",
        "Require ready alignment, passing checks and no blockers. Verify user-visible outcomes separately. For "
        "untested scenarios provide reproducible numbered steps, expected results and failure reporting. Keep "
        "acceptance pending. Delegation cannot prove PASS. Use complete updated|unchanged|pending "
        "accepted|pending|not-applicable \"evidence or delegation\" or work complete --knowledge-review "
        "--acceptance-review --review-note. Explain updated, reviewed with no additions needed, or pending. After "
        "checkpoint never claim knowledge was preserved without evidence. Optionally repeat --used-knowledge REF "
        "for applied facts, especially beyond begin. Review gaps before tuning scope, aliases or budget. Search "
        "shared practices before --suggest-practice SUBJECT STATEMENT EVIDENCE. Exclude secrets. Confirm shared "
        "revisions only with explicit user approval."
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
        if name in _SHARED:
            body += "\n" + _SHARED[name]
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
    if row.get("repeatOffer") and row["level"] == "conditional":
        return f"  conditional · context expand {row['expandRef']}"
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
