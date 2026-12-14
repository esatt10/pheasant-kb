"""Who can open each knowledge base, read and set in one place (`services/kb_access.py`)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import access_grants
from pheasant.security.authorization import PermissionDenied
from pheasant.security.identity import Identity, bind_identity, reset_identity
from pheasant.services import ServiceContext, audit, kb_access, kb_scope
from pheasant.services import knowledge_bases as kb_service
from pheasant.services.errors import InvalidRequest, ServiceError


@pytest.fixture()
def context(loaded_config) -> ServiceContext:
    app = create_app(config=loaded_config)
    kb_scope.invalidate()
    yield ServiceContext(config=app.state.config, state=app.state.state, searcher=None, graph=None)
    kb_scope.invalidate()


class _As:
    def __init__(self, principal: str, role: str) -> None:
        self.identity = Identity(principal=principal, method="entra_token", roles=(role,))

    def __enter__(self) -> None:
        kb_scope.invalidate()
        self.token = bind_identity(self.identity)

    def __exit__(self, *exc: object) -> None:
        reset_identity(self.token)
        kb_scope.invalidate()


def _entry(context: ServiceContext, kb_id: str) -> dict:
    return kb_access.access_of(context, kb_id)


def test_the_map_names_who_can_open_each_and_warns_where_it_hides(context) -> None:
    # Made with the region's token: no person owns it.
    kb_service.create(context, kb_service.CreateRequest(name="kb-shared", visibility="members"))
    access = kb_access.access_map(context)
    configured = next(e for e in access["knowledge_bases"] if e["kind"] == "configured")
    assert configured["who_can_open"] == "Everyone with access to this region"
    assert configured["can_change"] is False and configured["change_with"]

    shared = _entry(context, "kb-shared")
    assert shared["visibility"] == "members"
    assert shared["who_can_open"].startswith("Its owner, its members")
    assert any("only the region's Admins can open it" in w for w in shared["warnings"])
    assert access["warnings"] >= 1
    assert {v["value"] for v in access["visibilities"]} == set(kb_service.VISIBILITIES)


def test_one_change_sets_visibility_owner_and_members(context) -> None:
    with _As("ana@example.com", "Admin"):
        kb_service.create(context, kb_service.CreateRequest(name="kb-shared"))
        entry = kb_access.set_access(
            context,
            "kb-shared",
            kb_access.AccessChange(
                visibility="members",
                owner="Dana@Example.com",
                add_members=["bo@example.com", "group:finance"],
            ),
        )
    assert entry["visibility"] == "members" and entry["owner"] == "Dana@Example.com"
    assert {m["member"] for m in entry["members"]} == {"bo@example.com", "group:finance"}
    assert entry["warnings"] == []

    row = kb_scope.lifecycle_row(context.state, "kb-shared")
    for who, sees in (("bo@example.com", True), ("dana@example.com", True), ("cy@x.org", False)):
        with _As(who, "Reader"):
            assert kb_scope.visible(row, context.state) is sees, who

    # Repeating it changes nothing more.
    with _As("ana@example.com", "Admin"):
        again = kb_access.set_access(
            context,
            "kb-shared",
            kb_access.AccessChange(visibility="members", add_members=["bo@example.com"]),
        )
    assert again["members"] == entry["members"]
    assert audit.list_events(context.state, action="knowledge_base.members_changed")["events"]


def test_a_bad_part_leaves_the_knowledge_base_as_it_was(context) -> None:
    kb_service.create(context, kb_service.CreateRequest(name="kb-dev"))
    for change in (
        kb_access.AccessChange(visibility="members", add_members=["two words"]),
        kb_access.AccessChange(visibility="members", owner="group:finance"),
        kb_access.AccessChange(visibility="nobody"),
        kb_access.AccessChange(add_members=["a@x.org"], remove_members=["A@x.org"]),
    ):
        with pytest.raises(InvalidRequest):
            kb_access.set_access(context, "kb-dev", change)
    entry = _entry(context, "kb-dev")
    assert entry["visibility"] == "everyone" and entry["members"] == []


def test_handing_it_over_moves_who_may_change_it(context) -> None:
    with _As("ana@example.com", "Contributor"):
        kb_service.create(context, kb_service.CreateRequest(name="kb-dev", visibility="owner"))
        assert _entry(context, "kb-dev")["can_change"] is True
        handed = kb_access.set_access(
            context, "kb-dev", kb_access.AccessChange(owner="dana@example.com")
        )
    # Owner only, and ana is no longer the owner: it is out of her sight.
    assert handed == {"id": "kb-dev", "hidden_from_you": True}
    with _As("dana@example.com", "Contributor"):
        entry = kb_access.set_access(
            context, "kb-dev", kb_access.AccessChange(visibility="everyone")
        )
        assert entry["owner"] == "dana@example.com" and entry["can_change"] is True
    with _As("ana@example.com", "Contributor"):
        assert _entry(context, "kb-dev")["can_change"] is False
        with pytest.raises(PermissionDenied):
            kb_access.set_access(context, "kb-dev", kb_access.AccessChange(visibility="owner"))


def test_the_configured_knowledge_base_is_changed_as_region_access(context) -> None:
    with pytest.raises(ServiceError):
        kb_access.set_access(
            context,
            context.config.knowledge_base_id,
            kb_access.AccessChange(visibility="owner"),
        )


def test_an_admin_sees_each_person_and_what_they_can_open(context) -> None:
    configured = context.config.knowledge_base_id
    access_grants.upsert(
        context.state,
        kb_id=configured,
        kind=access_grants.USER,
        tenant_id="",
        key="bo@example.com",
        role="Reader",
        granted_by="test",
        email="bo@example.com",
    )
    with _As("ana@example.com", "Admin"):
        kb_service.create(context, kb_service.CreateRequest(name="kb-shared"))
        kb_access.set_access(
            context,
            "kb-shared",
            kb_access.AccessChange(visibility="members", add_members=["cy@example.com"]),
        )
        kb_service.create(context, kb_service.CreateRequest(name="kb-dev"))
        people = {p["person"]: p for p in kb_access.access_map(context)["people"]}
    assert set(people["bo@example.com"]["knowledge_bases"]) == {configured, "kb-dev"}
    assert people["cy@example.com"]["knowledge_bases"] == ["kb-shared"]
    assert people["cy@example.com"]["needs_region_access"] is True
    with _As("bo@example.com", "Reader"):
        assert kb_access.access_map(context)["people"] is None


def test_http_and_mcp_give_the_same_map(loaded_config) -> None:
    kb_scope.invalidate()
    client = TestClient(create_app(config=loaded_config))
    made = client.post("/knowledge-bases", json={"name": "kb-shared"})
    assert made.status_code == 200, made.text
    changed = client.put(
        "/knowledge-bases/kb-shared/access",
        json={"visibility": "members", "add_members": ["bo@example.com"]},
    )
    assert changed.status_code == 200, changed.text
    assert [m["member"] for m in changed.json()["members"]] == ["bo@example.com"]
    over_http = client.get("/knowledge-bases/access").json()

    tools = PheasantTools(loaded_config)
    over_mcp = tools.list_knowledge_bases(access=True)["access"]
    assert over_mcp == over_http
    one = tools.manage_knowledge_base("kb-shared", "access")["knowledge_base"]
    assert one == next(e for e in over_http["knowledge_bases"] if e["id"] == "kb-shared")

    refused = client.put(
        f"/knowledge-bases/{loaded_config.knowledge_base_id}/access",
        json={"visibility": "owner"},
    )
    assert refused.status_code >= 400
    kb_scope.invalidate()
