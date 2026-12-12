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
from pathlib import Path
import re
import unicodedata
from typing import Any, Iterable

from .hashing import stable_fingerprint

# Version these rules independently of the schema. Project overlays are deltas.
RULE_VERSION = 1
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
_COMPOUND = re.compile(r"[\w]+(?:[.:-]+[\w]+)+", re.UNICODE)
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_RU = re.compile(r"[а-яё]+\Z")
_EN = re.compile(r"[a-z]+\Z")
_LANG = re.compile(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})*\Z")
# Deliberately conservative stemming, not a lemmatizer. Keep a substantial stem.
_RU_ENDINGS = tuple(sorted(set("иями ями ами иях иям ого ему ому его ыми ими ых их ую юю ая яя ое ее ые ов ев ам ям ах ях ом ем ы и а я у ю е о й".split()), key=lambda x: (-len(x), x)))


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

    def terms(self, text: str) -> dict[str, set[str]]:
        text = unicodedata.normalize("NFC", text)
        words = _WORD.findall(text)
        phrase_words = [part for word in words for part in _CAMEL.split(word)] if self.identifiers else words
        if self.identifiers:
            words = [part for word in words for part in _CAMEL.split(word)] + words
            # Preserve exact compound identifiers alongside their components.
            words += _COMPOUND.findall(text)
            words += [word for word in re.findall(r"\w+", text) if "_" in word]
        result: dict[str, set[str]] = {}
        for raw in words:
            word = fold(raw)
            if "ru" in self.packs and _RU.fullmatch(word):
                word = word.replace("ё", "е")
            if len(word) < 2 and word not in self.protected:
                continue
            key = self.normalize(word)
            if word not in self.protected and key not in self.protected and (word in self.stop or key in self.stop):
                continue
            result.setdefault(key, set()).add(word)
        # Explicit lexical equivalences are only ranking evidence. They never
        # map to a component, scope, requirement or permission.
        if self.aliases:
            normalized = tuple(self.normalize(word) for word in phrase_words)
            for i, first in enumerate(normalized):
                for phrase, group in self.aliases_by_first.get(first, ()):
                    if normalized[i:i + len(phrase)] == phrase:
                        result.setdefault(_ALIAS_PREFIX + group, set()).add(
                            " ".join(fold(w) for w in phrase_words[i:i + len(phrase)]))
        return result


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
                words = [part for word in words for part in _CAMEL.split(word)]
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
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or "languageProfile" not in raw:
            return None, None
        return parse_profile(raw["languageProfile"]), None
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        return None, str(exc)


def record_text(record: dict) -> str:
    return " ".join([str(record.get("subject") or ""), str(record.get("statement") or ""),
                     *map(str, record.get("anchors", [])), *map(str, record.get("scope", []))])


@dataclass(frozen=True)
class Match:
    terms: tuple[str, ...]
    weight: float
    exact: int

    @property
    def meaningful(self) -> bool:
        return bool(self.terms) and self.weight >= 0.8

    @property
    def declared_alias(self) -> bool:
        return any(term.startswith(_ALIAS_PREFIX) for term in self.terms)


class LexicalCorpus:
    def __init__(self, profile: LanguageProfile, query: str, records: Iterable[dict]):
        self.profile = profile
        self.query = profile.terms(query)
        self.documents = {r["id"]: {key: values for key, values in profile.terms(record_text(r)).items()
                                    if key in self.query} if self.query else {} for r in records}
        self.df = Counter(key for terms in self.documents.values() for key in terms if key in self.query)
        self.count = len(self.documents)

    def weight(self, term: str) -> float:
        # Absolute cap prevents rare terms and manual weights dominating the
        # separate structural priority; no hard exclusion based on frequency.
        df = self.df.get(term, 0)
        base = min(2.0, math.log1p((self.count - df + .5)/(df + .5))) if self.profile.corpus_weighting else 1.0
        # Small corpora cannot reliably distinguish ubiquitous domain terms.
        if self.count < 5 and self.profile.corpus_weighting:
            base = max(1.1, base)
        return min(4.0, base * self.profile.weights.get(term, 1.0))

    def match_terms(self, terms: dict[str, set[str]]) -> Match:
        overlap = [key for key in self.query.keys() & terms.keys() if self.weight(key) > 0]
        exact = {key for key in overlap if self.query[key] & terms[key]}
        weighted = {key: self.weight(key) * (1 if key in exact else .75) for key in overlap}
        ordered = tuple(sorted(overlap, key=lambda key: (-weighted[key], key)))
        return Match(ordered, sum(weighted.values()), len(exact))

    def match(self, text: str) -> Match:
        return self.match_terms(self.profile.terms(text))

    def record(self, record: dict) -> Match:
        return self.match_terms(self.documents.get(record['id'], {}))

    def display_terms(self, match: Match) -> list[str]:
        return [key[1:] if key.startswith(_ALIAS_PREFIX) else sorted(self.query[key])[0] for key in match.terms]

    def diagnostics(self) -> dict:
        return {"mode": "project-profile", "primary": self.profile.primary,
                "languages": list(self.profile.languages), "packs": list(self.profile.packs),
                "fingerprint": self.profile.fingerprint, "ruleVersion": RULE_VERSION,
                "corpusRecords": self.count, "queryTerms": len(self.query),
                "lexicalAliasGroups": len(set((self.profile.aliases or {}).values())),
                "lowDiscriminationTerms": [sorted(self.query[key])[0] for key in sorted(self.query, key=lambda k: (self.weight(k), k))
                    if self.count >= 5 and self.df.get(key, 0) / self.count >= .5][:8]}
