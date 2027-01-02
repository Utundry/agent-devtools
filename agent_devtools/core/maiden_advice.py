"""Validate model proposals against the exact, bounded source inputs."""
import json


def fragments(excerpts):
    """Cover every source character. IDs are local to this immutable pair."""
    result = []
    for side, text in zip(("A", "B"), excerpts):
        rows = []
        start = 0
        while start < len(text):
            end = min(start+160, len(text))
            if end < len(text):
                split = text.rfind(" ", start+80, end)
                if split >= 0:
                    end = split+1
            rows.append(dict(id=f"{side}{len(rows)+1}", text=text[start:end], start=start, end=end))
            start = end
        result.append(rows)
    return result


def resolve(value, excerpts):
    """Resolve only a selected ID on its required source side."""
    rows = fragments(excerpts)
    quotes = []
    for field, choices in zip(("fragmentA", "fragmentB"), rows):
        selected = next((r for r in choices if r["id"] == value.get(field)), None)
        if selected is None:
            raise ValueError(f"invalid verdict: {field}.unknown-id")
        quotes.append(selected["text"])
    result = {k:v for k,v in value.items() if k not in ("fragmentA", "fragmentB")}
    result["quotes"] = quotes
    result["fragmentIds"] = [value["fragmentA"], value["fragmentB"]]
    return result


def validate(value, excerpts):
    for field in ("problem", "action"):
        text = value.get(field)
        if not isinstance(text, str):
            raise ValueError(f"invalid verdict: {field}.type")
        if len(text) > 240:
            raise ValueError(f"invalid verdict: {field}.too-long")
        if text and not text.isprintable():
            raise ValueError(f"invalid verdict: {field}.control-character")
        if value["verdict"] not in ("distinct", "uncertain") and not text.strip():
            raise ValueError(f"invalid verdict: {field}.empty")
    quotes = value.get("quotes")
    if not isinstance(quotes, list) or len(quotes) != 2 or len(excerpts) != 2:
        raise ValueError("invalid verdict: quotes.count")
    for index, (quote, text) in enumerate(zip(quotes, excerpts)):
        if not isinstance(quote, str) or not quote.strip():
            raise ValueError(f"invalid verdict: quote[{index}].empty")
        if len(quote) > 240:
            raise ValueError(f"invalid verdict: quote[{index}].too-long")
        if quote not in text:
            raise ValueError(f"invalid verdict: quote[{index}].not-in-source")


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
