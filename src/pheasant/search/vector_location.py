"""Where a knowledge base's vector table lives: a local folder or an object store.

The cloud efficiency proposal's storage finding: on Azure the vector table sat
on an Azure Files share (NFS) beside Postgres, paying file-share prices and
NFS latency for data that LanceDB is built to read from object storage. A
``search.vector_store.uri`` such as ``az://pheasant-vectors/prd`` puts the
table in Blob storage instead; ``<uri>/<kb_id>`` is the table's folder, as
``<path>/<kb_id>`` is on disk.

**No secret is ever in the config.** LanceDB's object store reads the
platform's own variables (``AZURE_STORAGE_ACCOUNT_NAME``, a managed identity's
``AZURE_CLIENT_ID``, ``AWS_*``), and any other option it takes can be passed
as ``PHEASANT_LANCE_<OPTION>`` -- ``PHEASANT_LANCE_AZURE_STORAGE_ACCOUNT_NAME``
becomes ``azure_storage_account_name`` -- so a deployment sets them where it
sets every other secret. Moving an existing table from disk to Blob is a copy
an operator runs (``docs/how-to/vector-storage.md``); nothing here moves data.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

#: URI schemes the LanceDB object store understands. ``memory://`` is for tests.
REMOTE_SCHEMES = ("az://", "abfs://", "abfss://", "s3://", "gs://", "gcs://", "memory://")

#: Environment prefix whose variables become LanceDB ``storage_options``.
OPTION_PREFIX = "PHEASANT_LANCE_"


def is_remote(location: Any) -> bool:
    """Whether ``location`` names an object store rather than a local path."""

    text = str(location or "").strip().lower()
    return text.startswith(REMOTE_SCHEMES)


def location_for(config: Any) -> Path | str:
    """``<uri>/<kb_id>`` when a URI is configured, else ``<path>/<kb_id>``."""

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
    """``PHEASANT_LANCE_*`` variables as LanceDB storage options, for a remote location."""

    if not is_remote(location):
        return {}
    env = os.environ if environ is None else environ
    options = {
        key[len(OPTION_PREFIX) :].lower(): value
        for key, value in env.items()
        if key.startswith(OPTION_PREFIX) and value
    }
    # Container Apps (and App Service) serve managed identity tokens at
    # IDENTITY_ENDPOINT rather than the VM metadata address the object store
    # asks by default; its IDENTITY_HEADER it already sends.
    azure = str(location).lower().startswith(("az://", "abfs://", "abfss://"))
    if azure and env.get("IDENTITY_ENDPOINT") and "azure_msi_endpoint" not in options:
        options["azure_msi_endpoint"] = env["IDENTITY_ENDPOINT"]
    return options


def describe(config: Any) -> dict[str, Any]:
    """What the region reports about where its vectors are (no secrets)."""

    location = location_for(config)
    remote = not isinstance(location, Path)
    return {
        "provider": (config.search.vector_store.provider or "lancedb").lower(),
        "kind": "object_store" if remote else "local",
        "location": str(location),
        "resident": bool(config.search.vector_store.resident),
        "resident_dtype": getattr(config.search.vector_store, "resident_dtype", "float32"),
        "ann_index": config.search.vector_store.ann_index,
    }
