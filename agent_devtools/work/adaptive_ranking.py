"""Bounded local evidence for ordering already selected domain hints."""
from __future__ import annotations

import sqlite3
from contextlib import closing

from .projection_delta import fingerprint
from .task_history import valid_digest, valid_id

MIN_TASKS = 3
MAX_TASKS = 128


def _terms(root, query):
    from ..core.lexical import load_profile
    from .context_projection import _lexical_terms
    profile, _ = load_profile(root)
    if profile:
        pairs = sorted((key, form) for key, forms in profile.terms(query).items()
                       for form in forms if 3 <= len(form) <= 64 and form.isalpha())
        return {fingerprint(key): form for key, form in pairs[:24]}
    words = sorted(w for w in _lexical_terms(query.replace(".", " ")) if 3 <= len(w) <= 64 and w.isalpha())
    return {fingerprint(w): w for w in words[:24]}


def remember(root, task, used):
    """One vote per completed task, term and exact knowledge revision."""
    from ..cues import _history
    from .context_projection import usage_path
    key = task.get("taskId")
    if task.get("status") != "completed" or not valid_id(key):
        return
    try:
        terms = _terms(root, task.get("goal") or "")
        if not terms:
            return
        events = _history(root, task)[1].get("events", {})
        revisions = {fingerprint([item["id"], item["revision"]]) for item in used}
        for ref, row in events.items():
            base, _, revision = ref.partition("@")
            if not base.startswith("knowledge:") or not valid_digest(revision):
                continue
            revision = fingerprint([base.removeprefix("knowledge:"), revision])
            if row.get("irrelevant"):
                revisions.discard(revision)
            elif row.get("used"):
                revisions.add(revision)
        if not revisions:
            return
        with closing(sqlite3.connect(usage_path(root), timeout=0.2)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS domain_feedback_v1 (
                seq INTEGER PRIMARY KEY, task TEXT UNIQUE NOT NULL, terms TEXT NOT NULL,
                revisions TEXT NOT NULL)""")
            db.execute("INSERT OR IGNORE INTO domain_feedback_v1(task, terms, revisions) VALUES (?, ?, ?)",
                       (key, " ".join(terms), " ".join(sorted(revisions)[:64])))
            db.execute("DELETE FROM domain_feedback_v1 WHERE seq IN "
                       "(SELECT seq FROM domain_feedback_v1 ORDER BY seq DESC LIMIT -1 OFFSET ?)", (MAX_TASKS,))
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return "Local domain feedback unavailable"


def rank(root, query, rows, groups):
    """Use the best supported single term/revision pair. Never sum query hits."""
    from .context_projection import usage_path
    path = usage_path(root)
    terms = _terms(root, query)
    if not terms or not path.is_file():
        return
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='domain_feedback_v1'").fetchone():
                return
            votes = {}
            for task, words, revisions in db.execute(
                    "SELECT task, terms, revisions FROM domain_feedback_v1 ORDER BY seq DESC LIMIT ?", (MAX_TASKS,)):
                for word in terms.keys() & set(words.split()):
                    for revision in revisions.split():
                        votes.setdefault((revision, word), set()).add(task)
    except (sqlite3.Error, OSError, TypeError, AttributeError):
        return
    if not votes:
        return
    for row in rows:
        matches = []
        for record in groups[row["domain"]]:
            revision = fingerprint([record["id"], fingerprint(record)])
            for word, term in terms.items():
                count = len(votes.get((revision, word), ()))
                if count >= MIN_TASKS:
                    matches.append((count, term, record["id"]))
        if matches:
            count, term, key = max(matches)
            row["feedback"] = {"term": term, "tasks": count, "knowledge": "knowledge:" + key}
    rows.sort(key=lambda r: (-r["matches"], -r.get("feedback", {}).get("tasks", 0)))
