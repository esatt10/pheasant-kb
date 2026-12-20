from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

ABOUT_EDGE = "about"

SUBSUMES_EDGE = "subsumes"

SIGNALS = ("reference", "symbol", "heading", "entity")

CONFIDENCE = {"reference": 1.0, "symbol": 0.8, "heading": 0.7, "entity": 0.5}

DEFAULT_MAX_TARGETS = 3

_IDENTIFIER_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]+)*\b")

_QUOTED_RE = re.compile(r"[\"'`]([^\"'`]{3,120})[\"'`]")


def _looks_like_identifier(word: str) -> bool:
    if len(word) < 3:
        return False
    if "_" in word or "." in word:
        return True
    return bool(re.search(r"[a-z][A-Z]", word))


@dataclass(frozen=True)
class BridgeEdge:
    record_id: str
    artifact_id: str
    target_id: str
    signal: str
    matched: str

    @property
    def confidence(self) -> float:
        return CONFIDENCE.get(self.signal, 0.5)


def candidate_identifiers(text: str, limit: int = 40) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for word in _IDENTIFIER_RE.findall(text or ""):
        if not _looks_like_identifier(word) or word.lower() in seen:
            continue
        seen.add(word.lower())
        out.append(word)
        if len(out) >= limit:
            break
    return out


def candidate_phrases(text: str, limit: int = 12) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for phrase in _QUOTED_RE.findall(text or ""):
        cleaned = phrase.strip()
        if len(cleaned) < 3 or cleaned.lower() in seen:
            continue
        seen.add(cleaned.lower())
        out.append(cleaned)
        if len(out) >= limit:
            break
    return out


_LEADING_ARTICLES = ("the ", "a ", "an ")


def normalize_label(value: str) -> str:
    normalized = " ".join(str(value or "").split()).strip().lower()
    for article in _LEADING_ARTICLES:
        if normalized.startswith(article):
            return normalized[len(article) :]
    return normalized


@dataclass(frozen=True)
class BridgeInputs:
    records: list[dict[str, Any]]
    texts: dict[str, str]
    symbols: dict[str, list[str]]
    headings: dict[str, list[str]]
    entities: dict[str, list[str]]
    referenced: dict[str, list[str]]


def resolve_bridges(
    inputs: BridgeInputs, max_targets: int = DEFAULT_MAX_TARGETS
) -> tuple[list[BridgeEdge], list[str]]:
    edges: list[BridgeEdge] = []
    unbridged: list[str] = []

    for record in sorted(inputs.records, key=lambda r: str(r.get("record_id") or "")):
        record_id = str(record.get("record_id") or "")
        artifact_id = str(record.get("artifact_id") or "")
        if not record_id or not artifact_id:
            continue
        text = inputs.texts.get(artifact_id, "")
        found: list[BridgeEdge] = []

        for signal in SIGNALS:
            matches = _match(signal, artifact_id, text, inputs)
            if not matches:
                continue
            for target_id, matched in matches[:max_targets]:
                found.append(
                    BridgeEdge(
                        record_id=record_id,
                        artifact_id=artifact_id,
                        target_id=target_id,
                        signal=signal,
                        matched=matched,
                    )
                )
            break

        if found:
            edges.extend(found)
        else:
            unbridged.append(record_id)

    return edges, unbridged


def _match(signal: str, artifact_id: str, text: str, inputs: BridgeInputs) -> list[tuple[str, str]]:
    if signal == "reference":
        return [
            (target, "explicit reference")
            for target in sorted(inputs.referenced.get(artifact_id, []))
        ]

    seen: set[str] = set()
    out: list[tuple[str, str]] = []

    if signal == "symbol":
        for word in candidate_identifiers(text):
            for target in inputs.symbols.get(word.lower(), []):
                if target not in seen:
                    seen.add(target)
                    out.append((target, word))
        return out

    lookup = inputs.headings if signal == "heading" else inputs.entities
    candidates = candidate_phrases(text) if signal == "heading" else _entity_candidates(text)
    for phrase in candidates:
        for target in lookup.get(normalize_label(phrase), []):
            if target not in seen:
                seen.add(target)
                out.append((target, phrase))
    return out


def _entity_candidates(text: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for pattern in (
        r"\b[A-Z][A-Za-z0-9]+(?:[A-Z][A-Za-z0-9]+)+\b",
        r"\b[A-Z][a-z]+(?:[ \t]+[A-Z][a-z]+){1,3}\b",
        r"\b[A-Z]{2,}\b",
    ):
        for match in re.findall(pattern, text or ""):
            key = normalize_label(match)
            if key and key not in seen:
                seen.add(key)
                out.append(match)
    return out


def supersedes_edges(records: list[dict[str, Any]]) -> list[tuple[str, str]]:
    by_record = {
        str(record.get("record_id")): str(record.get("artifact_id") or "") for record in records
    }
    out: list[tuple[str, str]] = []
    for record in sorted(records, key=lambda r: str(r.get("record_id") or "")):
        target = record.get("supersedes")
        newer = str(record.get("artifact_id") or "")
        older = by_record.get(str(target or ""))
        if target and newer and older:
            out.append((newer, older))
    return out


def subsumes_edges(records: list[dict[str, Any]]) -> list[tuple[str, str]]:
    by_record = {
        str(record.get("record_id")): str(record.get("artifact_id") or "") for record in records
    }
    out: list[tuple[str, str]] = []
    for record in sorted(records, key=lambda r: str(r.get("record_id") or "")):
        target = record.get("subsumed_by")
        member = str(record.get("artifact_id") or "")
        canonical = by_record.get(str(target or ""))
        if target and member and canonical:
            out.append((canonical, member))
    return out
