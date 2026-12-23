from __future__ import annotations

import json
import logging
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

from pheasant.persistence import cache_key, pack_tables
from pheasant.search.ranking import DEFAULT_RANKING, RankingParameters

logger = logging.getLogger(__name__)

MODELS_ASKED = 3
MATRICES_HELD = 4
_LOCK = threading.Lock()
_EXPORTS: dict[int, str] = {}
_MATRICES: OrderedDict[str, tuple[list[str], Any]] = OrderedDict()
_ASKERS: OrderedDict[str, Any] = OrderedDict()


def place(state: Any, exports: Any) -> None:
    with _LOCK:
        _EXPORTS[cache_key.of(state)] = str(exports)


def owned(state: Any) -> dict[str, dict[str, Any]]:
    return {
        kb: row
        for kb, row in pack_tables.followed(state).items()
        if row["detail"].get("index") == "pack"
        and row["detail"].get("own_model")
        and not row["detail"].get("closed")
    }


def models(state: Any, sources: set[str] | None = None) -> list[tuple[str, list[str]]]:
    groups: dict[str, list[str]] = {}
    for kb, row in sorted(owned(state).items()):
        if sources is None or sources & set(row["detail"].get("sources") or []):
            key = json.dumps(row["detail"]["own_model"], sort_keys=True)
            groups.setdefault(key, []).append(kb)
    return list(groups.items())


def unasked(state: Any, knowledge_bases: list[str]) -> list[str]:
    named = set(knowledge_bases)
    held = owned(state)
    groups: dict[str, list[str]] = {}
    for kb in sorted(named & set(held)):
        key = json.dumps(held[kb]["detail"]["own_model"], sort_keys=True)
        groups.setdefault(key, []).append(kb)
    spare = MODELS_ASKED - (1 if named - set(held) else 0)
    return [kb for group in list(groups.values())[spare:] for kb in group]


def _matrix(folder: Path, space: dict[str, Any]) -> tuple[list[str], Any]:
    import numpy as np

    from pheasant.packs.layers import VectorReader

    data = folder / f"vectors-{int(space.get('layer') or 0)}.f32"
    stat = data.stat()
    key = f"{data}\0{stat.st_mtime_ns}\0{stat.st_size}"
    with _LOCK:
        if key in _MATRICES:
            _MATRICES.move_to_end(key)
            return _MATRICES[key]
    hashes, matrix = VectorReader(folder, space).matrix()
    matrix = np.nan_to_num(matrix)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    matrix = matrix / np.where(norms == 0, 1, norms)
    with _LOCK:
        _MATRICES[key] = (hashes, matrix)
        while len(_MATRICES) > MATRICES_HELD:
            _MATRICES.popitem(last=False)
    return hashes, matrix


def embedder(settings: dict[str, Any]) -> Any:
    from pheasant.config.schema import EmbeddingsSettings
    from pheasant.search.vector_store import build_embedder

    given = {k: v for k, v in settings.items() if v is not None}
    return build_embedder(EmbeddingsSettings(enabled=True, **given))


def _asker(key: str, state: Any) -> Any:
    from pheasant.search.vector_store import VectorSearcher

    held_as = f"{cache_key.of(state)}\0{key}"
    with _LOCK:
        if held_as in _ASKERS:
            return _ASKERS[held_as]
    made = VectorSearcher(embedder(json.loads(key)), None, state)  # type: ignore[arg-type]
    with _LOCK:
        _ASKERS[held_as] = made
        while len(_ASKERS) > 8:
            _ASKERS.popitem(last=False)
    return made


def _hits(
    state: Any,
    key: str,
    knowledge_bases: list[str],
    query: str,
    limit: int,
    fetch: int,
    admitted: Any,
) -> list[dict[str, Any]]:
    import numpy as np

    from pheasant.packs.connector import OPEN_DIR
    from pheasant.search.vector_store import _row_result

    asked = np.asarray(_asker(key, state).embed_query(query), dtype="<f4")
    size = float(np.linalg.norm(asked))
    if not size:
        return []
    asked = asked / size
    exports = _EXPORTS.get(cache_key.of(state))
    if exports is None:
        return []
    found: list[tuple[float, Any]] = []
    for kb in knowledge_bases:
        row = pack_tables.followed(state)[kb]
        detail = row["detail"]
        names = [n for n in detail.get("sources") or [] if admitted(n)]
        if not names:
            continue
        folder = Path(exports) / OPEN_DIR / str(row["file"])
        space = {"layer": detail["own_layer"], "dimensions": detail["own_width"]}
        hashes, matrix = _matrix(folder, space)
        if not len(hashes) or matrix.shape[1] != len(asked):
            continue
        scores = matrix @ asked
        top = np.argsort(-scores)[:fetch]
        by_hash = {hashes[int(at)]: float(scores[int(at)]) for at in top}
        clause, params = state.dialect.in_clause("chunks.text_hash", sorted(by_hash))
        where, extra = state.dialect.in_clause("chunks.source_id", names)
        for hit in state.rows(
            "SELECT chunks.id AS chunk_id, chunks.source_id, chunks.artifact_id, "
            "artifacts.relative_path AS relative_path, chunks.heading_path, chunks.text, "
            "chunks.start_line, chunks.end_line, artifacts.path AS absolute_path, "
            "chunks.text_hash FROM chunks JOIN artifacts ON artifacts.id = chunks.artifact_id "
            f"WHERE {where} AND {clause}",
            (*extra, *params),
        ):
            found.append((by_hash[str(hit["text_hash"])], hit))
    found.sort(key=lambda pair: (-pair[0], str(pair[1]["chunk_id"])))
    return [
        _row_result(hit, at + 1, max(0.0, min(1.0, (1.0 + score) / 2.0)), "Vector similarity")
        for at, (score, hit) in enumerate(found[:limit])
    ]


def answers(vector: Any, state: Any) -> bool:
    return vector is not None or (state is not None and bool(owned(state)))


def by_position(lists: list[list[dict[str, Any]]], limit: int) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for at in range(max((len(found) for found in lists), default=0)):
        for found in lists:
            if at < len(found) and str(found[at].get("chunk_id")) not in seen:
                seen.add(str(found[at].get("chunk_id")))
                merged.append({**found[at], "rank": len(merged) + 1})
    return merged[:limit]


def search(
    vector: Any,
    state: Any,
    query: str,
    *,
    source_name: str | None = None,
    max_results: int = 10,
    source_names: list[str] | None = None,
    exclude_sources: list[str] | None = None,
    **options: Any,
) -> list[dict[str, Any]]:
    wanted = {source_name} if source_name else set(source_names or []) or None
    hidden = set(exclude_sources or [])
    own = pack_tables.own_index_sources(state) if state is not None else frozenset()
    lists: list[list[dict[str, Any]]] = []
    if vector is not None and (wanted is None or not wanted <= own):
        scope: dict[str, Any] = {}
        if source_names:
            scope["source_names"] = source_names
        if exclude_sources:
            scope["exclude_sources"] = exclude_sources
        lists.append(
            vector.search(
                query, source_name=source_name, max_results=max_results, **scope, **options
            )
        )
    if not own or not (query or "").strip():
        return lists[0] if lists else []

    def admitted(name: str) -> bool:
        return (wanted is None or name in wanted) and name not in hidden

    ranking = RankingParameters(
        filter_overfetch=options.get("overfetch", DEFAULT_RANKING.filter_overfetch)
    )
    fetch = ranking.overfetch(max_results, filtering=True)
    asking = {name for name in own if admitted(name)}
    for key, knowledge_bases in models(state, asking)[: MODELS_ASKED - len(lists)]:
        try:
            lists.append(_hits(state, key, knowledge_bases, query, max_results, fetch, admitted))
        except Exception:  # noqa: BLE001 - keyword and graph still answer for this part
            logger.warning("a pack's own index could not be searched", exc_info=True)
    return lists[0] if len(lists) == 1 else by_position(lists, max_results)
