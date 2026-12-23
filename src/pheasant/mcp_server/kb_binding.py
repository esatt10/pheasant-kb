from __future__ import annotations

from contextlib import nullcontext
from typing import Any

from pheasant.services import composed_storage, fluid_cut, kb_scope

NAMES_ITS_SUBJECT = frozenset({"create_knowledge_base", "manage_knowledge_base"})
STORED_READS = frozenset(
    {
        "list_artifacts",
        "get_artifact",
        "view_artifact",
        "export_artifact",
        "get_artifact_settings",
        "list_archived_documents",
        "get_ingest_status",
        "wait_for_visible",
    }
)
STORED_WRITES = frozenset(
    {
        "save_artifact",
        "delete_artifact",
        "delete_artifacts",
        "archive_artifacts",
        "configure_artifacts",
        "submit_documents",
        "acknowledge_ingest",
        "archive_documents",
        "reinstate_documents",
    }
)
OWN_SOURCES = frozenset(
    {"wait_for_sync", "sync_source", "start_sync_source", "cancel_sync", "remove_source"}
)


def _stored(context: Any, operation: str, name: str, source: str) -> Any:
    if operation in STORED_READS or operation in STORED_WRITES:
        return composed_storage.opened(context, name, writing=operation in STORED_WRITES)
    if operation in OWN_SOURCES:
        held = composed_storage.locate(context, name, writing=False)
        if kb_scope.owner_of(source, context.config.knowledge_base_id) == held:
            return kb_scope.bound_storage(held, name)
    return None


def bound_to(operation: str, kwargs: dict[str, Any], context: Any = None) -> Any:
    named = kwargs.get("knowledge_base")
    if operation in NAMES_ITS_SUBJECT or not isinstance(named, str) or not named.strip():
        return nullcontext()
    if context is not None and fluid_cut.is_virtual(context, named):
        found = _stored(context, operation, named.strip(), str(kwargs.get("source_name") or ""))
        if found is not None:
            return found
    return kb_scope.bound(named)
