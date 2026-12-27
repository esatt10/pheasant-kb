from __future__ import annotations

from pheasant.persistence import workspace_scope
from pheasant.security.authorization import PermissionDenied

REGION_HTTP: frozenset[tuple[str, str]] = frozenset(
    {
        ("DELETE", "/access/disabled/{person}"),
        ("DELETE", "/access/organizations/{tenant_id}"),
        ("DELETE", "/assistant/key"),
        ("DELETE", "/evaluation/runs/{run_id}"),
        ("DELETE", "/region/upkeep/holds/{item_id}"),
        ("DELETE", "/tuning/experiments/{experiment_id}"),
        ("GET", "/access/disabled"),
        ("GET", "/access/sessions"),
        ("GET", "/telemetry"),
        ("PATCH", "/config/section/{section}"),
        ("PATCH", "/tuning/pinned"),
        ("PATCH", "/workspaces/{workspace_id}"),
        ("POST", "/access/disabled"),
        ("POST", "/access/organizations"),
        ("POST", "/assistant/key"),
        ("POST", "/evaluation/evidence"),
        ("POST", "/evaluation/run"),
        ("POST", "/federation/regions"),
        ("POST", "/region/upkeep/repairs"),
        ("POST", "/region/upkeep/run"),
        ("POST", "/search/embeddings/reindex"),
        ("POST", "/security/idp/sync"),
        ("POST", "/telemetry/test"),
        ("POST", "/tuning/baselines/{name}"),
        ("POST", "/tuning/bundles/apply"),
        ("POST", "/tuning/bundles/rollback"),
        ("POST", "/tuning/cancel"),
        ("POST", "/tuning/routing-policy/evaluate"),
        ("POST", "/tuning/run"),
        ("POST", "/workspaces"),
        ("POST", "/workspaces/placement"),
        ("PUT", "/access/sessions"),
        ("PUT", "/assistant/retrieval"),
        ("PUT", "/config"),
        ("PUT", "/knowledge-base"),
        ("PUT", "/models/embedding"),
        ("PUT", "/models/prices"),
        ("PUT", "/region/controls"),
        ("PUT", "/search/embeddings"),
    }
)
REGION_MCP: frozenset[str] = frozenset(
    {
        "apply_tuning_bundle",
        "cancel_retrieval_tuning",
        "connect_organization",
        "delete_evaluation_run",
        "delete_tuning_experiment",
        "disconnect_organization",
        "get_telemetry_status",
        "offboarding",
        "pin_retrieval_parameters",
        "promote_runtime_source_to_config",
        "record_evidence",
        "rollback_tuning_bundle",
        "save_retrieval_baseline",
        "select_embedding_model",
        "set_model_prices",
        "set_region_controls",
        "start_evaluation",
        "start_retrieval_tuning",
        "test_telemetry_destination",
    }
)


class RegionOperation(PermissionDenied):
    code = "OPERATOR_REQUIRED"

    def __init__(self, operation: str) -> None:
        super().__init__("region.operate")
        self.args = (
            f"{operation} changes or shows something every company on this region shares, so only "
            "the region's operator can do it",
        )


def for_region_only(surface: str, operation: str | tuple[str, str]) -> bool:
    return operation in (REGION_HTTP if surface == "http" else REGION_MCP)


def require_operator_reach(surface: str, operation: str | tuple[str, str]) -> None:
    if workspace_scope.is_company_caller() and for_region_only(surface, operation):
        raise RegionOperation(operation if isinstance(operation, str) else " ".join(operation))
