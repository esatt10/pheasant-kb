from __future__ import annotations

import logging
from typing import Any

from pheasant.sync import attached

logger = logging.getLogger(__name__)

DELETE_BATCH = 500


def prune_vanished(
    engine: Any, source_name: str, connector: Any, items: list[Any], artifacts: dict[str, Any]
) -> int:
    if not getattr(connector, "complete_listing", False):
        return 0
    listed = {item.relative_path for item in items}
    gone = sorted(path for path in artifacts if path not in listed)
    if attached.hold(engine, source_name, gone, len(listed)):
        return 0
    if not gone:
        return 0
    if not listed and not getattr(connector, "empty_listing_is_true", False):
        logger.warning(
            "source %s listed nothing while %d file(s) are indexed; removing none. "
            "If the source really is empty, run a full sync.",
            source_name,
            len(artifacts),
        )
        return 0
    gone_paths = set(gone)
    vanished = [
        (str(row["id"]), str(row["relative_path"]), row["git_branch"])
        for row in engine.state.rows(
            "SELECT id, relative_path, git_branch FROM artifacts WHERE source_id=?",
            (source_name,),
        )
        if row["relative_path"] in gone_paths
    ]
    ids = [artifact_id for artifact_id, _, _ in vanished]
    with engine._sync_mutex:
        engine._ensure_persisted_graph_loaded()
        for start in range(0, len(ids), DELETE_BATCH):
            engine.state.delete_artifacts(ids[start : start + DELETE_BATCH], keep_history=True)
        engine.graph_builder.remove_vanished_artifacts(source_name, vanished)
        for path in gone:
            artifacts.pop(path, None)
    logger.info("source %s: removed %d deleted file(s)", source_name, len(ids))
    return len(ids)
