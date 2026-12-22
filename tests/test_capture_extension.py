from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("pheasant_capture")

from pheasant_capture import watch  # noqa: E402
from pheasant_capture.permissions import AGENT_TOOLS, HTTP, MCP  # noqa: E402
from pheasant_capture.schema import PRIVATE_TABLES  # noqa: E402

from pheasant.extensions import installed_extensions  # noqa: E402
from pheasant.mcp_server import profiles  # noqa: E402


def test_capture_loads_beside_gtm_and_workplace() -> None:
    found = {extension.id: extension for extension in installed_extensions()}
    assert {"capture", "gtm", "workplace"} <= set(found)
    capture = found["capture"]
    assert set(capture.mcp_permissions) == set(MCP)
    assert set(capture.http_permissions) == set(HTTP)
    assert capture.telemetry and capture.activity and capture.migrations
    assert [c.name for c in capture.commands] == ["capture"]
    assert capture.skills[0].read().startswith("---\nname: pheasant-capture")
    assert dict(capture.private_tables) == PRIVATE_TABLES


def test_the_tools_are_on_the_agent_profile_and_their_own_endpoint() -> None:
    served = profiles.profiles()
    assert set(AGENT_TOOLS) <= served[profiles.AGENT].tools
    assert set(MCP) <= served["capture"].tools
    assert served["capture"].path == "/mcp/capture"


def test_capture_tables_carry_the_private_policy() -> None:
    from pheasant.persistence import private_scope

    assert set(PRIVATE_TABLES) <= set(private_scope.extension_tables())


def test_watch_submits_new_and_changed_files_once(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_bytes(b"# A\n\nOne.\n")
    (tmp_path / "skip.bin").write_bytes(b"\x00\x01")
    sent: list[dict] = []

    def post(body: dict) -> dict:
        sent.append(body)
        return {"path": body["url"], "version": len(sent)}

    watch.scan_once(tmp_path, post)
    watch.scan_once(tmp_path, post)
    assert len(sent) == 1 and sent[0]["origin"] == "added" and "markdown" in sent[0]
    (tmp_path / "a.md").write_bytes(b"# A\n\nTwo.\n")
    (tmp_path / "b.html").write_bytes(b"<p>Bee</p>")
    watch.scan_once(tmp_path, post)
    assert [Path(s["url"]).name for s in sent[1:]] == ["a.md", "b.html"]
    assert "html" in sent[2]
    assert json.loads((tmp_path / watch.STATE_FILE).read_bytes())
