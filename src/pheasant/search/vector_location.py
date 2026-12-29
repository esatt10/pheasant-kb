from __future__ import annotations

import os
from pathlib import Path
from typing import Any

REMOTE_SCHEMES = ("az://", "abfs://", "abfss://", "s3://", "gs://", "gcs://", "memory://")

OPTION_PREFIX = "PHEASANT_LANCE_"
BASE_SPACE = "base"


def is_remote(location: Any) -> bool:
    text = str(location or "").strip().lower()
    return text.startswith(REMOTE_SCHEMES)


def space_for(config: Any) -> str:
    return str(getattr(config.search.vector_store, "_space", None) or BASE_SPACE)


def location_for(config: Any) -> Path | str:
    base, space = _base_location(config), space_for(config)
    if space == BASE_SPACE:
        return base
    return base / "spaces" / space if isinstance(base, Path) else f"{base}/spaces/{space}"


def pictures_location(config: Any) -> Path | str:
    base = _base_location(config)
    return base / "pictures" if isinstance(base, Path) else f"{base}/pictures"


def _base_location(config: Any) -> Path | str:
    settings = config.search.vector_store
    kb_id = config.knowledge_base_id
    uri = getattr(settings, "uri", None)
    if uri:
        if not is_remote(uri):
            raise ValueError(
                f"search.vector_store.uri {uri!r} is not an object-store URI; "
                f"expected one of {', '.join(REMOTE_SCHEMES)} (use path for a folder)"
            )
        return f"{str(uri).rstrip('/')}/{kb_id}"
    base = settings.path or (config.pheasant.state_path / "vectors")
    return Path(base) / kb_id


def storage_options(location: str, environ: dict[str, str] | None = None) -> dict[str, str]:
    if not is_remote(location):
        return {}
    env = os.environ if environ is None else environ
    options = {
        key[len(OPTION_PREFIX) :].lower(): value
        for key, value in env.items()
        if key.startswith(OPTION_PREFIX) and value
    }
    azure = str(location).lower().startswith(("az://", "abfs://", "abfss://"))
    if azure and env.get("IDENTITY_ENDPOINT") and "azure_msi_endpoint" not in options:
        options["azure_msi_endpoint"] = env["IDENTITY_ENDPOINT"]
    return options


def describe(config: Any) -> dict[str, Any]:
    location = location_for(config)
    remote = not isinstance(location, Path)
    return {
        "provider": (config.search.vector_store.provider or "lancedb").lower(),
        "kind": "object_store" if remote else "local",
        "location": str(location),
        "space": space_for(config),
        "resident": bool(config.search.vector_store.resident),
        "resident_dtype": getattr(config.search.vector_store, "resident_dtype", "float32"),
        "ann_index": config.search.vector_store.ann_index,
    }
