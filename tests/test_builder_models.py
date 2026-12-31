from __future__ import annotations

from typing import Any

import pytest

from pheasant.security.authorization import PermissionDenied, require_builder
from pheasant.security.identity import Identity, bind_identity, reset_identity
from tests.test_composed_kb_reads import Region as Region
from tests.test_composed_kb_reads import region  # noqa: F401


def _save(region: Region, name: str, expression: dict[str, Any], revision: int, key: str) -> Any:  # noqa: F811
    headers = region.headers("shared", "engineering")
    body = {"changes": {name: expression}, "expected": {name: revision}, "idempotency_key": key}
    client = region.as_("shared")
    planned = client.post("/scope-plans", headers=headers, json=body)
    if planned.status_code != 200:
        return planned
    plan = planned.json()
    return client.post(
        f"/scope-plans/{plan['plan_id']}/apply",
        headers=headers,
        json={**body, "preview_token": plan["token"]},
    )


def _rules(*rules: tuple[bool, dict[str, Any]]) -> dict[str, Any]:
    return {
        "type": "union",
        "items": [
            {
                "type": "rules",
                "rules": [{"include": keep, "selector": selector} for keep, selector in rules],
            }
        ],
    }


def _leaf(kb: str) -> dict[str, Any]:
    return {"type": "leaf", "kb": kb}


def _found(region: Region, name: str, query: str) -> set[str]:  # noqa: F811
    answer = region.as_("shared").post(
        "/search", headers=region.headers("shared", name), json={"query": query, "mode": "text"}
    )
    assert answer.status_code == 200, answer.text
    return {hit["node_id"] for hit in answer.json()["results"]}


def test_a_built_knowledge_base_is_edited_in_place_and_reads_what_it_now_holds(
    region: Region,  # noqa: F811
) -> None:
    client = region.as_("shared")
    headers = region.headers("shared", "engineering")
    assert _save(region, "launch", _rules((True, _leaf("engineering"))), 0, "a").status_code == 200
    model = client.get("/builder/models", headers=headers).json()["models"][0]
    assert (model["id"], model["revision"]) == ("launch", 1)
    assert model["expression"] == _rules((True, _leaf("engineering")))
    assert _found(region, "launch", "engineeringnote1") == {"engineering-1"}
    assert _found(region, "launch", "deliveryplan1") == set()

    dropped = {
        "type": "files",
        "input": _leaf("engineering"),
        "files": [
            {"id": "engineering-1", "source": "engineering~docs", "path": "notes/engineering-1.md"}
        ],
    }
    edited = _rules((True, _leaf("engineering")), (True, _leaf("delivery")), (False, dropped))
    saved = _save(region, "launch", edited, 1, "b")
    assert saved.status_code == 200 and saved.json()["revisions"] == {"launch": 2}
    assert _found(region, "launch", "engineeringnote1") == set()
    assert _found(region, "launch", "engineeringnote2") == {"engineering-2"}
    assert _found(region, "launch", "deliveryplan1") == {"delivery-1"}

    stale = _save(region, "launch", _rules((True, _leaf("delivery"))), 1, "c")
    assert stale.status_code == 400 and "revision conflict" in stale.text


@pytest.mark.parametrize("name", ["Launch Plan", "launch_plan", "ab", "engineering", "kb"])
def test_a_name_the_rest_of_the_region_could_not_open_is_refused(
    region: Region,  # noqa: F811
    name: str,
) -> None:
    refused = _save(region, name, _rules((True, _leaf("delivery"))), 0, f"k-{name}")
    assert refused.status_code == 400, refused.text
    assert "cannot name" in refused.text or "already exists" in refused.text


def test_a_built_knowledge_base_can_be_deleted_and_its_sources_stay(
    region: Region,  # noqa: F811
) -> None:
    client = region.as_("shared")
    headers = region.headers("shared", "engineering")
    assert _save(region, "launch", _rules((True, _leaf("engineering"))), 0, "a").status_code == 200
    ref = {"type": "union", "items": [{"type": "ref", "id": "launch"}]}
    assert _save(region, "wider", ref, 0, "b").status_code == 200
    held = client.delete("/builder/models/launch?expected=1", headers=headers)
    assert held.status_code == 400 and "wider" in held.text
    assert client.delete("/builder/models/wider?expected=1", headers=headers).status_code == 200
    assert client.delete("/builder/models/launch?expected=7", headers=headers).status_code == 400
    assert client.delete("/builder/models/launch?expected=1", headers=headers).status_code == 200
    assert client.get("/builder/models", headers=headers).json()["models"] == []
    listed = client.get("/knowledge-bases", headers=headers).json()["knowledge_bases"]
    assert {"engineering", "delivery"} <= {row["id"] for row in listed}
    assert "launch" not in {row["id"] for row in listed}
    count = region.state.rows("SELECT count(*) AS n FROM artifacts")[0]["n"]
    assert int(count) >= 4


def test_a_model_belongs_to_the_person_who_made_it(region: Region) -> None:  # noqa: F811
    assert _save(region, "launch", _rules((True, _leaf("engineering"))), 0, "a").status_code == 200
    other = region.as_("entra")
    headers = region.headers("entra", "engineering")
    assert other.get("/builder/models", headers=headers).json()["models"] == []
    assert other.delete("/builder/models/launch?expected=1", headers=headers).status_code == 400


SPLIT = {"id": "mine", "target_id": "part", "source": "engineering~docs", "folder": "notes"}


def test_a_reader_opens_what_it_has_and_builds_changes_and_deletes_nothing(
    region: Region,  # noqa: F811
) -> None:
    claims = region.issuer.claims
    assert region.compose("entra", "mine").status_code == 200
    client = region.as_("entra")
    reader = {
        **region.headers("shared", "engineering"),
        "Authorization": "Bearer " + region.issuer.sign(claims(roles=["Reader"])),
    }
    key = {"idempotency_key": "r"}
    change = {"changes": {"new": _leaf("engineering")}, "expected": {"new": 0}, **key}
    union = {"id": "new", "origins": ["engineering", "delivery"], **key}
    promote = {"expected_generation": 1, "promotion_id": "p"}
    for method, path, body in (
        ("POST", "/scope-plans", change),
        ("POST", "/scope-plans/union", union),
        ("POST", "/scope-plans/split", {**SPLIT, "expected": 1, **key}),
        ("POST", "/scope-plans/x/apply", {**change, "preview_token": "t"}),
        ("POST", "/scope-operations/x/undo", key),
        ("DELETE", "/builder/models/mine?expected=1", None),
        ("POST", "/pilot/tasks/t/promotion-preview", {**promote, "target_id": "new"}),
        ("POST", "/pilot/tasks/t/promotion-apply", {**promote, "preview_token": "t"}),
    ):
        refused = client.request(method, path, headers=reader, json=body)
        assert refused.status_code == 403, (path, refused.text)
        assert refused.json()["permission"] == "sources.manage", path
    held = client.get("/builder/models", headers=reader).json()["models"]
    assert [one["id"] for one in held] == ["mine"]
    found = client.post(
        "/search",
        headers={**reader, "x-pheasant-knowledge-base": "mine"},
        json={"query": "engineeringnote1", "mode": "text"},
    )
    assert found.status_code == 200 and found.json()["results"]


def test_only_the_local_sign_in_builds_without_the_contributor_role() -> None:
    for method, roles, allowed in (
        ("local_session", ("Reader",), True),
        ("personal_key", ("Reader",), False),
        ("entra_token", ("Reader",), False),
        ("entra_token", ("Contributor",), True),
    ):
        bound = bind_identity(Identity("ana", method, roles=roles))
        try:
            if allowed:
                require_builder()
            else:
                with pytest.raises(PermissionDenied):
                    require_builder()
        finally:
            reset_identity(bound)
