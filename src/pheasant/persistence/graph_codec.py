from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable, Iterator, MutableMapping
from typing import Any

logger = logging.getLogger(__name__)

PROMOTED_NODE_KEYS = ("type", "label", "source_id", "relative_path", "artifact_id")

PROMOTED_EDGE_KEYS = ("type", "source_id")

EDGE_KEY = ("source", "target", "type", "seq")

BATCH = 1_000

PAIR_GROUP_BATCH = 100

PAIR_TARGET_BATCH = 400

DIGEST_HEX = 32

_ZERO_FOLD = "0" * DIGEST_HEX


def _canonical(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _digest(*parts: str) -> str:
    hasher = hashlib.sha256()
    for part in parts:
        hasher.update(part.encode("utf-8"))
        hasher.update(b"\x00")
    return hasher.hexdigest()[:DIGEST_HEX]


def fold(current: str, *digests: str) -> str:
    value = int(current or _ZERO_FOLD, 16)
    for item in digests:
        value ^= int(item, 16)
    return format(value, f"0{DIGEST_HEX}x")


def node_row(kb_id: str, node_id: str, attrs: dict[str, Any]) -> tuple:
    rest = {key: value for key, value in attrs.items() if key not in PROMOTED_NODE_KEYS}
    encoded = _canonical(rest)
    promoted = [_text(attrs.get(key)) for key in PROMOTED_NODE_KEYS]
    digest = _digest(node_id, *[value or "" for value in promoted], encoded)
    return (kb_id, node_id, *promoted, encoded, digest)


class _LazyAttrs(MutableMapping):
    __slots__ = ("_promoted", "_encoded", "_parsed")

    def __init__(self, promoted: dict[str, Any], encoded: str | None) -> None:
        self._promoted = promoted
        self._encoded = encoded
        self._parsed: dict[str, Any] | None = None

    def _materialize(self) -> dict[str, Any]:
        if self._parsed is None:
            merged = dict(json.loads(self._encoded or "{}"))
            merged.update(self._promoted)
            self._parsed = merged
        return self._parsed

    def __getitem__(self, key: str) -> Any:
        if self._parsed is None and key in self._promoted:
            return self._promoted[key]
        return self._materialize()[key]

    def get(self, key: str, default: Any = None) -> Any:
        if self._parsed is None and key in self._promoted:
            return self._promoted[key]
        return self._materialize().get(key, default)

    def __setitem__(self, key: str, value: Any) -> None:
        self._materialize()[key] = value

    def __delitem__(self, key: str) -> None:
        del self._materialize()[key]

    def __iter__(self):
        return iter(self._materialize())

    def __len__(self) -> int:
        return len(self._materialize())

    def __repr__(self) -> str:
        return repr(self._materialize())


def node_attrs(row: Any) -> Any:
    promoted = {key: row[key] for key in PROMOTED_NODE_KEYS if row[key] is not None}
    return _LazyAttrs(promoted, row["attrs"])


def node_attrs_dict(row: Any) -> dict[str, Any]:
    merged: dict[str, Any] = json.loads(row["attrs"] or "{}")
    for key in PROMOTED_NODE_KEYS:
        value = row[key]
        if value is not None:
            merged[key] = value
    return merged


def edge_row(kb_id: str, source: str, target: str, seq: int, attrs: dict[str, Any]) -> tuple:
    rest = {key: value for key, value in attrs.items() if key not in PROMOTED_EDGE_KEYS}
    encoded = _canonical(rest)
    edge_type = _text(attrs.get("type")) or "related"
    source_id = _text(attrs.get("source_id"))
    digest = _digest(source, target, edge_type, str(seq), source_id or "", encoded)
    return (kb_id, source, target, edge_type, int(seq), source_id, encoded, digest)


def edge_attrs(row: Any) -> Any:
    promoted = {"type": row["type"]}
    if row["source_id"] is not None:
        promoted["source_id"] = row["source_id"]
    return _LazyAttrs(promoted, row["attrs"])


def edge_attrs_dict(row: Any) -> dict[str, Any]:
    merged: dict[str, Any] = json.loads(row["attrs"] or "{}")
    merged["type"] = row["type"]
    source_id = row["source_id"]
    if source_id is not None:
        merged["source_id"] = source_id
    return merged


def _text(value: Any) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


def _batched(items: list, size: int = BATCH) -> Iterator[list]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _pair_clauses(kb_id: str, pairs: Iterable[tuple[str, str]]) -> Iterator[tuple[str, list[Any]]]:
    grouped: dict[str, list[str]] = {}
    for source, target in sorted(pairs):
        grouped.setdefault(source, []).append(target)
    groups: list[tuple[str, list[str]]] = []
    for source, targets in grouped.items():
        for chunk in _batched(targets, PAIR_TARGET_BATCH):
            groups.append((source, chunk))
    for batch in _batched(groups, PAIR_GROUP_BATCH):
        clause = " OR ".join(["(kb_id=? AND source=? AND target = ANY(?))"] * len(batch))
        params: list[Any] = []
        for source, targets in batch:
            params.extend((kb_id, source, targets))
        yield clause, params


def _endpoint_clauses(kb_id: str, node_ids: list[str]) -> Iterator[tuple[str, list[Any]]]:
    for batch in _batched(node_ids, PAIR_GROUP_BATCH):
        placeholders = ",".join("?" for _ in batch)
        clause = (
            f"(kb_id=? AND source IN ({placeholders})) OR (kb_id=? AND target IN ({placeholders}))"
        )
        yield clause, [kb_id, *batch, kb_id, *batch]
