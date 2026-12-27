"""Opt-in project lexical policy. No changes to canonical identities or scopes.

The corpus is derived once per durable-knowledge projection. Frequencies are
record frequencies, not occurrences, and only lifecycle-eligible records count.
No external NLP or translation, no persistent dictionary of inferred meanings.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import cached_property
import json
import math
from agent_devtools.core.config_view import config_text
from pathlib import Path
import re
import unicodedata
from typing import Any, Iterable

from .hashing import stable_fingerprint

# Version these rules independently of the schema. Project overlays are deltas.
RULE_VERSION = 3
MAX_TERMS = 512
_ALIAS_PREFIX = "@alias:"
_PACKS = {
    "en": frozenset("""a an the and or of to in on at for from by with as is are be was were
    this that these those it its not we you our your implement implemented implementing
    make create add change need task project""".split()),
    "ru": frozenset("""на в во с со к ко по за из от до для при о об и или но а не ни
    это этот эта эти того что как так чтобы который которые уже еще ещё
    реализовать реализуем реализация сделать добавить изменить исправить
    обновить необходимо нужно задача проект без всех все всю весь вся любой
    каждого каждый если только также""".split()),
}
LEGACY_STOP = frozenset().union(*_PACKS.values())
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_ATOM = re.compile(r"[\w]+(?:[.:-]+[\w]+)*", re.UNICODE)
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_RU = re.compile(r"[а-яё]+\Z")
_EN = re.compile(r"[a-z]+\Z")
_LANG = re.compile(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})*\Z")
# Deliberately conservative stemming, not a lemmatizer. Keep a substantial stem.
_RU_ENDINGS = tuple(sorted(set("иями ями ами иях иям ого ему ому его ыми ими ых их ую юю ая яя ое ее ые ов ев ам ям ах ях ом ем ы и а я у ю е о й".split()), key=lambda x: (-len(x), x)))


# Preserve short branded/format tokens such as WebP and IPv6. Their apparent
# camel-case fragment is not independent evidence about a web or IP domain.
def _identifier_parts(word: str) -> list[str]:
    parts = _CAMEL.split(word)
    if len(parts) == 2 and (len(parts[-1]) == 1 or (len(word) <= 5 and len(parts[0]) == 1)):
        return [word]
    return parts


@dataclass(frozen=True)
class Feature:
    key: str
    form: str
    start: int
    end: int
    channel: str = "literal"
    identifier: bool = False


@dataclass(frozen=True)
class MatchEvidence:
    key: str
    query: Feature
    record: Feature
    channel: str
    weight: float

    @property
    def priority(self) -> int:
        return {"identifier": 4, "alias": 3, "exact": 2, "morphology": 1,
                "component": 0}[self.channel]


class LexicalProfileError(ValueError):
    pass


def fold(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _string_list(raw: Any, name: str, *, limit: int = MAX_TERMS) -> tuple[str, ...]:
    if not isinstance(raw, list) or len(raw) > limit or any(
            not isinstance(v, str) or not v.strip() or len(v) > 128 for v in raw):
        raise LexicalProfileError(f"{name} must be a bounded array of non-empty strings")
    return tuple(raw)


def _fields(raw: Any, allowed: set[str], name: str) -> dict:
    if not isinstance(raw, dict) or set(raw) - allowed:
        raise LexicalProfileError(f"invalid {name} fields")
    return raw


@dataclass(frozen=True)
class LanguageProfile:
    primary: str
    languages: tuple[str, ...]
    stop: frozenset[str]
    protected: frozenset[str]
    weights: dict[str, float]
    morphology: str
    corpus_weighting: bool
    identifiers: bool
    fingerprint: str
    aliases: dict[tuple[str, ...], str] | None = None

    @cached_property
    def packs(self) -> tuple[str, ...]:
        return tuple(sorted({lang.split('-')[0] for lang in self.languages if lang.split('-')[0] in _PACKS}))

    def normalize(self, token: str) -> str:
        word = fold(token)
        if "ru" in self.packs and _RU.fullmatch(word):
            word = word.replace("ё", "е")
            if self.morphology == "light" and word not in self.protected:
                for ending in _RU_ENDINGS:
                    if word.endswith(ending) and len(word) - len(ending) >= 4:
                        return word[:-len(ending)]
        if "en" in self.packs and self.morphology == "light" and _EN.fullmatch(word) and word not in self.protected:
            if word.endswith("ies") and len(word) >= 6:
                return word[:-3] + "y"
            if word.endswith(("ches", "shes", "xes", "sses")) and len(word) >= 6:
                return word[:-2]
            if word.endswith("s") and len(word) >= 5 and not word.endswith(("ss", "us", "is")):
                return word[:-1]
        return word

    def phrase(self, text: str) -> tuple[str, ...]:
        # Do not drop stop words or reorder phrases for scope aliases.
        return tuple(self.normalize(word) for word in _WORD.findall(fold(text)))

    @cached_property
    def aliases_by_first(self) -> dict[str, list[tuple[tuple[str, ...], str]]]:
        by_first: dict[str, list[tuple[tuple[str, ...], str]]] = {}
        for phrase, group in (self.aliases or {}).items():
            by_first.setdefault(phrase[0], []).append((phrase, group))
        return by_first

    def features(self, text: str, *, origin_offset: int = 0) -> dict[str, list[Feature]]:
        """Keep the source span of every feature. A token and its expansions
        are alternatives, not several independent pieces of evidence.
        """
        text = unicodedata.normalize("NFC", text)
        atoms = (_ATOM if self.identifiers else _WORD).findall(text)
        result: dict[str, list[Feature]] = {}
        phrase_words: list[tuple[str, int]] = []

        def add(raw: str, start: int, end: int, *, channel: str = "literal",
                identifier: bool = False, alias: str | None = None):
            word = fold(raw)
            if "ru" in self.packs and _RU.fullmatch(word):
                word = word.replace("ё", "е")
            key = _ALIAS_PREFIX + alias if alias is not None else self.normalize(word)
            if alias is None:
                if len(word) < 2 and word not in self.protected:
                    return
                if (word not in self.protected and key not in self.protected
                        and (word in self.stop or key in self.stop)):
                    return
            item = Feature(key, word, start, end, channel, identifier)
            bucket = result.setdefault(key, [])
            # Bound repeated occurrences while retaining different literal
            # forms/channels. Limits affect only heuristic lexical matching.
            if sum(f.form == word and f.channel == channel for f in bucket) < 8:
                bucket.append(item)

        for i, raw in enumerate(atoms, origin_offset):
            words = _WORD.findall(raw)
            parts = [part for word in words for part in _identifier_parts(word)] if self.identifiers else words
            compound = self.identifiers and (len(parts) > 1 or len(words) > 1 or "_" in raw)
            # Even an unsplit mixed-case technical atom (WebP) can match
            # exactly; that does not make its potential fragments admissible.
            technical = self.identifiers and (compound or len(_CAMEL.split(raw)) > 1)
            add(raw, i, i + 1, identifier=bool(technical))
            if compound:
                for part in parts:
                    add(part, i, i + 1, channel="component")
            phrase_words.extend((word, i) for word in parts)
        if self.aliases:
            normalized = tuple(self.normalize(word) for word, _ in phrase_words)
            for i, first in enumerate(normalized):
                for phrase, group in self.aliases_by_first.get(first, ()):
                    end = i + len(phrase)
                    if normalized[i:end] == phrase:
                        # Complete declared phrase, including its original
                        # token span; components cannot count again.
                        add(" ".join(w for w, _ in phrase_words[i:end]),
                            phrase_words[i][1], phrase_words[end - 1][1] + 1,
                            channel="alias", alias=group)
        return result

    def terms(self, text: str) -> dict[str, set[str]]:
        return {key: {f.form for f in features} for key, features in self.features(text).items()}


def parse_profile(raw: Any) -> LanguageProfile:
    raw = _fields(raw, {"version", "primary", "languages", "lexicalAnalysis", "overrides"}, "languageProfile")
    if type(raw.get("version", 1)) is not int or raw.get("version", 1) != 1:
        raise LexicalProfileError("languageProfile version must be 1")
    languages = tuple(dict.fromkeys(_string_list(raw.get("languages", []), "languages", limit=16)))
    primary = raw.get("primary")
    if not languages or any(not _LANG.fullmatch(lang) for lang in languages) or primary not in languages:
        raise LexicalProfileError("primary must belong to explicitly declared lowercase language tags")
    analysis = _fields(raw.get("lexicalAnalysis", {}), {"morphology", "corpusWeighting", "identifierTokenization"}, "lexicalAnalysis")
    morphology = analysis.get("morphology", "light")
    corpus_weighting = analysis.get("corpusWeighting", True)
    identifiers = analysis.get("identifierTokenization", True)
    if morphology not in ("light", "none") or type(corpus_weighting) is not bool or type(identifiers) is not bool:
        raise LexicalProfileError("invalid lexicalAnalysis options")
    overrides = _fields(raw.get("overrides", {}), {"stopWords", "protectedTerms", "termWeights", "lexicalAliases"}, "languageProfile.overrides")
    stop_delta = _fields(overrides.get("stopWords", {}), {"add", "remove"}, "stopWords")
    packs = {tag.split('-')[0] for tag in languages}
    def key(word: str) -> str:
        word = fold(word)
        return word.replace("ё", "е") if "ru" in packs and _RU.fullmatch(word) else word
    def single_terms(raw: Any, name: str) -> tuple[str, ...]:
        values = _string_list(raw, name)
        if any(not re.fullmatch(r"[\w.:-]+", word) for word in values):
            raise LexicalProfileError(f"{name} requires single terms; use queryAliases for phrases")
        return values
    protected = frozenset(key(word) for word in single_terms(overrides.get("protectedTerms", []), "protectedTerms"))
    profile = LanguageProfile(primary, languages, frozenset(), protected, {}, morphology,
                              corpus_weighting, identifiers, "")
    def keys(words: Iterable[str]) -> set[str]:
        return {value for word in words for value in (key(word), profile.normalize(key(word)))}
    stop = keys(word for pack in packs for word in _PACKS.get(pack, ()))
    added = keys(single_terms(stop_delta.get("add", []), "stopWords.add"))
    removed = keys(single_terms(stop_delta.get("remove", []), "stopWords.remove"))
    if added & removed:
        raise LexicalProfileError("conflicting normalized stopWords.add/remove")
    weights = overrides.get("termWeights", {})
    if not isinstance(weights, dict) or len(weights) > MAX_TERMS:
        raise LexicalProfileError("termWeights must be a bounded object")
    normalized_weights: dict[str, float] = {}
    for term, weight in weights.items():
        if (not isinstance(term, str) or not term.strip() or len(term) > 128 or
                not re.fullmatch(r"[\w.:-]+", term) or type(weight) not in (int, float) or not 0 <= weight <= 4):
            raise LexicalProfileError("termWeights require single terms and finite weights from 0 to 4")
        normalized = profile.normalize(key(term))
        if normalized in normalized_weights and normalized_weights[normalized] != weight:
            raise LexicalProfileError("conflicting normalized termWeights")
        normalized_weights[normalized] = float(weight)
    raw_aliases = overrides.get("lexicalAliases", {})
    if not isinstance(raw_aliases, dict) or len(raw_aliases) > 128:
        raise LexicalProfileError("lexicalAliases must be a bounded object")
    aliases: dict[tuple[str, ...], str] = {}
    for group, values in raw_aliases.items():
        if not isinstance(group, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", group):
            raise LexicalProfileError("invalid lexicalAliases group label")
        phrases = _string_list(values, "lexicalAliases phrases", limit=16)
        if len(phrases) < 2:
            raise LexicalProfileError("lexical alias groups require at least two explicit phrases")
        for phrase in phrases:
            words = _WORD.findall(phrase)
            if identifiers:
                words = [part for word in words for part in _identifier_parts(word)]
            normalized_phrase = tuple(profile.normalize(word) for word in words)
            if not normalized_phrase or len(normalized_phrase) > 8:
                raise LexicalProfileError("lexical alias phrase must have 1–8 normalized words")
            if normalized_phrase in aliases and aliases[normalized_phrase] != group:
                raise LexicalProfileError("conflicting normalized lexical alias groups")
            aliases[normalized_phrase] = group
    # Protected terms override language and project stop lists, without
    # overriding explicit applicability or altering the canonical text.
    effective_stop = frozenset((stop | added) - removed - protected)
    digest = stable_fingerprint({"rules": RULE_VERSION, "primary": primary, "languages": languages,
                                 "stop": sorted(effective_stop), "protected": sorted(protected),
                                 "weights": normalized_weights, "morphology": morphology,
                                 "corpusWeighting": corpus_weighting, "identifierTokenization": identifiers,
                                 "lexicalAliases": sorted((list(phrase), group) for phrase, group in aliases.items())})
    return LanguageProfile(primary, languages, effective_stop, protected, normalized_weights,
                           morphology, corpus_weighting, identifiers, digest, aliases)


def load_profile(root: Path) -> tuple[LanguageProfile | None, str | None]:
    path = root / "agent-tools.json"
    if not path.is_file():
        return None, None
    try:
        raw = json.loads(config_text(path, encoding="utf-8"))
        if not isinstance(raw, dict) or "languageProfile" not in raw:
            return None, None
        return parse_profile(raw["languageProfile"]), None
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        return None, str(exc)


def _record_fields(record: dict) -> list[str]:
    return [str(record.get("subject") or ""), str(record.get("statement") or ""),
            *map(str, record.get("anchors", [])), *map(str, record.get("scope", []))]


def record_text(record: dict) -> str:
    return " ".join(_record_fields(record))


def _record_features(profile: LanguageProfile, record: dict, query_keys) -> dict[str, list[Feature]]:
    # Separate fields: an alias or adjacent morphology phrase cannot be
    # manufactured across the boundary between subject, statement and scope.
    result: dict[str, list[Feature]] = {}
    offset = 0
    for field in _record_fields(record):
        features = profile.features(field, origin_offset=offset)
        for key in features.keys() & query_keys:
            result.setdefault(key, []).extend(features[key])
        offset = max((f.end for values in features.values() for f in values), default=offset) + 1
    return result


@dataclass(frozen=True)
class Match:
    terms: tuple[str, ...]
    weight: float
    exact: int
    evidence: tuple[MatchEvidence, ...] = ()
    admission: str = "rejected"
    admission_reason: str = "insufficient-independent-evidence"

    @property
    def meaningful(self) -> bool:
        return self.admission != "rejected"

    @property
    def declared_alias(self) -> bool:
        return any(e.channel == "alias" for e in self.evidence)

    @property
    def score(self) -> float:
        # Smooth saturation rather than a hard ceiling producing large ties.
        return round(60 * self.weight / (self.weight + 4), 3)

    def explain(self) -> dict:
        counts = Counter(e.channel for e in self.evidence)
        return {"admission": self.admission, "reason": self.admission_reason,
                "independentMatches": len(self.evidence), "channels": dict(sorted(counts.items())),
                "weight": round(self.weight, 3), "rankScore": self.score,
                "examples": [{"channel": e.channel, "query": e.query.form[:48],
                              "record": e.record.form[:48], "weight": round(e.weight, 3),
                              "querySpan": [e.query.start, e.query.end],
                              "recordSpan": [e.record.start, e.record.end]}
                             for e in self.evidence[:3]]}


def _span(feature: Feature) -> set[int]:
    return set(range(feature.start, feature.end))


def _admit(evidence: list[MatchEvidence]) -> tuple[str, str]:
    """No type/stage/confidence or source-task-goal bonus participates here.

    Weak morphology and split identifiers are not sufficient independently.
    IDF is only a lexical estimate, never a semantic applicability decision.
    """
    if any(e.channel == "alias" and e.weight >= .8 for e in evidence):
        return "primary", "declared-phrase-alias"
    if any(e.channel == "identifier" and e.weight > 0 for e in evidence):
        return "primary", "complete-identifier"
    direct = [e for e in evidence if e.channel in {"exact", "morphology", "identifier"}]
    distinctive = [e for e in direct if e.weight >= .35]
    weight = sum(e.weight for e in distinctive)
    exact = [e for e in distinctive if e.channel != "morphology"]
    if len(distinctive) >= 2 and exact and weight >= 1.5 and max(e.weight for e in distinctive) >= .7:
        return "primary", "independent-literal-corroboration"
    if len(distinctive) >= 2 and weight >= 1.2 and any(
            a.query.end == b.query.start and a.record.end == b.record.start
            and a.channel == b.channel == "morphology"
            for a in distinctive for b in distinctive):
        return "primary", "corroborated-morphological-phrase"
    if len(distinctive) >= 2 and weight >= 1.0:
        return "related", "limited-independent-evidence"
    return "rejected", "insufficient-independent-evidence"


class LexicalCorpus:
    def __init__(self, profile: LanguageProfile, query: str, records: Iterable[dict]):
        self.profile = profile
        self.query_features = profile.features(query)
        self.query = {key: {f.form for f in values} for key, values in self.query_features.items()}
        self.documents = {r["id"]: _record_features(profile, r, self.query.keys()) if self.query else {}
                          for r in records}
        self.df = Counter(key for terms in self.documents.values() for key in terms if key in self.query)
        self.count = len(self.documents)
        self._matches: dict[str, Match] = {}

    def weight(self, term: str) -> float:
        # Cap rarity, but do not hard-cap the sum of independent matches.
        df = self.df.get(term, 0)
        base = min(2.0, math.log1p((self.count - df + .5)/(df + .5))) if self.profile.corpus_weighting else 1.0
        if self.count < 5 and self.profile.corpus_weighting:
            base = max(1.1, base)
        if term in self.profile.protected:
            base = max(1.0, base)
        return min(4.0, base * self.profile.weights.get(term, 1.0))

    def _match(self, terms: dict[str, list[Feature]]) -> Match:
        options: dict[str, list[MatchEvidence]] = {}
        for key in sorted(self.query_features.keys() & terms.keys()):
            base = self.weight(key)
            if base <= 0:
                continue
            pairs = []
            for q in self.query_features[key]:
                for r in terms[key]:
                    if q.channel == r.channel == "alias":
                        # A ubiquitous alias must not consume the span of a
                        # stronger literal/identifier match.
                        if base < .8:
                            continue
                        channel, weight = "alias", base
                    elif "component" in (q.channel, r.channel):
                        channel, weight = "component", base * .25
                    elif q.form == r.form:
                        channel, weight = ("identifier" if q.identifier and r.identifier else "exact"), base
                    else:
                        channel, weight = "morphology", base * .55
                    pairs.append(MatchEvidence(key, q, r, channel, weight))
            if pairs:
                options[key] = sorted(pairs, key=lambda e: (-e.priority, -e.weight, e.query.start, e.record.start))
        # Count a normalized key at most once and consume both source spans.
        # Prefer declared aliases and exact terms to weaker expansions.
        ordered = sorted(options, key=lambda k: (-options[k][0].priority, -options[k][0].weight, k))
        used_query: set[int] = set()
        used_record: set[int] = set()
        consumed_keys: set[str] = set()

        def keys_by_origin(features: dict[str, list[Feature]]) -> dict[int, set[str]]:
            result: dict[int, set[str]] = {}
            for key, values in features.items():
                for feature in values:
                    for i in _span(feature):
                        result.setdefault(i, set()).add(key)
            return result

        query_origins = keys_by_origin(self.query_features)
        record_origins = keys_by_origin(terms)
        evidence = []
        for key in ordered:
            if key in consumed_keys:
                continue
            for e in options[key]:
                qspan, rspan = _span(e.query), _span(e.record)
                if not (used_query & qspan or used_record & rspan):
                    evidence.append(e)
                    used_query.update(qspan)
                    used_record.update(rspan)
                    # If the same phrase/identifier is repeated, its weaker
                    # expansions are still not additional independent clues.
                    if e.channel in {"alias", "identifier"}:
                        for i in qspan:
                            consumed_keys.update(query_origins.get(i, ()))
                        for i in rspan:
                            consumed_keys.update(record_origins.get(i, ()))
                    break
        admission, reason = _admit(evidence)
        # Split components can corroborate an already meaningful match, but
        # their cumulative score cannot dominate independently matched words.
        core = sum(e.weight for e in evidence if e.channel != "component")
        components = min(1.0, sum(e.weight for e in evidence if e.channel == "component"))
        return Match(tuple(e.key for e in evidence), core + components,
                     sum(e.channel in {"exact", "identifier"} for e in evidence),
                     tuple(evidence), admission, reason)

    def match_terms(self, terms: dict[str, set[str]]) -> Match:
        """Compatibility for callers supplying already-tokenized terms.

        Such terms lack source spans and cannot establish independence. Use
        match(text) or record(record) for admission decisions.
        """
        overlap = tuple(sorted(k for k in self.query.keys() & terms.keys() if self.weight(k) > 0))
        return Match(overlap, sum(self.weight(k) for k in overlap),
                     sum(bool(self.query[k] & terms[k]) for k in overlap),
                     admission_reason="source-spans-unavailable")

    def match(self, text: str) -> Match:
        return self._match(self.profile.features(text))

    def record(self, record: dict) -> Match:
        ident = record['id']
        if ident not in self._matches:
            self._matches[ident] = self._match(self.documents.get(ident, {}))
        return self._matches[ident]

    def display_terms(self, match: Match) -> list[str]:
        return [key[1:] if key.startswith(_ALIAS_PREFIX) else sorted(self.query[key])[0] for key in match.terms]

    def diagnostics(self) -> dict:
        counts = Counter(m.admission for m in self._matches.values())
        return {"mode": "project-profile", "primary": self.profile.primary,
                "languages": list(self.profile.languages), "packs": list(self.profile.packs),
                "fingerprint": self.profile.fingerprint, "ruleVersion": RULE_VERSION,
                "corpusRecords": self.count, "queryTerms": len(self.query),
                "lexicalAliasGroups": len(set((self.profile.aliases or {}).values())),
                "lexicalAdmissionCounts": {k: counts[k] for k in ("primary", "related", "rejected")},
                "lowDiscriminationTerms": [sorted(self.query[key])[0] for key in sorted(self.query, key=lambda k: (self.weight(k), k))
                    if self.count >= 5 and self.df.get(key, 0) / self.count >= .5][:8]}
