from __future__ import annotations

from pathlib import Path
from typing import Any

AGENTS_REL = Path("AGENTS.md")
AGENTS_BEGIN = "<!-- >>> Agent DevTools workflow >>>"
AGENTS_END = "<!-- <<< Agent DevTools workflow <<< -->"


def managed_block() -> str:
    return "\n".join((
        AGENTS_BEGIN,
        "## Agent DevTools workflow",
        "",
        "This project uses Agent DevTools as the mandatory lightweight work contract for substantial agent work.",
        "",
        "- Use `begin` once per task. Do not rerun `begin` for ordinary user follow-ups. Do not run `workflow show` or `capabilities --json` as a routine preamble. Consult help only when uncertain.",
        "- Canonical routine: `begin` -> project-native work -> `work complete`. Do not start routine work with `work enter`. Reserve it for debugging or integrating the lifecycle primitive. Follow executable next actions on completion errors.",
        "- Consult durable knowledge before changing behavior. A fresh clone may lack `.agent-work`. Project-owned `.agent-knowledge` JSON and configured marked Markdown are durable. Pass known IDs via `begin --scope`, never invent them. Read returned statements and expand excerpts by source or exact reference. Investigate coverage, classification, retrieval and budget before explaining misses.",
        "- Resolve the Task Gap Resolution Gate before substantial work. `begin --goal ...` assumes no material gaps and proceeds without a user turn. Use `--alignment-pending` when needed. If `begin` reports alignment ready, do not run `work align` as a ritual. `work align --user-approved` is valid only after a recorded material gap requires clarification. For ambiguity risking expensive rework or a changed result, offer concrete options and obtain explicit clarification before implementation. Record cheap reversible assumptions autonomously.",
        "- Normal surface includes automatic checks and semantic checkpoint at completion. Use standalone `knowledge validate`, `cognition checkpoint` and `check run` only for concrete intermediate needs. Do not explore advanced primitives routinely.",
        "- Managed-state write path: use its canonical CLI/API for active task state, journal, managed JSON durable knowledge, verification evidence, handoff, projections and update/release state. Inspect stores for diagnosis only. Validated direct writes are reserved for explicit migration/repair paths. Never create `.agent-knowledge` records manually when checkpoint/remember/promotion can perform the transition.",
        "- Do not use `task update` for normal findings/decisions/assumptions; use `cognition`. Do not use `work enter` instead of `begin`. Do not use `work finish` for routine completion; use `work complete`; checkpoint only when semantic closeout needs review. Do not call `knowledge promote` directly in routine work.",
        "- After task alignment is ready, prefer editing the existing canonical Markdown section for reusable facts that belong in documentation. In sources enabled by `knowledgeSources.markdown.include`, mark that section once (for example `<!-- knowledge: {\"id\":\"D-001\",\"kind\":\"decision\",\"subject\":\"component/contract\",\"status\":\"active\"} -->` immediately after its heading; the body is the statement). Use a stable unique ID, known scope and verified source anchors where relevant; improve existing links when using a fact, not by mass classification. Prefer a stable rule and its source over copying a computed count; qualify historical facts by release/conditions. Optional compactKnowledge.summary should state the actual reusable invariant; author constraints and exceptions for essential conditions and bind statementSha256 to the exact statement. An excerpt or a delivered ID is not a complete condition; do not infer missing semantics from the retrieval score. Do not mass-mark unrelated documentation. Do not copy the same fact into JSON or journal. Use meaningful cognition for session-local reasoning or standalone reusable facts not represented in documentation. When two or more meaningful semantic events are ready together, prefer `cognition batch` so one CLI invocation preserves them as separate typed events; use a single cognition command for an isolated event rather than artificially delaying it. Use exactly one semantic-text source: positional text or `--text` is fine for short shell-safe strings; for multiline text, Unicode, quotes, or other shell-sensitive content prefer UTF-8 `--stdin` or `--from-file`, especially on Windows or through intermediate command layers. When the agent already holds the text, prefer `--stdin`; use `--from-file` when the content is naturally file-backed. Add a stable `--subject` at capture time only when the statement is intended to be reusable/durable; subjectless cognition is deliberately session-local.",
        "- Documentation discipline: when editing canonical docs, mark reusable requirements, decisions, constraints and failure modes immediately after their headings. Separate independent rules, preserve stable IDs and distinguish plans from implemented behavior. Register marked paths or globs in knowledgeSources.markdown.include. Review changed sections for omissions and add verified source anchors or mapped components where applicable. Leave transient reports and examples unmarked. Keep one canonical representation.",
        "- Local versioned Best Practices are advisory: when a concrete opportunity arises in your task, independently make cheap, reversible, authorized improvements to project-owned agent-tools.json or impact policy; no extra user permission for routine configuration tuning. Check `config review` only for a concrete need. Use `config compare --language-profile PROFILE.json --query GOAL` before adopting a language change; inspect actual essential constraints and noise, not just counts. Keep a useful delta or retain the existing configuration with an optional version-bound `config decide` exception/defer. Do not change unrelated settings, remove user locks, weaken verification or release gates, or alter the work profile just to get PASS. Explicit `config lock POINTER --reason REASON` pins an intentional project setting; user locks require explicit user approval. Existing locks are respected even if a newer practice recommends a different value. No mandatory config review, compare or lock command for every task.",
        "- Set project-owned `languageProfile` in agent-tools.json once from known developer/documentation languages, e.g. {\"primary\":\"ru\",\"languages\":[\"ru\",\"en\"]}; do not guess from the OS locale. Optional overrides.stopWords.add/remove, protectedTerms, termWeights and lexicalAliases are deltas to built-in language packs. Use lexicalAliases for ranking-only phrase equivalences, existing knowledgeRelevance.queryAliases for mapped scopes. Improve specific domain terms and aliases only when observed retrieval misses or noise justify it; compare the same query before/after, retain explicit scope and gates, no mandatory language review.",
        "- Optional `work report` shows consolidated results read-only after completion.",
        "- For read-only development tasks only, `work complete --no-change` requires the same clean Git HEAD at both boundaries. It claims no test PASS. For configured development suites use `check run --profile affected` for interim tests, or let `work complete` verify. Current bound PASS is reused even without Git; raw test commands or `verify run` are not native check reports. Do not repeat current checks. For suites explicitly configured with reuseWithinTask=true, work complete can reuse a physically observed PASS in the current task even with cache:false; never infer that permission for an undeclared suite. When concrete fallback paths or same-key PASS diagnostics expose a configuration gap, review the existing impact/reuse policy and tune only verified safe cases; preserve required suites. For deployment distinguish artifact identity, backup/rollback and target smoke evidence; use a deliberately configured operational workspace/profile, never switch the development profile to bypass its gates. Research uses guided `python devtools/agent/agent.py verify research`; other profiles record explicit evidence. Use the canonical change-set for handoff, including untracked durable knowledge.",
        "- Semantic checkpoint is the routine authority for durable-memory classification; work complete invokes that authority without a separate checkpoint command. If required events still lack durable representation after Knowledge Review, either mark the existing canonical Markdown section or promote REQUIRED decisions/requirements via `cognition checkpoint --promote-required`, or combine capture and promotion with `cognition batch --stdin --promote-required` (JSON array; covers all required candidates of the current task). If capture succeeded but promotion failed, resume checkpoint rather than replaying batch. Advisory events may be remembered by event id after checkpoint; session-only events need no promotion; zero promotions is valid.",
        "- Ordinary product/test assertion failures are verification results, not tool failures; fix and recheck without a second failure-registration ceremony. For a result already observed in a native external tool, use `verify record --external-tool <tool> --label <scenario> --status pass|fail --summary <observed result> --evidence <reference>` (or `--artifact <project-relative report>`); optional `--recheck-of latest` links a failed result of the same label. If recovering a recorded tool failure, add `--fallback-for <fingerprint>` to the external attestation rather than manufacturing a wrapper check. An attestation is not executed evidence and does not replace native check or user acceptance.",
        "- Tool Failure Recovery: record each observed external-tool failure once with `cognition tool-failure`; do not manually count equivalent attempts. Agent DevTools derives the retry count from the semantic journal using the failure fingerprint and stops retrying when the same unresolved fingerprint reaches two observations. A materially different error or failed precondition is a distinct failure, not another retry of the previous one. Classify the failure with `--kind`; when it comes from `verify run`, bind the failed evidence with `--verification-id latest` (or its exact record id). For an executable fallback, run it through `verify run --fallback-for <fingerprint> -- <command>` so the original failure remains in history and a successful fallback resolves the matching blocker. Do not loop. Optional work may fallback or skip; mandatory work blocks completion until recovered. Always preserve already completed findings, evidence, decisions, and verification.",
        "- Interruption Resume: after a transport/chat/SSE interruption or lost turn, run `begin` without `--goal` before continuing. Follow project state and its next action. Do not reconstruct progress from conversation memory. Preserve recorded cognition, verification and blockers.",
        "- Completion: alignment ready, technical verification passes, no unresolved blockers. Check user-visible outcome separately; delegate untestable necessary scenarios with reproducible numbered steps, expected observable results and failure-report guidance. Mark user acceptance pending, not PASS; delegation is not evidence of a successful test. Before checkpoint or completion, review affected knowledge candidates within this task (a changed source is not proof of stale meaning). Prefer updating existing canonical facts or explicit supersession to duplicating them; perform a Knowledge Review: compare request and implementation (architecture, invariants, requirements, failure modes) with existing durable knowledge; capture new reusable facts in marked canonical Markdown or with subject-bearing cognition, not duplicate records or mere release notes/chat. Supply `work complete --knowledge-review` (updated/unchanged/pending), `--acceptance-review` (accepted/pending/not-applicable), `--review-note` (specific evidence/reason/delegation). Distinguish updated knowledge, reviewed with no additions needed (and why), and pending; never claim knowledge was preserved solely because a checkpoint ran.",
        "- Treat `devtools/agent/`, `.agent-cache/`, `.agent-work/`, and `.agent-bootstrap-report.json` as disposable local runtime/state; keep project knowledge/configuration tracked. Non-development profiles may create portable workspace snapshots for handoff/archival; snapshots must not include disposable runtime/cache trees.",
        "- Agent DevTools orchestrates existing project-native Git/build/test/release/domain tools; do not duplicate or bypass those tools with a parallel workflow. Preserve pre-existing changes; never reset or rewrite another participant's work without permission. Contextual guidance is advisory, may be tuned in project configuration, and cannot waive safety, alignment, verification or release gates. Do not treat delivery counts as usefulness ratings.",
        "- If the local runtime is missing, restore/update it with the approved Agent DevTools bootstrap installer before substantial work.",
        "",
        "Project/environment-specific instructions may add constraints, but should not duplicate CLI syntax or contradict this workflow contract.",
        AGENTS_END,
    ))



def action(root: Path) -> str:
    path = root / AGENTS_REL
    if not path.exists():
        return "create"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return "update-managed-block"
    block = managed_block()
    if block in text:
        return "unchanged"
    if AGENTS_BEGIN in text or AGENTS_END in text:
        return "update-managed-block"
    return "append"


def ensure(root: Path) -> str:
    path = root / AGENTS_REL
    planned = action(root)
    if planned == "unchanged":
        return planned
    try:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
    except (OSError, UnicodeDecodeError):
        text = ""
    block = managed_block()
    start = text.find(AGENTS_BEGIN)
    end = text.find(AGENTS_END)
    if start >= 0 and end >= start:
        end += len(AGENTS_END)
        prefix = text[:start].rstrip("\n")
        suffix = text[end:].lstrip("\n")
        updated = "\n\n".join(part for part in (prefix, block, suffix) if part) + "\n"
    else:
        prefix = text.rstrip("\n")
        updated = ((prefix + "\n\n") if prefix else "") + block + "\n"
    path.write_text(updated, encoding="utf-8")
    return planned


def status(root: Path) -> dict[str, Any]:
    return {
        "format": "agent-devtools-agent-onboarding",
        "formatVersion": 1,
        "path": AGENTS_REL.as_posix(),
        "action": action(root),
        "managedBlock": True,
    }
