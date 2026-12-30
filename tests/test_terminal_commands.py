from __future__ import annotations

import io
import json
import re
import stat
import sys
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from pheasant import cli
from pheasant.config.schema import PheasantConfig
from pheasant.terminal import catalog, commands, flags, wire
from pheasant.terminal.catalog import Tool
from tests.conftest import REPO_ROOT

pytest.importorskip("mcp")
pytestmark = pytest.mark.module_database

SPAN = '{"type":"otel.span"'
SURFACE = json.loads(
    (REPO_ROOT / "tests" / "fixtures" / "mcp_surface.json").read_text(encoding="utf-8")
)
NAMES = ("PHEASANT_PERSONAL_KEY", "PHEASANT_API_TOKEN", "PHEASANT_URL", "PHEASANT_REGION_URL")


@pytest.fixture(autouse=True)
def alone(tmp_path, monkeypatch):
    for name in (*NAMES, "PHEASANT_KNOWLEDGE_BASE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PHEASANT_CONFIG_HOME", str(tmp_path / "home"))


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    import uvicorn

    from pheasant.api.app import create_app

    root = tmp_path_factory.mktemp("terminal")
    docs = root / "docs"
    docs.mkdir()
    (docs / "pump.md").write_text("# Pump\n\nThe bilge pump takes a 40 amp fuse.\n", "utf-8")
    with pytest.MonkeyPatch.context() as patched:
        patched.setenv("PHEASANT_API_TOKEN", "admin-test-token")
        patched.setenv("READER_TEST_TOKEN", "reader-test-token")
        config = PheasantConfig.model_validate(
            {
                "pheasant": {
                    "name": "harbor",
                    "defaults": "standalone",
                    "state_path": str(root / "state"),
                    "exports_path": str(root / "exports"),
                },
                "security": {
                    "api_auth": {
                        "token_env": "PHEASANT_API_TOKEN",
                        "role_tokens": {"READER_TEST_TOKEN": "Reader"},
                    }
                },
                "sources": [{"name": "files", "type": "document_folder", "path": str(docs)}],
            }
        )
        config.artifacts.index_on_save = False
        app = create_app(config, config_path=str(root / "pheasant.yaml"))
        app.state.engine.sync_source("files")
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        ends = time.monotonic() + 60
        while not server.started and time.monotonic() < ends:
            time.sleep(0.02)
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
        server.should_exit = True
        thread.join(timeout=30)
        app.state.engine.close()


@pytest.fixture
def region(served, monkeypatch):
    monkeypatch.setenv("PHEASANT_REGION_URL", served)
    monkeypatch.setenv("PHEASANT_PERSONAL_KEY", "admin-test-token")
    return served


def run(capsys, *argv):
    code = cli.main([str(one) for one in argv])
    told = capsys.readouterr()
    said = [one for one in told.out.splitlines(True) if not one.startswith(SPAN)]
    return code, "".join(said), told.err


def test_a_search_prints_for_a_person_and_as_json_for_a_program(region, capsys):
    code, out, _ = run(capsys, "search", "bilge pump fuse", "--kb", "harbor")
    assert code == 0
    assert "pump.md" in out and "40 amp fuse" in out
    code, out, _ = run(capsys, "search", "bilge pump fuse", "--max-results", 1, "--json")
    assert code == 0 and json.loads(out)["results"][0]["relative_path"] == "pump.md"
    code, out, _ = run(capsys, "search", "bilge pump fuse", "--field", "results.0.relative_path")
    assert (code, out.strip()) == (0, "pump.md")


def test_a_document_is_read_as_its_text(region, capsys):
    code, out, _ = run(capsys, "read", "pump.md", "--kb", "harbor")
    assert code == 0 and "The bilge pump takes a 40 amp fuse." in out
    assert not out.lstrip().startswith("{")


def test_any_tool_runs_by_its_name_and_says_what_it_takes(region, capsys):
    code, out, _ = run(capsys, "describe-source", "files", "--kb", "harbor", "--json")
    assert code == 0 and json.loads(out)["source"]["name"] == "files"
    with pytest.raises(SystemExit) as ended:
        cli.main(["describe-source", "--help"])
    assert ended.value.code == 0
    told = capsys.readouterr().out
    assert "--source-name" in told and "SOURCE_NAME" in told and "--principal" not in told


def test_every_tool_the_region_serves_has_a_command(region, capsys):
    code, out, _ = run(capsys, "tools", "--json")
    offered = {one["command"] for one in json.loads(out)}
    assert code == 0
    built_in = {n.replace("_", "-") for n in SURFACE["agent"]["tools"]} & {
        n.replace("_", "-") for n in SURFACE["all"]["tools"]
    }
    assert {"search-context", "ask-knowledge-base", "manage-media", "read-document"} <= offered
    assert len(offered) > 200 and len(built_in - offered) < len(built_in)
    code, out, _ = run(capsys, "tools", "audit", "event")
    assert code == 0 and "list-audit-events" in out and "search-context" not in out


@pytest.mark.parametrize("name", sorted(SURFACE["all"]["tools"]))
def test_every_tool_makes_a_command_with_help(name):
    held = SURFACE["all"]["tools"][name]
    tool = Tool(name, held["description"], held["inputSchema"], True, "/mcp/workspace")
    parser = flags.parser_for(tool, f"pheasant {tool.command}")
    assert parser.format_help()
    options = {option for action in parser._actions for option in action.option_strings}
    for field in tool.fields:
        assert f"--{field.replace('_', '-')}" in options or f"--tool-{field}" in options, field


def test_no_tool_hides_behind_a_command_that_runs_on_the_server(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    listed = re.search(r"\{([a-z0-9,-]+)\}", capsys.readouterr().out)
    local = set(listed.group(1).split(","))
    tools = {name.replace("_", "-") for name in SURFACE["all"]["tools"]}
    assert not (local & (tools | set(commands.SHORT) | set(commands.OWN)))


def test_shortcuts_name_tools_and_options_that_exist():
    for word, short in commands.SHORT.items():
        held = SURFACE["all"]["tools"][short.tool]["inputSchema"]["properties"]
        assert set(short.places) <= set(held), word


def test_files_go_up_and_the_wait_ends_when_they_are_found(region, capsys, tmp_path):
    folder = tmp_path / "notes"
    (folder / "deep").mkdir(parents=True)
    (folder / "deep" / "winch.txt").write_text("The stern winch weighs 91 kilograms.", "utf-8")
    (folder / ".hidden").write_text("no", "utf-8")
    code, out, err = run(capsys, "upload", folder, "--source", "sent", "--wait", "words", "--json")
    assert code == 0, err
    held = json.loads(out)
    assert [one["filename"] for one in held["stored"]] == ["notes/deep/winch.txt"]
    assert held["visibility"]["visible"]
    code, out, _ = run(capsys, "search", "stern winch weight", "--field", "results.0.summary")
    assert code == 0 and "91 kilograms" in out


def test_a_source_goes_by_its_short_name_whatever_the_refusal_says():
    place = SimpleNamespace(knowledge_base="harbor")
    given = {"source_name": "notes", "knowledge_base": "harbor"}
    for says in ("Unknown source: notes", "There is no source notes"):
        assert commands._full_name(place, given, says)["source_name"] == "harbor~notes"
    assert commands._full_name(place, given, "The source is busy") is None


def test_a_file_in_an_answer_is_written_whole(region, capsys, tmp_path):
    out = tmp_path / "all.zip"
    code, told, err = run(capsys, "export-source", "files", "--kb", "harbor", "-o", out)
    assert (code, told) == (0, ""), err
    with zipfile.ZipFile(out) as held:
        assert any(name.endswith("pump.md") for name in held.namelist())


def test_any_route_can_be_called(region, capsys, tmp_path):
    code, out, _ = run(capsys, "api", "GET", "sources", "--field", "0.name")
    assert (code, out.strip()) == (0, "files")
    code, out, _ = run(capsys, "api", "/documents", "-q", "source_name=files", "--json")
    assert code == 0 and "pump.md" in out
    body = json.dumps({"query": "fuse", "max_results": 1})
    code, out, _ = run(capsys, "api", "POST", "search", "--body", body)
    assert code == 0 and "pump.md" in out
    code, out, _ = run(capsys, "api", "--list", "media", "still")
    assert code == 0 and "/media/still" in out
    kept = tmp_path / "routes.json"
    code, out, _ = run(capsys, "api", "GET", "openapi.json", "--out", kept)
    assert (code, out) == (0, "") and json.loads(kept.read_text("utf-8"))["paths"]


def test_a_reader_is_refused_a_change_and_may_still_search(region, capsys, monkeypatch):
    monkeypatch.setenv("PHEASANT_PERSONAL_KEY", "reader-test-token")
    code, out, _ = run(capsys, "search", "bilge pump fuse")
    assert code == 0 and "pump.md" in out
    for expected, *argv in (
        (wire.USAGE, "remove-source", "files", "--kb", "harbor"),
        (wire.REFUSED, "api", "DELETE", "sources/files"),
        (wire.REFUSED, "api", "POST", "sync"),
    ):
        code, out, err = run(capsys, *argv)
        assert (code, out) == (expected, ""), argv
        assert err.strip() and "reader-test-token" not in err
    monkeypatch.setenv("PHEASANT_PERSONAL_KEY", "admin-test-token")
    code, out, _ = run(capsys, "api", "GET", "sources", "--field", "0.name")
    assert (code, out.strip()) == (0, "files")


def test_each_problem_has_its_own_exit_code(region, capsys, monkeypatch):
    assert run(capsys, "describe-source", "nope", "--kb", "harbor")[0] == wire.REFUSED
    code, _, err = run(capsys, "serch", "x")
    assert code == wire.USAGE and "search" in err
    code, _, err = run(capsys, "search", "x", "--max-results", "lots")
    assert code == wire.USAGE and "a whole number" in err
    code, _, err = run(capsys, "search", "x", "--no-such-option")
    assert code == wire.USAGE and "no-such-option" in err
    code, _, err = run(capsys, "describe-source", "--kb", "harbor")
    assert code == wire.USAGE and "--source-name" in err
    monkeypatch.setenv("PHEASANT_PERSONAL_KEY", "wrong-key")
    code, _, err = run(capsys, "search", "x")
    assert code == wire.SIGN_IN and "wrong-key" not in err
    monkeypatch.setenv("PHEASANT_REGION_URL", "http://127.0.0.1:9")
    code, _, err = run(capsys, "search", "x")
    assert code == wire.UNREACHED and "PHEASANT_REGION_URL" in err


def test_options_come_from_files_pipes_and_json(region, capsys, monkeypatch, tmp_path):
    said = tmp_path / "question.txt"
    said.write_text("bilge pump fuse", "utf-8")
    field = ("--field", "results.0.relative_path")
    code, out, _ = run(capsys, "search", "--file", f"query={said}", *field)
    assert (code, out.strip()) == (0, "pump.md")
    piped = io.TextIOWrapper(io.BytesIO(json.dumps({"query": "bilge pump fuse"}).encode()))
    monkeypatch.setattr(sys, "stdin", piped)
    code, out, _ = run(capsys, "search", "--args", "-", *field)
    assert (code, out.strip()) == (0, "pump.md")
    assert run(capsys, "search", "--args", "[1]")[0] == wire.USAGE


def test_a_kept_key_works_only_where_it_was_given(served, capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("admin-test-token\n"))
    code, out, err = run(capsys, "login", served, "--kb", "harbor", "--key-stdin")
    assert code == 0 and "admin-test-token" not in out + err
    held = wire.settings_folder() / "region.json"
    if sys.platform != "win32":
        assert stat.S_IMODE(held.stat().st_mode) == 0o600
    code, out, _ = run(capsys, "describe-source", "files", "--field", "source.name")
    assert (code, out.strip()) == (0, "files")
    assert wire.region("http://127.0.0.1:9").key == ""
    kept = [p.read_text("utf-8") for p in wire.settings_folder().rglob("*.json") if p != held]
    assert kept and not any("admin-test-token" in one for one in kept)
    assert run(capsys, "logout")[0] == 0 and not held.exists()
    assert run(capsys, "search", "x", "--region", served)[0] == wire.SIGN_IN


def test_a_key_that_does_not_work_is_not_kept(served, capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("wrong\n"))
    assert run(capsys, "login", served, "--key-stdin")[0] == wire.SIGN_IN
    assert not (wire.settings_folder() / "region.json").exists()


@pytest.mark.parametrize("address", ["http://example.com", "http://8.8.8.8:8765"])
def test_a_key_never_crosses_the_internet_unencrypted(address):
    with pytest.raises(wire.Failed) as refused:
        wire.send(wire.Region(address, "secret-key"), "GET", "/sources")
    assert refused.value.code == wire.USAGE and "secret-key" not in refused.value.says


def test_a_redirect_never_carries_the_key_elsewhere():
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen: list[str] = []

    class Moved(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/stolen")
            self.end_headers()

        def log_message(self, *_args):
            return None

    server = HTTPServer(("127.0.0.1", 0), Moved)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        place = wire.Region(f"http://127.0.0.1:{server.server_port}", "key")
        with pytest.raises(wire.Failed) as refused:
            wire.ask(place, "GET", "/sources")
    finally:
        server.shutdown()
        server.server_close()
    assert refused.value.code == wire.UNREACHED and seen == ["/sources"]


def test_addresses_are_read_the_way_people_write_them():
    assert wire.clean_url("127.0.0.1:8766/") == "http://127.0.0.1:8766"
    assert wire.clean_url("kb.example.com") == "https://kb.example.com"
    assert wire.clean_url("https://kb.example.com/mcp") == "https://kb.example.com"
    for wrong in ("ftp://kb.example.com", "https://me:word@kb.example.com"):
        with pytest.raises(wire.Failed):
            wire.clean_url(wrong)


def test_a_command_line_call_is_counted_as_the_command_line():
    from pheasant.telemetry.surface import Surface, resolve_http

    assert resolve_http("/mcp/", {"x-pheasant-modality": "cli"})[0] is Surface.CLI
    assert resolve_http("/mcp/", {"x-pheasant-modality": "ui"})[0] is Surface.MCP
    assert resolve_http("/mcp/", {})[0] is Surface.MCP


def test_the_command_list_is_asked_for_again_when_a_command_is_new(monkeypatch):
    place = wire.Region("http://127.0.0.1:1", "k")
    asked: list[int] = []

    def fetched(_place):
        asked.append(1)
        name = "old_one" if len(asked) == 1 else "new_one"
        return [Tool(name, "", {"properties": {}}, True, "/mcp/workspace")]

    monkeypatch.setattr(catalog, "_fetched", fetched)
    assert catalog.find(place, "old-one").name == "old_one"
    assert catalog.find(place, "old-one") and len(asked) == 1
    assert catalog.find(place, "new-one").name == "new_one" and len(asked) == 2


TABLE_ROW = re.compile(r"^\| (?!Capability|---)(.+?) \|$")

A2A_SAYS = {"at once", "with your approval", "some with your approval", "—"}


def test_the_interface_table_leaves_no_feature_out_of_the_command_line():
    text = (Path(REPO_ROOT) / "docs/reference/interfaces.md").read_text(encoding="utf-8")
    tools = set(SURFACE["all"]["tools"]) | set(SURFACE["me"]["tools"])
    missing, unknown, rows = [], set(), 0
    for line in text.splitlines():
        found = TABLE_ROW.match(line)
        if not found:
            continue
        cells = [one.strip() for one in re.split(r"(?<!\\)\|", found.group(1))]
        if len(cells) != 6:
            continue
        if cells[1] == "—":
            missing.append(cells[0])
        for said in re.findall(r"`pheasant ([a-z][a-z0-9-]*)", cells[1]):
            if said.replace("-", "_") in tools or said in commands.SHORT or said in commands.OWN:
                continue
            unknown.add(said)
        named = set(re.findall(r"`([a-z]+(?:_[a-z]+)+)`", cells[4])) - tools
        assert not named - {"sync_now", "source_type", "chunk_id"}, (cells[0], named)
        by_name = {one for one in re.findall(r"`([a-z_]+)`", cells[4]) if one in tools}
        assert (cells[5] != "—") is bool(by_name), cells[0]
        assert cells[5] in A2A_SAYS, cells
        rows += 1
    assert not missing, missing
    assert rows > 80
    local = {
        "setup", "validate", "config", "doctor", "egress", "compose-env", "client-config",
        "sync", "repair", "scan", "brief", "eval", "readiness", "queue",
    }  # fmt: skip
    assert unknown <= local, unknown - local
