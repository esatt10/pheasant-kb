from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pheasant.api.app import create_app
from pheasant.config.schema import PheasantConfig
from pheasant.mcp_server.tools import PheasantTools
from pheasant.persistence import change_events, reliance
from pheasant.security.identity import ENTRA_SSO, Identity, bind_identity, reset_identity
from pheasant.services import artifacts, briefs, changes, findings, watch_notices
from pheasant.services import reliance as service
from tests.fake_realtime import serve, stop
from tests.feed import until

pytestmark = pytest.mark.module_database


@pytest.fixture(scope="module")
def region(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    root = tmp_path_factory.mktemp("reliance")
    folder = root / "workspace" / "docs"
    folder.mkdir(parents=True)
    (folder / "refunds.md").write_text("# Refunds\n\nRefunds take 90 days.\n", encoding="utf-8")
    (folder / "payroll.md").write_text("# Payroll\n\nPaid on Fridays.\n", encoding="utf-8")
    config = PheasantConfig.model_validate(
        {
            "pheasant": {
                "name": "shared",
                "state_path": str(root / "state"),
                "workspace_root": str(root / "workspace"),
                "exports_path": str(root / "exports"),
                "defaults": "standalone",
            },
            "server": {"host": "127.0.0.1"},
            "artifacts": {"index_on_save": False},
            "security": {"acl_enforced": True, "default_visibility": "public"},
            "sources": [
                {
                    "name": "docs",
                    "type": "markdown_folder",
                    "path": str(folder),
                    "include": ["**/*.md"],
                }
            ],
        }
    )
    tools = PheasantTools(config)
    tools.engine.sync_source("docs", "full")
    tools.engine.reload_graph()
    tools.folder = folder
    yield tools
    tools.engine.state.close()


def _save(tools: Any, who: str, scope: str = "org") -> str:
    return artifacts.save(
        tools.services,
        artifacts.SaveRequest(
            title=f"How long refunds take ({who}, {scope})",
            markdown="Refunds take 90 days [1].",
            citations=[{"index": 1, "source_id": "docs", "relative_path": "refunds.md"}],
            principal=who,
            scope=scope,
        ),
    )["id"]


def _used(tools: Any, who: str) -> dict[str, Any]:
    return service.who_relies_on(tools.services, "refunds.md", principal=who)


def test_everything_that_cites_a_page_is_named_to_those_who_may_open_it(region: Any) -> None:
    shared, private = _save(region, "ana"), _save(region, "ana", "user")
    note = findings.leave(
        region.services,
        findings.LeaveRequest(
            findings.parse(
                [
                    {
                        "text": "The 90 days start at delivery",
                        "evidence": [{"source": "docs", "path": "refunds.md"}],
                    }
                ]
            ),
            principal="ana",
        ),
    )["findings"][0]["id"]
    brief = briefs.build(region.services, briefs.BriefRequest("How refunds work", principal="ana"))
    ana = {item["id"]: item for item in _used(region, "ana")["used_by"]}
    assert {shared, private, note, brief["id"]} <= set(ana)
    assert ana[shared]["label"] == "Saved answer" and ana[shared]["yours"]
    reviewer = {item["id"] for item in _used(region, "ben")["used_by"]}
    assert {shared, note} <= reviewer and not {private, brief["id"]} & reviewer
    token = bind_identity(Identity("ben", ENTRA_SSO, roles=("Reader",)))
    try:
        reader = _used(region, "ben")
    finally:
        reset_identity(token)
    assert shared in {item["id"] for item in reader["used_by"]}
    assert not {private, note, brief["id"]} & {item["id"] for item in reader["used_by"]}
    assert reader["hidden"] >= 3
    artifacts.delete(region.services, private, principal="ana")
    assert private not in {item["id"] for item in _used(region, "ana")["used_by"]}


def test_a_changed_page_marks_what_relied_on_the_old_one(region: Any) -> None:
    saved = _save(region, "ana")
    assert not {i["id"]: i for i in _used(region, "ana")["used_by"]}[saved]["changed_since"]
    (region.folder / "refunds.md").write_text("# Refunds\n\nRefunds take 30 days.\n", "utf-8")
    region.engine.sync_source("docs", "incremental")
    assert {i["id"]: i for i in _used(region, "ana")["used_by"]}[saved]["changed_since"]


def test_work_saved_before_the_record_existed_is_filled_in_once(region: Any) -> None:
    saved = _save(region, "ana")
    region.state.execute("DELETE FROM reliance WHERE user_id=?", (saved,))
    region.state.execute("DELETE FROM pheasant_schema_meta WHERE key=?", (reliance.MARKER,))
    assert reliance.fill(region.state) >= 1
    assert saved in {item["id"] for item in _used(region, "ana")["used_by"]}
    assert reliance.fill(region.state) == 0


def test_a_notice_reaches_only_its_person_through_the_feed(region: Any) -> None:
    before = changes.list_changes(region.services, kinds=["watches"], principal="ana")["next"]
    watch_notices.about_agents(region.services, "ana", "job-1", "budget_most")
    mine = until(
        lambda: changes.list_changes(
            region.services, cursor=before, kinds=["watches"], principal="ana"
        )["changes"]
    )
    assert [change["kind"] for change in mine] == [change_events.NOTICE]
    others = changes.list_changes(
        region.services, cursor=before, kinds=["watches"], principal="ben"
    )["changes"]
    assert others == []


def test_both_surfaces_name_the_same_users(region: Any) -> None:
    _save(region, "ana")
    app = create_app(region.config)
    with TestClient(app, base_url="http://127.0.0.1") as http:
        by_id = http.get("/documents/refunds.md/reliance").json()
        full = http.get(f"/documents/{by_id['document']}/reliance").json()
        assert http.get("/documents/none.md/reliance").status_code == 404
    assert by_id["count"] == full["count"] >= 1
    assert full == service.who_relies_on(region.services, full["document"])


def test_a_subscriber_hears_about_a_changed_finding(region: Any) -> None:
    from mcp.client.client import Client

    note = findings.leave(
        region.services,
        findings.LeaveRequest(
            findings.parse(
                [
                    {
                        "text": "Refunds go through the API",
                        "evidence": [{"source": "docs", "path": "refunds.md"}],
                    }
                ]
            )
        ),
    )["findings"][0]
    uri = f"pheasant://findings/{note['id']}"

    async def listen(url: str) -> str:
        async with (
            Client(f"{url}/mcp/work") as client,
            client.listen(resource_subscriptions=[uri]) as heard,
        ):
            await asyncio.sleep(3)
            await asyncio.to_thread(
                findings.review, region.services, note["id"], "confirm", note["version"]
            )
            event = await asyncio.wait_for(heard.__anext__(), 15)
            return str(event.uri)

    server, serving, url = serve(create_app(region.config))
    try:
        assert asyncio.run(listen(url)) == uri
    finally:
        stop(server, serving)
