from __future__ import annotations

from typing import Any

from pheasant.persistence import workspace_scope

COMPANY_SECTIONS = (
    "pheasant",
    "assistant",
    "search",
    "embeddings",
    "chunking",
    "artifacts",
    "ingestion",
)
WITHHELD = ("api_key", "token", "secret", "base_url", "endpoint", "dsn", "path", "_env", "url")


def _public(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _public(item)
            for key, item in value.items()
            if not any(str(key).endswith(mark) or str(key) == mark for mark in WITHHELD)
        }
    if isinstance(value, list):
        return [_public(item) for item in value]
    return value


def effective(config: Any) -> dict[str, Any]:
    whole = config.model_dump(mode="json")
    if not workspace_scope.is_company_caller():
        return whole
    kept = {name: _public(whole[name]) for name in COMPANY_SECTIONS if name in whole}
    return {**kept, "sources": []}
