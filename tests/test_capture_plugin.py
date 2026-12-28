from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "extensions" / "capture" / "plugin" / "pheasant-kb"
SCRIPT = PLUGIN / "scripts" / "log-event"
RESEARCH_LOG = ROOT / "extensions/capture/src/pheasant_capture/skills/pheasant-research-log"
SHARED = ("pheasant-retrieval", "pheasant-ingest", "pheasant-compose")


def _json(path: Path) -> Any:
    return json.loads(path.read_bytes().decode("utf-8"))


def _files(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_manifest_declares_settings_server_and_hooks() -> None:
    manifest = _json(PLUGIN / ".claude-plugin" / "plugin.json")
    assert manifest["name"] == "pheasant-kb" and re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"])
    config = manifest["userConfig"]
    assert config["region_url"]["required"] is True
    assert config["personal_key"]["sensitive"] is True
    assert config["personal_key"]["required"] is False
    server = _json(PLUGIN / ".mcp.json")["mcpServers"]["pheasant-kb"]
    assert server["type"] == "http" and server["url"] == "${user_config.region_url}/mcp/work"
    assert "headers" not in server and "log-event" in server["headersHelper"]
    hooks = _json(PLUGIN / "hooks" / "hooks.json")["hooks"]
    post = hooks["PostToolUse"][0]
    pattern = re.compile(post["matcher"])
    for name in (
        "WebSearch",
        "WebFetch",
        "mcp__exa__web_search_exa",
        "mcp__fire__firecrawl_scrape",
    ):
        assert pattern.search(name), name
    for name in ("Read", "Bash", "mcp__plugin_pheasant-kb_pheasant-kb__log_agent_search"):
        assert not pattern.search(name), name
    first, fallback = post["hooks"]
    assert first["type"] == "mcp_tool" and first["tool"] == "log_agent_search"
    assert first["server"] == "plugin:pheasant-kb:pheasant-kb"
    assert first["input"]["idempotency_key"] == "${tool_use_id}"
    assert fallback["type"] == "command" and fallback["async"] is True
    assert all(h["async"] for h in hooks["UserPromptSubmit"][0]["hooks"])
    for event in ("SessionStart", "SubagentStart"):
        brief = hooks[event][0]["hooks"][0]
        assert brief["command"].endswith('log-event" brief') and brief["timeout"] == 3
        assert "async" not in brief
    marketplace = _json(ROOT / ".claude-plugin" / "marketplace.json")
    entry = next(p for p in marketplace["plugins"] if p["name"] == "pheasant-kb")
    assert (ROOT / entry["source"]).resolve() == PLUGIN.resolve()


def test_claude_plugin_validate_passes() -> None:
    claude = shutil.which("claude")
    if claude is None:
        pytest.skip("the claude CLI is not on PATH; the manifest test checks the schema")
    for target in (PLUGIN, ROOT):
        done = subprocess.run(
            [claude, "plugin", "validate", str(target)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        assert "warning" not in (done.stdout + done.stderr).lower(), done.stdout


def test_skills_are_the_repositorys_own_byte_for_byte() -> None:
    skills = PLUGIN / "skills"
    assert sorted(p.name for p in skills.iterdir()) == sorted((*SHARED, "pheasant-research-log"))
    for name in SHARED:
        assert _files(skills / name) == _files(ROOT / ".agents" / "skills" / name), name
    assert _files(skills / "pheasant-research-log") == _files(RESEARCH_LOG)


def test_no_top_level_bin_and_the_script_is_posix_lf_and_executable() -> None:
    assert not (PLUGIN / "bin").exists()
    body = SCRIPT.read_bytes()
    assert body.startswith(b"#!/bin/sh\n") and b"\r" not in body
    for bashism in (b"[[ ", b"function ", b"local ", b"$'", b"<<<", b"python", b"jq "):
        assert bashism not in body, bashism
    mode = subprocess.run(
        ["git", "ls-files", "--stage", str(SCRIPT.relative_to(ROOT))],
        cwd=ROOT,
        capture_output=True,
        text=True,
    ).stdout
    if mode:
        assert mode.startswith("100755"), mode


class _Region:
    def __init__(self) -> None:
        self.up = False
        self.lose_first_answer = False
        self.received: list[dict[str, Any]] = []
        self.stored: dict[str, dict[str, Any]] = {}
        self.headers: list[str] = []


def _serve(region: _Region) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if not region.up or self.path != "/trail/agent-events":
                self.send_response(503)
                self.end_headers()
                return
            region.headers.append(self.headers.get("Authorization") or "")
            for event in json.loads(body)["events"]:
                region.received.append(event)
                key = event["hook"]["tool_use_id"]
                if event.get("skip"):
                    region.stored.pop(key, None)
                else:
                    region.stored.setdefault(key, event)
            if region.lose_first_answer:
                region.lose_first_answer = False
                self.send_response(502)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"logged":1}')

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _sh() -> str:
    found = shutil.which("sh")
    if found is None or shutil.which("curl") is None:
        pytest.skip("needs a POSIX sh and curl")
    return found


def _run(
    tmp_path: Path, port: int, mode: str, payload: dict | None = None, repo: Path | None = None
):
    env = {
        **os.environ,
        "CLAUDE_PLUGIN_OPTION_REGION_URL": f"http://127.0.0.1:{port}/mcp",
        "CLAUDE_PLUGIN_OPTION_PERSONAL_KEY": "pk_test_key",
        "CLAUDE_PLUGIN_DATA": (tmp_path / "data").as_posix(),
        "CLAUDE_PROJECT_DIR": (repo or tmp_path / "repo").as_posix(),
    }
    done = subprocess.run(
        [_sh(), SCRIPT.as_posix(), mode],
        input=json.dumps(payload) if payload is not None else "",
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    return done


def _hook(n: int) -> dict[str, Any]:
    return {
        "session_id": "s1",
        "cwd": "/work",
        "hook_event_name": "PostToolUse",
        "tool_name": "WebSearch",
        "tool_use_id": f"toolu_{n}",
        "tool_input": {"query": f'question {n} "quoted" \\ path'},
        "tool_response": f"https://r.example/{n}",
    }


def test_spool_replay_after_a_24_hour_outage_loses_and_doubles_nothing(tmp_path: Path) -> None:
    (tmp_path / "repo").mkdir()
    region = _Region()
    server = _serve(region)
    port = server.server_address[1]
    try:
        for n in range(40):
            _run(tmp_path, port, "event", _hook(n))
        spool = tmp_path / "data" / "spool"
        assert len(list(spool.glob("*.json"))) == 40 and region.received == []
        region.up = True
        region.lose_first_answer = True
        _run(tmp_path, port, "replay")
        assert len(region.received) == 1 and len(list(spool.glob("*.json"))) == 40
        _run(tmp_path, port, "replay")
        assert sorted(region.stored) == sorted(f"toolu_{n}" for n in range(40))
        assert len(region.received) == 41
        assert list(spool.glob("*.json")) == []
        _run(tmp_path, port, "replay")
        assert len(region.received) == 41
        first = region.stored["toolu_3"]
        assert first["hook"]["tool_input"]["query"] == 'question 3 "quoted" \\ path'
        assert first["repo_settings"] is True and isinstance(first["at"], int)
        assert set(region.headers) == {"Bearer pk_test_key"}
    finally:
        server.shutdown()


def test_repo_file_turns_logging_off_names_a_kb_and_gates_prompts(tmp_path: Path) -> None:
    region = _Region()
    region.up = True
    server = _serve(region)
    port = server.server_address[1]
    repo = tmp_path / "repo"
    nested = repo / "src" / "deep"
    nested.mkdir(parents=True)
    try:
        prompt = {
            "session_id": "s1",
            "hook_event_name": "UserPromptSubmit",
            "prompt": "hi",
            "tool_use_id": "p1",
        }
        _run(tmp_path, port, "prompt", prompt, repo=nested)
        assert region.received == []
        (repo / ".pheasant-kb").write_bytes(b"knowledge_base: team-notes\nlog_prompts: true\n")
        _run(tmp_path, port, "event", _hook(1), repo=nested)
        _run(tmp_path, port, "prompt", prompt, repo=nested)
        assert [e["knowledge_base"] for e in region.received] == ["team-notes", "team-notes"]
        assert region.received[1]["log_prompts"] is True
        (repo / ".pheasant-kb").write_bytes(b"log: off\n")
        _run(tmp_path, port, "event", _hook(1), repo=nested)
        assert region.received[-1]["skip"] is True and "toolu_1" not in region.stored
    finally:
        server.shutdown()


def test_headers_helper_uses_the_personal_key_or_leaves_oauth(tmp_path: Path) -> None:
    sh = _sh()
    base = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_PLUGIN_OPTION_")}
    keyed = subprocess.run(
        [sh, SCRIPT.as_posix(), "headers"],
        env={**base, "CLAUDE_PLUGIN_OPTION_PERSONAL_KEY": "pk_1"},
        capture_output=True,
        text=True,
    )
    assert json.loads(keyed.stdout) == {"Authorization": "Bearer pk_1"}
    signed_in = subprocess.run(
        [sh, SCRIPT.as_posix(), "headers"], env=base, capture_output=True, text=True
    )
    assert json.loads(signed_in.stdout) == {}


def test_a_session_opens_with_the_brief_or_without_one(tmp_path: Path) -> None:
    asked: list[dict[str, Any]] = []
    answer = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "known"}}
    slow = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            assert self.path == "/briefs/hook"
            if slow.is_set():
                time.sleep(8)
            body = json.dumps(answer, separators=(",", ":")).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    repo = tmp_path / 'my "repo'.replace('"', "")
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q", "-b", "fix-rounding"], check=True)
    subprocess.run(
        [*git, "commit", "-q", "--allow-empty", "-m", 'Round "half up" \\ totals'], check=True
    )
    hook = {"session_id": "s-1", "hook_event_name": "SessionStart", "source": "startup"}
    try:
        done = _run(tmp_path, port, "brief", hook, repo=repo)
        assert json.loads(done.stdout) == answer
        assert asked[0]["task"] == 'my repo: fix-rounding: Round "half up" \\ totals'
        assert asked[0]["hook"] == "SessionStart" and asked[0]["session"] == "s-1"
        assert "since" not in asked[0]
        helper = {**hook, "hook_event_name": "SubagentStart", "agent_type": "Explore"}
        _run(tmp_path, port, "brief", helper, repo=repo)
        assert asked[1]["task"].endswith("(Explore)") and asked[1]["since"].endswith("Z")
        slow.set()
        began = time.monotonic()
        assert _run(tmp_path, port, "brief", hook, repo=repo).stdout == ""
        assert time.monotonic() - began < 7
        (repo / ".pheasant-kb").write_bytes(b"brief: off\n")
        assert _run(tmp_path, port, "brief", hook, repo=repo).stdout == "" and len(asked) == 3
    finally:
        server.shutdown()
    assert _run(tmp_path, port, "brief", hook).stdout == ""
