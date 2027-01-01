"""Synthetic benchmark and separate explicitly authorized knowledge comparison."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
import tempfile

from .inference_client import _post

# Statement, positive RU query, positive EN query. Order fixes expected IDs.
CASES = (
    ("Отменённая бронь освобождает место в зале.", "Что освобождает отменённая бронь?",
     "Will cancelling a reservation make a seat available?"),
    ("После трёх ошибок входа учётная запись блокируется на час.", "Когда блокируется учётная запись?",
     "How many failed logins trigger a lockout?"),
    ("Повторная отправка письма возможна через минуту.", "Как скоро можно снова выслать сообщение?",
     "How soon can I resend an email?"),
    ("Скидки по разным купонам не суммируются.", "Можно ли совместить два промокода?",
     "Can I combine two discount vouchers?"),
    ("Просроченные книги нельзя продлить через сайт.", "Можно ли продлить просроченные книги онлайн?",
     "Is it possible to renew an overdue book online?"),
    ("Доставка крупной мебели доступна только в будни.", "В выходные привезут шкаф?",
     "Can a wardrobe be delivered on Sunday?"),
)
CONTROLS = ("Как измерить глубину озера?", "When is the next solar eclipse?")


def _lexical(queries):
    from ..work.context_projection import prepare_context
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        config = {"version": 1, "languageProfile": {"primary": "ru", "languages": ["ru", "en"]},
                  "knowledgeSources": {"markdown": {"include": ["rules.md"]}}}
        (root / "agent-tools.json").write_text(json.dumps(config), encoding="utf-8")
        sections = []
        for i, (rule, _, _) in enumerate(CASES):
            meta = dict(id=f"D-{i}", subject=f"fixture/rule-{i}", kind="decision", status="active")
            sections.append(f"# Rule {i}\n<!-- knowledge: {json.dumps(meta)} -->\n\n{rule}\n")
        (root / "rules.md").write_text("\n".join(sections), encoding="utf-8")
        selected = []
        for query in queries:
            result = prepare_context(root, task=query, stage="start", preview=True)
            if result["retrievalDiagnostics"]["eligibleRecords"] != len(CASES):
                raise ValueError("synthetic corpus incomplete")
            rows = result["knowledge"]
            selected.append(rows[0]["id"] if rows else None)
        return selected


def _vectors(provider, texts, *, before_request=None, **options):
    model = provider["models"]["embed"]
    vectors = []
    for offset in range(0, len(texts), 5):
        if before_request:
            before_request()
        batch = texts[offset:offset + 5]
        from .inference_history import manual_attempt
        with manual_attempt(provider, "embed"):
            raw = _post(provider, model, "/embeddings", {"input": batch}, **options)
            reason = "json"
            try:
                result = json.loads(raw.decode("utf-8"))
                reason = "model"
                if result.get("model") != model or "error" in result:
                    raise ValueError
                reason = "indices"
                rows = sorted(result["data"], key=lambda item: item["index"])
                if [r["index"] for r in rows] != list(range(len(batch))):
                    raise ValueError
                for row in rows:
                    reason = "shape"
                    v = row["embedding"]
                    if not isinstance(v, list) or not v or (vectors and len(v) != len(vectors[0])):
                        raise ValueError
                    reason = "values"
                    if not all(type(x) in (float, int) and math.isfinite(x) for x in v):
                        raise ValueError
                    reason = "norm"
                    norm = math.hypot(*v)
                    if not norm or not math.isfinite(norm):
                        raise ValueError
                    vectors.append([x / norm for x in v])
            except (ValueError, KeyError, TypeError, RecursionError, OverflowError, AttributeError):
                raise ValueError("invalid batch embeddings: " + reason) from None
    return vectors


def _prefixes(prefix):
    return {
        "none": ("", ""),
        "nomic": ("search_document: ", "search_query: "),
        "qwen3": ("", "Instruct: Given a question, retrieve the relevant rule that answers it.\nQuery:"),
    }[prefix]


def benchmark(provider, prefix, *, before_request=None):
    queries = [row[i] for i in (1, 2) for row in CASES] + list(CONTROLS)
    lexical = _lexical(queries)
    doc, query = _prefixes(prefix)
    options = dict(before_request=before_request, background=True) if before_request else {}
    vectors = _vectors(provider, [doc + row[0] for row in CASES] + [query + text for text in queries], **options)
    n = len(CASES)
    hits = {lang: {"lexical": 0, "vector": 0} for lang in ("ru", "en")}
    results = []
    for i, v in enumerate(vectors[n:]):
        scores = [math.fsum(a * b for a, b in zip(v, rule)) for rule in vectors[:n]]
        best = max(range(n), key=scores.__getitem__)
        lang = "ru" if i < n or i == 2 * n else "en"
        expected = f"D-{i % n}" if i < 2 * n else None
        nearest = f"D-{best}"
        if expected:
            hits[lang]["lexical"] += lexical[i] == expected
            hits[lang]["vector"] += nearest == expected
        results.append(dict(query=queries[i], expected=expected, lexical=lexical[i], vector=nearest,
                            cosine=round(scores[best], 5)))
    return dict(format="agent-devtools-synthetic-retrieval", formatVersion=1, model=provider["models"]["embed"],
                prefix=prefix, dimensions=len(vectors[0]), hits=hits, results=results)


def _fusion(lexical, vector):
    """Reciprocal rank fusion over two bounded candidate sets, ties favor lexical order."""
    scores = {}
    for ranking in (lexical, vector):
        for rank, key in enumerate(ranking, 1):
            scores[key] = scores.get(key, 0) + 1 / (10 + rank)
    return sorted(scores, key=scores.get, reverse=True)[:5]


def _excerpt(record):
    # Exclude fenced examples. This does not certify that prose is free of sensitive data.
    prose = re.split(r"(?m)^[ \t]*(?:```|~~~)", record["statement"], maxsplit=1)[0].strip()
    return (record["subject"] + "\n" + prose)[:700]


def active_records(records):
    from ..work.context_projection import eligible_status
    from ..work.knowledge import effective_lifecycle_statuses, effective_statuses
    lifecycle = effective_lifecycle_statuses(records)
    statuses = effective_statuses(records)
    return {r["id"]: r for r in records if lifecycle[r["id"]] == "active"
            and eligible_status(r, statuses[r["id"]])}


def compare_knowledge(root, provider, queries, prefix, *, preview=False, cached=False):
    from ..work.context_projection import ContextProjectionError, prepare_context
    from ..work.knowledge import KnowledgeError
    from ..work.knowledge_inventory import project_records

    if not 1 <= len(queries) <= 32 or any(not q.strip() or len(q) > 512 for q in queries):
        raise ValueError("use 1..32 nonempty queries up to 512 characters each")
    try:
        records = project_records(root)
        active = active_records(records)
        if not 1 <= len(active) <= 256:
            raise ValueError("comparison requires 1..256 eligible knowledge records")
        doc, query = _prefixes(prefix)
        texts = [] if cached else [doc + _excerpt(r) for r in active.values()]
        texts += [query + q for q in queries]
        report = dict(format="agent-devtools-knowledge-comparison", formatVersion=1,
                      model=provider["models"]["embed"], prefix=prefix, records=len(active), preview=preview)
        if preview:
            return dict(report, inputs=texts)
        lexical = []
        for q in queries:
            projection = prepare_context(root, task=q, stage="start", preview=True, budget=1400)
            lexical.append([r["id"] for r in projection["knowledge"]][:5])
        if project_records(root) != records:
            raise ValueError("knowledge changed during comparison")
    except (KnowledgeError, ContextProjectionError) as exc:
        raise ValueError("cannot prepare knowledge comparison, validate the inventory") from exc
    if cached:
        vectors = cached_vectors(root, provider, prefix, active, texts)
    else:
        vectors = _vectors(provider, texts)
    results = []
    for q, matches, v in zip(queries, lexical, vectors[len(active):]):
        scores = {key: math.fsum(a * b for a, b in zip(v, rule)) for key, rule in zip(active, vectors)}
        nearest = sorted(scores, key=scores.get, reverse=True)[:5]
        results.append(dict(query=q, lexical=matches, vector=nearest,
                            cosine=[round(scores[key], 5) for key in nearest], hybrid=_fusion(matches, nearest)))
    return dict(report, dimensions=len(vectors[0]), results=results)


def cached_vectors(root, provider, prefix, active, texts):
    from .embedding_cache import lookup
    import sqlite3
    try:
        stored = lookup(root, provider, prefix, active.values())
    except sqlite3.Error as exc:
        raise ValueError("cannot read embedding cache") from exc
    if len(stored) != len(active):
        raise ValueError("incomplete cache, run inference refresh")
    vectors = list(stored.values()) + _vectors(provider, texts)
    if len(set(map(len, vectors))) != 1:
        raise ValueError("incompatible vector dimensions")
    return vectors
