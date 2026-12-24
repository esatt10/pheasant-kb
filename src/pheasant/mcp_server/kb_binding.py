from __future__ import annotations

from contextlib import nullcontext
from typing import Any

from pheasant.services import ServiceContext, composed_storage, fluid_cut, kb_scope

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
        "list_sync_pipelines",
        "preview_exa_webset",
        "list_captures",
        "get_draft",
        "export_draft",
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
        "reconcile_ingest",
        "register_source",
        "add_source",
        "sync_all",
        "link_exa_webset",
        "capture_page",
        "add_page",
        "trail_note",
        "create_draft",
        "write_draft_section",
        "check_draft",
        "fix_sentence",
    }
)
OWN_SOURCES = frozenset(
    {
        "wait_for_sync",
        "sync_source",
        "start_sync_source",
        "cancel_sync",
        "remove_source",
        "disable_source",
        "scan_source",
        "edit_source_urls",
        "describe_sync_pipeline",
        "configure_sync_pipeline",
        "delete_sync_pipeline",
        "list_pipeline_documents",
        "recheck_documents",
        "preview_sync_run",
        "run_previewed_sync",
        "set_source_owner",
        "refresh_source_permissions",
        "add_past_pages",
    }
)


def _stored(context: Any, operation: str, name: str, source: str) -> Any:
    if operation in STORED_READS or operation in STORED_WRITES:
        return composed_storage.opened(context, name, writing=operation in STORED_WRITES)
    from pheasant.extensions import extension_owned_tools

    owned = extension_owned_tools().get(operation)
    if owned is not None:
        return composed_storage.opened(context, name, writing=owned != "knowledge.use")
    if operation in OWN_SOURCES:
        held = composed_storage.locate(context, name, writing=False)
        if kb_scope.owner_of(source, context.config.knowledge_base_id) == held:
            return kb_scope.bound_storage(held, name)
    return None


def bound_to(operation: str, kwargs: dict[str, Any], context: Any = None) -> Any:
    named = kwargs.get("knowledge_base")
    if operation in NAMES_ITS_SUBJECT or not isinstance(named, str) or not named.strip():
        return nullcontext()
    if isinstance(context, ServiceContext) and fluid_cut.is_virtual(context, named):
        found = _stored(context, operation, named.strip(), str(kwargs.get("source_name") or ""))
        if found is not None:
            return found
    return kb_scope.bound(named)
