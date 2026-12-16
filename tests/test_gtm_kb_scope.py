"""Managed GTM catalogs follow the selected knowledge-base boundary."""

from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("pheasant_gtm")

from fastapi.testclient import TestClient
from pheasant_gtm import catalog_service, collection_service

from pheasant.api.app import create_app
from pheasant.mcp_server.tools import PheasantTools
from pheasant.services import kb_scope


def test_registration_and_catalog_operations_are_isolated_by_selected_kb(loaded_config):
    loaded_config.sync.scheduler.enabled = False
    loaded_config.sync.scheduler.startup_sync = False
    app = create_app(loaded_config)
    with TestClient(app) as client:
        for label in ("Team Alpha", "Team Bravo"):
            response = client.post("/knowledge-bases", json={"name": label})
            assert response.status_code == 200, response.text

        payload = {
            "name": "gtm-research",
            "company_id": "acme",
            "target": {"company": "Acme", "website": "https://acme.example/", "search": False},
            "sync_now": False,
        }
        for kb, expected in (
            (None, "gtm-research"),
            ("team-alpha", "team-alpha~gtm-research"),
            ("team-bravo", "team-bravo~gtm-research"),
        ):
            headers = {"X-Pheasant-Knowledge-Base": kb} if kb else {}
            created = client.post("/gtm/collections", headers=headers, json=payload)
            assert created.status_code == 200, created.text
            assert created.json()["source"]["name"] == expected
            assert created.json()["knowledge_base"] == (kb or loaded_config.knowledge_base_id)
            sources = client.get("/sources", headers=headers).json()
            assert expected in {row["name"] for row in sources}
            status = client.get("/gtm/collections/gtm-research", headers=headers)
            assert status.status_code == 200, status.text
            assert status.json()["source_name"] == expected
            query = client.post("/gtm/catalogs/gtm-research/query", headers=headers, json={})
            assert query.status_code == 200, query.text
            assert query.json()["source_name"] == expected

        alpha = {"X-Pheasant-Knowledge-Base": "team-alpha"}
        foreign = client.get("/gtm/collections/team-bravo~gtm-research", headers=alpha)
        assert foreign.status_code == 404
        # The pre-publication field fallback must not read another KB's company settings.
        assert (
            client.get(
                "/gtm/catalogs/team-bravo~gtm-research/companies/acme/fields", headers=alpha
            ).status_code
            == 404
        )
        assert (
            client.get(
                "/gtm/catalogs/gtm-research/companies/acme/fields", headers=alpha
            ).status_code
            == 200
        )
        run = client.post("/gtm/runs", headers=alpha, json=payload["target"])
        assert run.status_code == 201, run.text
        run_id = run.json()["run_id"]
        assert client.get(f"/gtm/runs/{run_id}", headers=alpha).status_code == 200
        assert client.get(f"/gtm/runs/{run_id}").status_code == 404
        assert (
            client.get(
                f"/gtm/runs/{run_id}", headers={"X-Pheasant-Knowledge-Base": "team-bravo"}
            ).status_code
            == 404
        )
        tools = PheasantTools(loaded_config)
        queued = []
        context = replace(
            tools.services,
            indexing=replace(tools.services.indexing, start_sync=lambda name: queued.append(name)),
        )
        with kb_scope.bound("team-alpha"):
            request = collection_service.CollectionRequest.model_validate(
                {**payload, "sync_now": True}
            )
            result = collection_service.register(context, request)
            assert result["source"]["name"] == "team-alpha~gtm-research"
            assert queued == ["team-alpha~gtm-research"]
            fields = catalog_service.manual_fields(context, "gtm-research", "acme")
            assert fields["company_id"] == "acme"
            context.state.mark_source_removed("team-alpha~gtm-research")
            restored = collection_service.register(
                context, collection_service.CollectionRequest.model_validate(payload)
            )
            assert restored["status"] == "registered"
            assert not context.state.source_removed("team-alpha~gtm-research")
        assert client.post("/knowledge-bases/team-alpha/archive").status_code == 200
        assert client.post("/gtm/collections", headers=alpha, json=payload).status_code == 409
        assert client.post("/gtm/collections/gtm-research/sync", headers=alpha).status_code == 409
        assert client.post("/gtm/runs", headers=alpha, json=payload["target"]).status_code == 409
