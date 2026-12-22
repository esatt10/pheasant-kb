from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from pheasant.persistence import cache_key


@dataclass(frozen=True)
class CheckpointView:
    summary: dict[str, Any]
    repository: dict[str, Any]
    script_shells: frozenset[str]


_VIEWS: dict[tuple[int, str], tuple[str, CheckpointView]] = {}
_LOCK = threading.Lock()


def _view(checkpoint: dict[str, Any], summarize: Callable[[Any], Any]) -> CheckpointView:
    shells: set[str] = set()
    for part in ("cursor", "high_watermark"):
        shells.update(str(url) for url in (checkpoint.get(part) or {}).get("script_shells") or [])
    return CheckpointView(
        summary=summarize(checkpoint),
        repository=dict((checkpoint.get("high_watermark") or {}).get("repository") or {}),
        script_shells=frozenset(shells),
    )


def views(state: Any, names: Iterable[str]) -> dict[str, CheckpointView]:
    from pheasant.registry.source_registry import summarized_checkpoint

    wanted = sorted({str(name) for name in names})
    if not wanted:
        return {}
    clause, params = state.dialect.in_clause("source_id", wanted)
    versions = {
        str(row["source_id"]): f"{row['written']} {row['place']}"
        for row in state.rows(
            "SELECT source_id, CAST(xmin AS TEXT) AS written, CAST(ctid AS TEXT) AS place "
            f"FROM source_checkpoints WHERE {clause}",
            tuple(params),
        )
    }
    store = cache_key.of(state)
    found: dict[str, CheckpointView] = {}
    with _LOCK:
        for name, version in versions.items():
            held = _VIEWS.get((store, name))
            if held is not None and held[0] == version:
                found[name] = held[1]
    for name in sorted(set(versions) - set(found)):
        checkpoint = state.get_source_checkpoint(name)
        if checkpoint is None:
            continue
        found[name] = _view(checkpoint, summarized_checkpoint)
        with _LOCK:
            _VIEWS[(store, name)] = (versions[name], found[name])
    return found
