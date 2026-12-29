from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from pheasant.ingestion.landing import owned_upload_directory
from pheasant.persistence import archive, document_history
from pheasant.upkeep import deleted

logger = logging.getLogger(__name__)

DELETE_BATCH = 500


def admit(state: Any, source_name: str, items: list[Any]) -> tuple[list[Any], list[dict]]:
    held = archive.for_source(state, source_name)
    if not held:
        return items, held
    paths = {row["relative_path"] for row in held}
    emptied = emptied_archives(state, source_name, held)

    def admitted(path: str) -> bool:
        return path not in paths and not any(
            path == name or path.startswith(f"{name}/") for name in emptied
        )

    return [item for item in items if admitted(item.relative_path)], held


def archive_of(relative_path: str) -> str | None:
    from pheasant.sync.zip_archive import is_archive

    parts = relative_path.split("/")
    for index, part in enumerate(parts[:-1]):
        if is_archive(part):
            return "/".join(parts[: index + 1])
    return None


def emptied_archives(state: Any, source_name: str, held: list[dict]) -> set[str]:
    candidates = {
        name
        for row in held
        if row["kind"] == "removed" and (name := archive_of(str(row["relative_path"])))
    }
    if not candidates:
        return set()
    held_paths = {str(row["relative_path"]) for row in held}
    emptied: set[str] = set()
    for name in candidates:
        prefix = f"{name}/"
        rows = state.rows(
            "SELECT relative_path FROM artifacts WHERE source_id=? "
            "AND substr(relative_path, 1, ?) = ?",
            (source_name, len(prefix), prefix),
        )
        if all(str(row["relative_path"]) in held_paths for row in rows):
            emptied.add(name)
    return emptied


def prune(
    engine: Any, source_name: str, artifacts: dict[str, Any], *, targeted: bool = False
) -> int:
    held = archive.for_source(engine.state, source_name)
    if not held:
        return 0
    paths = {row["relative_path"] for row in held}
    gone = [
        (str(row["id"]), str(row["relative_path"]), row["git_branch"])
        for row in engine.state.rows(
            "SELECT id, relative_path, git_branch FROM artifacts WHERE source_id=?",
            (source_name,),
        )
        if row["relative_path"] in paths
    ]
    ids = [artifact_id for artifact_id, _, _ in gone]
    with engine._sync_mutex:
        if ids:
            if not targeted:
                engine._ensure_persisted_graph_loaded()
            else:
                from pheasant.sync import removal

                engine.checkpoint_graph()
                removal.documents(engine, source_name, gone)
            for start in range(0, len(ids), DELETE_BATCH):
                engine.state.delete_artifacts(ids[start : start + DELETE_BATCH])
            if not targeted:
                engine.graph_builder.remove_vanished_artifacts(source_name, gone)
        document_history.purge_paths(engine.state, source_name, paths)
        for path in paths:
            artifacts.pop(path, None)
        _delete_uploads(engine, source_name, [r for r in held if r["kind"] == "removed"])
    if ids:
        logger.info("source %s: removed %d archived document(s)", source_name, len(ids))
    return len(ids)


def apply(engine: Any, source_name: str) -> int:
    from pheasant.sync.connectors import connector_for_source

    source = engine._source(source_name)
    with engine.commit_meter.busy(), engine._source_write_lock(source.name):
        manifest = engine.manifests.load(source.name)
        targeted = engine.graph_store.rows is not None
        removed = prune(
            engine, source.name, manifest.setdefault("artifacts", {}), targeted=targeted
        )
        if targeted:
            if engine.vectors is not None:
                live = {
                    str(r["id"])
                    for r in engine.state.rows(
                        "SELECT id FROM chunks WHERE source_id=?", (source.name,)
                    )
                }
                engine.vectors.prune_source(source.name, live)
                engine.vectors.flush()
            engine.manifests.save(source.name, manifest)
            return removed
        if removed:
            engine._finalize_index_state(
                source=source,
                connector=connector_for_source(source, engine.state),
                mode="incremental",
                manifest=manifest,
                indexed=removed,
                embedded_chunks=0,
                changed_ids=set(),
                total_items=0,
                report=_quiet,
                embedding_progress=_quiet,
            )
            engine.reconcile_node_index(source.name)
    return removed


def _delete_uploads(engine: Any, source_name: str, rows: list[dict]) -> None:
    if not rows:
        return
    registered = engine.state.get_source(source_name)
    root = (
        owned_upload_directory(
            engine.paths.state,
            str(registered["name"]),
            str(registered["type"]),
            str(registered["path"]),
        )
        if registered
        else None
    )
    if root is None:
        return
    base = root.resolve()
    held = archive.for_source(engine.state, source_name)
    for name in sorted(emptied_archives(engine.state, source_name, held)):
        target = base / name
        try:
            if not target.resolve().is_relative_to(base) or target.is_symlink():
                continue
            if target.is_file():
                if not deleted.set_aside(
                    engine.state, "document", f"{source_name}/{name}", target, base.parent
                ):
                    target.unlink()
                _prune_empty_parents(target.parent, base)
                logger.info(
                    "source %s: deleted uploaded archive %s, every document in it was removed",
                    source_name,
                    name,
                )
        except OSError:
            logger.warning("could not delete removed upload %s", target, exc_info=True)
            continue
        archive.remove(
            engine.state,
            source_name,
            [
                str(row["relative_path"])
                for row in held
                if str(row["relative_path"]).startswith(f"{name}/")
            ],
        )
    for row in rows:
        relative = str(row["relative_path"])
        target = base / relative
        try:
            if not target.resolve().is_relative_to(base) or target.is_symlink():
                continue
            if target.is_file():
                if not deleted.set_aside(
                    engine.state, "document", f"{source_name}/{relative}", target, base.parent
                ):
                    target.unlink()
                _prune_empty_parents(target.parent, base)
            elif any((base / parent).is_file() for parent in Path(relative).parents):
                continue
        except OSError:
            logger.warning("could not delete removed upload %s", target, exc_info=True)
            continue
        archive.remove(engine.state, source_name, [relative])


def _prune_empty_parents(directory: Path, base: Path) -> None:
    while directory != base and directory.is_relative_to(base):
        try:
            directory.rmdir()
        except OSError:
            return
        directory = directory.parent


def _quiet(*_args: Any, **_kwargs: Any) -> None: ...
