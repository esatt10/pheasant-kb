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
