"""Validate model proposals against the exact, bounded source inputs."""
import json


def validate(value, excerpts):
    for field in ("problem", "action"):
        text = value.get(field)
        if not isinstance(text, str) or len(text) > 240 or (text and not text.isprintable()):
            raise ValueError("invalid verdict")
        if value["verdict"] not in ("distinct", "uncertain") and not text.strip():
            raise ValueError("invalid verdict")
    quotes = value.get("quotes")
    if (not isinstance(quotes, list) or len(quotes) != 2 or len(excerpts) != 2
            or any(not isinstance(q, str) or not q.strip() or len(q) > 240 or q not in text
                   for q, text in zip(quotes, excerpts))):
        raise ValueError("invalid verdict")


def projection(raw, ids, excerpts):
    boundary = {"basis": "knowledge-excerpts-only", "codeVerified": False,
                "requires": ["read-full-rules", "check-code-if-behavior-is-claimed"]}
    if raw is None:
        return dict(format="legacy", verification=boundary)
    try:
        value = json.loads(raw)
        validate(value, excerpts)
    except (ValueError, KeyError, TypeError):
        return dict(format="invalid", verification=boundary)
    evidence = []
    for ident, text, quote in zip(ids, excerpts, value["quotes"]):
        start = text.index(quote)
        evidence.append(dict(record=ident, excerpt=text[start:start+len(quote)],
                             start=start, end=start+len(quote), source="analyzed-excerpt"))
    return dict(format="actionable-v1", untrustedProblem=value["problem"],
                untrustedAction=value["action"], evidence=evidence, verification=boundary)
