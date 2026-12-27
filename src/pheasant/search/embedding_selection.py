from __future__ import annotations

import copy
import json
import logging
import threading
import time
from datetime import UTC, datetime
from typing import Any

from pheasant.persistence import workspace_scope

logger = logging.getLogger(__name__)

SECTION = "models"
EMBEDDING_LEASE = "__embeddings__"
FOLLOW_SECONDS = 30.0
LEASE_WAIT_SECONDS = 6 * 3600.0

_FIELDS = ("provider", "model", "base_url", "api_key_env", "dimensions")
_FOLLOWED: dict[tuple[int, str], float] = {}
_LOCK = threading.Lock()


def catalog(config: Any) -> list[Any]:
    return list(getattr(getattr(config, "models", None), "embeddings", None) or [])


def stored_id(state: Any, kb_id: str) -> str | None:
    try:
        with workspace_scope.pool():
            rows = state.rows(
                "SELECT data_json FROM region_settings WHERE kb_id=? AND section=?",
                (kb_id, SECTION),
            )
    except Exception:  # noqa: BLE001 - a state store with no schema yet has no selection
        return None
    if not rows:
        return None
    value = json.loads(rows[0]["data_json"] or "{}").get("embedding")
    return str(value) if value else None


def active_id(config: Any, state: Any) -> str | None:
    ids = [str(entry.id) for entry in catalog(config)]
    if not ids:
        return None
    chosen = stored_id(state, config.knowledge_base_id)
    if chosen in ids:
        return chosen
    default = getattr(config.models, "default_embedding", None)
    return default if default in ids else None


def select(state: Any, kb_id: str, embedding_id: str, actor: str | None) -> None:
    now = datetime.now(UTC).isoformat(timespec="seconds")
    with workspace_scope.pool():
        state.execute(
            "INSERT INTO region_settings(kb_id, section, data_json, updated_at, updated_by) "
            "VALUES(?,?,?,?,?) ON CONFLICT(kb_id, section) DO UPDATE SET "
            "data_json=excluded.data_json, updated_at=excluded.updated_at, "
            "updated_by=excluded.updated_by",
            (kb_id, SECTION, json.dumps({"embedding": embedding_id}), now, actor),
        )


def point(settings: Any, entry: Any) -> None:
    settings.enabled = True
    for name in _FIELDS:
        value = getattr(entry, name)
        if value is not None or name == "dimensions":
            setattr(settings, name, value)


def apply_active(config: Any, state: Any) -> str | None:
    from pheasant.search import embedding_spaces

    placed = embedding_spaces.serving(config, state)
    chosen, space = placed if placed is not None else (active_id(config, state), None)
    if chosen is None:
        return None
    embedding_spaces.place(config, space)
    point(config.search.embeddings, next(e for e in catalog(config) if str(e.id) == chosen))
    return chosen


def space_of(config: Any, entry_id: str | None) -> str | None:
    from pheasant.sync.fingerprint import embedding_fingerprint

    entry = next((e for e in catalog(config) if str(e.id) == entry_id), None)
    if entry is None:
        return None
    view = copy.copy(config)
    view.search = copy.copy(config.search)
    view.search.embeddings = copy.copy(config.search.embeddings)
    point(view.search.embeddings, entry)
    return embedding_fingerprint(view)


def default_space(config: Any) -> str | None:
    return space_of(config, getattr(getattr(config, "models", None), "default_embedding", None))


def previous_space(config: Any, recorded: str | None, current: str) -> str | None:
    if recorded is not None:
        return recorded
    default = default_space(config)
    return default if default is not None and default != current else None


def stored_width(vectors: Any) -> int | None:
    store = getattr(vectors, "store", None)
    if store is None:
        return None
    try:
        width = store.dimensions()
    except Exception:  # noqa: BLE001 - no table yet, or a store that cannot say
        return None
    return int(width) if width else None


def stored_space(
    config: Any,
    recorded: str | None,
    current: str,
    *,
    width: int | None,
    expected: int | None,
) -> str | None:
    previous = previous_space(config, recorded, current)
    if current == "disabled" or not width or not expected or int(width) == int(expected):
        return previous
    if previous in {None, current}:
        return f"stored-width:{int(width)}"
    return previous


def in_force(config: Any, embedder: Any, store: Any = None) -> bool:
    from pheasant.search.vector_location import space_for

    settings = config.search.embeddings
    held = getattr(store, "space", None)
    if held is not None and held != space_for(config):
        return False
    if embedder is None:
        return not settings.enabled
    if getattr(embedder, "model", None) != settings.model:
        return False
    width = getattr(embedder, "dimensions", None) or getattr(embedder, "dim", None)
    return settings.dimensions is None or width is None or int(width) == int(settings.dimensions)


def follow(
    config: Any, state: Any, embedder: Any, reload: Any, *, key: str = "", store: Any = None
) -> bool:
    if not catalog(config):
        return False
    now = time.monotonic()
    slot = (id(config), key)
    with _LOCK:
        if now - _FOLLOWED.get(slot, -FOLLOW_SECONDS) < FOLLOW_SECONDS:
            return False
        _FOLLOWED[slot] = now
    chosen = apply_active(config, state)
    if chosen is None or in_force(config, embedder(), store() if store else None):
        return False
    logger.info("Embedding model is now %s; rebuilding the %s vector stack", chosen, key)
    reload()
    return True


def forget(config: Any) -> None:
    with _LOCK:
        for slot in [slot for slot in _FOLLOWED if slot[0] == id(config)]:
            del _FOLLOWED[slot]


def follow_engine(engine: Any) -> bool:
    return follow(
        engine.config,
        engine.state,
        lambda: getattr(getattr(engine, "vectors", None), "embedder", None),
        lambda: _rebuild_indexer(engine),
        key="indexing",
        store=lambda: getattr(getattr(engine, "vectors", None), "store", None),
    )


def ensure_space(engine: Any) -> dict | None:
    config = engine.config
    if not catalog(config):
        return None
    with engine.space_lock:
        if engine.syncing == 0:
            follow_engine(engine)
    if getattr(engine, "vectors", None) is None:
        return None
    from pheasant.search import embedding_spaces

    built = embedding_spaces.advance(engine)
    if built is not None:
        return built
    from pheasant.sync.fingerprint import EMBEDDING_SCOPE, embedding_fingerprint

    current = embedding_fingerprint(config)

    def settled() -> bool:
        previous = stored_space(
            config,
            engine.state.get_fingerprint(EMBEDDING_SCOPE),
            current,
            width=stored_width(engine.vectors),
            expected=config.search.embeddings.dimensions,
        )
        return previous in {None, current}

    if settled():
        return None
    from pheasant.sync.locks import SourceLease, SourceLeaseError

    lease = SourceLease(engine.state, EMBEDDING_LEASE)
    try:
        lease.acquire(wait_timeout_s=LEASE_WAIT_SECONDS)
    except SourceLeaseError:
        logger.warning("Another process is still re-embedding; continuing without it")
        return None
    try:
        if settled():
            return None
        from pheasant.sync.meaning import paused

        with paused(engine):
            return engine.reconcile_embeddings()
    finally:
        lease.release()


def _rebuild_indexer(engine: Any) -> None:
    from pheasant.search.vector_store import vector_indexer_from_config

    held = getattr(engine, "vectors", None)
    if held is not None:
        held.flush()
    engine.vectors = vector_indexer_from_config(engine.config, background=True, state=engine.state)


def status(config: Any, state: Any, *, width: int | None = None) -> dict[str, Any]:
    from pheasant.sync.fingerprint import EMBEDDING_SCOPE, embedding_fingerprint

    chosen = active_id(config, state)
    current = space_of(config, chosen) or embedding_fingerprint(config)
    entry = next((e for e in catalog(config) if str(e.id) == chosen), None)
    expected = getattr(entry, "dimensions", None) or config.search.embeddings.dimensions
    recorded = state.get_fingerprint(EMBEDDING_SCOPE)
    if recorded is None and default_space(config) == current:
        recorded = current
    recorded = stored_space(config, recorded, current, width=width, expected=expected)
    if recorded == current:
        state_name = "ready"
    elif recorded is None:
        state_name = "not_indexed"
    else:
        state_name = "reindex_pending"
    from pheasant.search import embedding_spaces

    side = embedding_spaces.describe(config, state)
    return {"state": state_name, "ready": recorded == current, **({"spaces": side} if side else {})}
