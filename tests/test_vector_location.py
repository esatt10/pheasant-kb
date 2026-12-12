"""Where the vector table lives: a folder by default, an object store by URI."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from pheasant.search import vector_location


def _config(uri=None, path=None):
    return SimpleNamespace(
        knowledge_base_id="kb1",
        pheasant=SimpleNamespace(state_path=Path("/state")),
        search=SimpleNamespace(
            vector_store=SimpleNamespace(
                provider="lancedb", uri=uri, path=path, resident=False, ann_index="none"
            )
        ),
    )


def test_a_folder_is_the_default_and_unchanged():
    assert vector_location.location_for(_config()) == Path("/state/vectors/kb1")
    assert vector_location.describe(_config())["kind"] == "local"


def test_a_uri_puts_each_knowledge_base_under_it():
    config = _config(uri="az://pheasant-vectors/prd/")
    assert vector_location.location_for(config) == "az://pheasant-vectors/prd/kb1"
    assert vector_location.describe(config)["kind"] == "object_store"


def test_a_uri_that_is_not_an_object_store_is_refused():
    with pytest.raises(ValueError, match="object-store URI"):
        vector_location.location_for(_config(uri="/mnt/vectors"))


def test_options_come_from_the_environment_and_only_for_a_remote_table():
    env = {"PHEASANT_LANCE_AZURE_STORAGE_ACCOUNT_NAME": "st", "OTHER": "x"}
    assert vector_location.storage_options("az://c/p", env) == {"azure_storage_account_name": "st"}
    assert vector_location.storage_options("/state/vectors", env) == {}


def test_a_container_apps_identity_endpoint_is_used_for_azure_only():
    env = {"IDENTITY_ENDPOINT": "http://localhost:42356/msi/token"}
    assert vector_location.storage_options("az://c/p", env) == {
        "azure_msi_endpoint": "http://localhost:42356/msi/token"
    }
    assert vector_location.storage_options("s3://b/p", env) == {}
    explicit = dict(env, PHEASANT_LANCE_AZURE_MSI_ENDPOINT="http://other")
    assert vector_location.storage_options("az://c/p", explicit)["azure_msi_endpoint"] == (
        "http://other"
    )
