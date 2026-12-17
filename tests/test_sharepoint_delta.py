"""Delta pages never promote partial work or send tokens to another host."""

import pytest

from pheasant.connectors import graph_client, sharepoint_delta


def test_delta_resumes_and_resets_without_mutating_committed(monkeypatch):
    base = "https://graph.microsoft.com/v1.0/"
    old = {"drive_id": "drive", "delta_link": base + "old", "items": {"old": {"id": "old"}}}
    stages = []
    calls = []

    def request(method, url, token):
        calls.append(url)
        if url == base + "old":
            raise graph_client.GraphError(410, "gone", "expired")
        if url.endswith("/root/delta"):
            return {"value": [{"id": "new", "name": "a"}], "@odata.nextLink": base + "page2"}
        if url == base + "page2":
            raise OSError("disconnected")
        raise AssertionError(url)

    monkeypatch.setattr(graph_client, "request", request)
    with pytest.raises(OSError):
        sharepoint_delta.collect("secret", "drive", old, None, stages.append)
    assert old["items"] == {"old": {"id": "old"}} and old["delta_link"] == base + "old"
    assert stages[-1]["next"] == base + "page2" and "new" in stages[-1]["items"]

    monkeypatch.setattr(
        graph_client,
        "request",
        lambda *args: {
            "value": [{"id": "new", "permissions": []}],
            "@odata.deltaLink": base + "done",
        },
    )
    result = sharepoint_delta.collect("secret", "drive", old, stages[-1], stages.append)
    assert result["items"]["new"]["name"] == "a"
    assert result["items"]["new"]["permissions"] == []
    assert result["delta_link"] == base + "done"
    with pytest.raises(ValueError):
        graph_client.graph_url("https://graph.microsoft.com.evil.test/v1.0/next")


def test_drive_root_delta_checkpoint_and_unchanged_items(monkeypatch, tmp_path):
    from pheasant.config.schema import PluginSourceType, SourceConfig
    from pheasant.connectors.sharepoint import SharePointConnector
    from pheasant.persistence.state_store import StateStore
    from tests.conftest import seed_source

    monkeypatch.setenv("PHEASANT_SHAREPOINT_DELTA", "1")
    state = StateStore()
    seed_source(state, "sp")
    source = SourceConfig(name="sp", type=PluginSourceType("sharepoint"), path=tmp_path)
    connector = SharePointConnector(source, state)
    connector.begin_sync("incremental")
    pages = [
        {
            "value": [
                {
                    "id": "one",
                    "name": "a.md",
                    "file": {},
                    "cTag": "v1",
                    "parentReference": {"path": "/drives/drive/root:"},
                }
            ],
            "@odata.deltaLink": "https://graph.microsoft.com/v1.0/delta-one",
        },
        {"value": [], "@odata.deltaLink": "https://graph.microsoft.com/v1.0/delta-two"},
    ]
    monkeypatch.setattr(graph_client, "request", lambda *args: pages.pop(0))
    try:
        first = list(connector._drive_files("secret", {"id": "drive"}, "", "Docs"))
        assert [item.relative_path for item in first] == ["Docs/a.md"]
        cursor, watermark = connector.checkpoint_from_items(first)
        connector.set_checkpoint(cursor, watermark)
        connector.begin_sync("incremental")
        second = list(connector._drive_files("secret", {"id": "drive"}, "", "Docs"))
        assert [(item.relative_path, item.sha256) for item in second] == [
            (first[0].relative_path, first[0].sha256)
        ]
        cursor, watermark = connector.checkpoint_from_items(second)
        watermark["read_failures"] = 1
        connector.set_checkpoint(cursor, watermark)
        assert state.get_source_checkpoint("sp")["cursor"]["drive_delta"]["drive"][
            "delta_link"
        ].endswith("delta-one")
    finally:
        state.close()
