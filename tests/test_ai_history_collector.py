from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import zipfile
from argparse import Namespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("pheasant_capture")

from pheasant_capture.ai_history import agents, collector, disk  # noqa: E402
from pheasant_capture.ai_history.model import Batch  # noqa: E402
from pheasant_capture.ai_history.readers import HOOKS  # noqa: E402

KEY = "pk_made_up"


class Region:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str, Any]] = []
        self.code = 200
        region = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self) -> None:
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size) or b"null")
                region.calls.append((self.command, self.path, body))
                if region.code == 200 and self.path == "/trail/agent-events":
                    region.events += body["events"]
                stored = len((body or {}).get("events") or [])
                self.send_response(region.code)
                self.end_headers()
                self.wfile.write(json.dumps({"stored": stored, "tool_output": False}).encode())

            do_GET = do_POST = do_PUT = answer

            def log_message(self, *args: Any) -> None: ...

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def wait(self, count: int, seconds: float = 20) -> list[dict[str, Any]]:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            found = [e for e in self.events if e.get("hook")]
            if len(found) >= count:
                return found
            time.sleep(0.05)
        raise AssertionError(f"{len(self.events)} of {count} events arrived")


@pytest.fixture
def pc(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    base = home / ".pheasant-kb"
    for name in (".claude/projects", ".codex/sessions", ".gemini/antigravity/brain", ".gemini/tmp"):
        (home / name).mkdir(parents=True)
    (home / "AppData").mkdir()
    for name, value in {
        "HOME": home,
        "BASE": base,
        "CONFIG": base / "collector.json",
        "SPOOL": base / "spool",
        "SEEN": base / "history-seen.json",
        "LOCK": base / "spool.lock",
    }.items():
        monkeypatch.setattr(collector, name, str(value))
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("APPDATA", str(home / "AppData"))
    monkeypatch.setenv("PHEASANT_COLLECTOR_HOME", str(base))
    monkeypatch.setenv("PHEASANT_PERSONAL_KEY", KEY)
    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "PHEASANT_REGION_URL"):
        monkeypatch.delenv(name, raising=False)
    region = Region()
    yield home, region
    region.server.shutdown()


def options(region: Region, **more: Any) -> Namespace:
    given = {"only": None, "yes": True, "remove": False, "backfill": False}
    return Namespace(region=region.url, key_env="PHEASANT_PERSONAL_KEY", **{**given, **more})


def fire(product: str, hook: dict[str, Any]) -> tuple[str, float]:
    run = [sys.executable, "-I", "-S", str(agents.base() / "collector.py"), "hook", product]
    started = time.perf_counter()
    done = subprocess.run(run, input=json.dumps(hook).encode(), capture_output=True, timeout=30)
    assert done.returncode == 0
    return done.stdout.decode(), time.perf_counter() - started


def repo(home: Path, name: str = "harbour", settings: str = "") -> Path:
    root = home / "work" / name
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "config").write_text(
        f'[remote "origin"]\n\turl = https://someone:token@example.com/team/{name}.git\n'
    )
    (root / "CLAUDE.md").write_text("Use the short names.")
    if settings:
        (root / ".pheasant-kb").write_text(settings)
    return root


def test_setup_keeps_other_hooks_and_remove_leaves_none(pc, capsys) -> None:
    home, region = pc
    settings = home / ".claude" / "settings.json"
    other = {"type": "command", "command": "echo mine"}
    before = {"model": "x", "hooks": {"Stop": [{"hooks": [other]}]}}
    settings.write_text(json.dumps(before))
    assert agents.run(options(region)) == 0
    shown = capsys.readouterr().out
    assert KEY not in shown and "Codex" in shown and "Antigravity" in shown
    held = json.loads(settings.read_text())
    assert held["model"] == "x" and held["hooks"]["Stop"][0]["hooks"] == [other]
    assert set(held["hooks"]) == set(agents.EVENTS["claude-code"])
    assert region.calls[1][2]["products"]["claude-code"] is True
    assert agents.run(options(region)) == 0
    assert len(json.loads(settings.read_text())["hooks"]["Stop"]) == 2
    paths = agents.files()
    assert all(p.exists() for p in paths.values())
    assert agents.run(options(region, remove=True)) == 0
    assert json.loads(settings.read_text()) == before
    assert not any(p.exists() for n, p in paths.items() if n != "claude-code")
    assert not (agents.base() / "collector.json").exists()
    assert not (agents.base() / "collector.py").exists()


def test_no_answer_or_a_broken_file_changes_nothing(pc, monkeypatch, capsys) -> None:
    home, region = pc
    monkeypatch.setattr("builtins.input", lambda _q: "")
    assert agents.run(options(region, yes=False)) == 1
    assert not agents.base().exists()
    (home / ".claude" / "settings.json").write_text("{ // a note\n}")
    assert agents.run(options(region)) == 2
    assert (home / ".claude" / "settings.json").read_text() == "{ // a note\n}"
    assert not agents.base().exists()
    capsys.readouterr()


def test_a_hook_sends_what_it_says_and_no_file_bodies(pc) -> None:
    home, region = pc
    root = repo(home)
    agents.install(["claude-code"], region.url, KEY, False)
    common = {"session_id": "s1", "prompt_id": "p1", "cwd": str(root / "src")}
    fire("claude-code", {**common, "hook_event_name": "UserPromptSubmit", "prompt": "hello é"})
    tool = {"file_path": "src/a.py", "new_string": "PRIVATE BODY"}
    fire(
        "claude-code",
        {
            **common,
            "hook_event_name": "PostToolUse",
            "tool_name": "Edit",
            "tool_use_id": "u1",
            "tool_input": tool,
            "tool_response": {"content": "PRIVATE BODY"},
        },
    )
    sent = region.wait(2)
    assert "PRIVATE BODY" not in json.dumps(sent)
    asked = next(e for e in sent if e["hook"]["hook_event_name"] == "UserPromptSubmit")
    assert asked["hook"]["prompt"] == "hello é"
    assert asked["repo"]["remote"] == "example.com/team/harbour"
    assert asked["repo"]["name"] == "harbour"
    assert asked["repo"]["instructions"] == "Use the short names."
    used = next(e for e in sent if e["hook"]["hook_event_name"] == "PostToolUse")
    assert used["hook"]["tool_input"] == {"file_path": "src/a.py"}
    assert used["hook"]["tool_response"] == {"ok": True}
    deadline = time.monotonic() + 10
    while collector.waiting() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert collector.waiting() == []


def _unlocked() -> bool:
    deadline = time.monotonic() + 10
    while Path(collector.LOCK).exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    return not Path(collector.LOCK).exists()


def test_a_region_that_is_down_loses_nothing(pc) -> None:
    home, region = pc
    root = repo(home)
    region.code = 503
    agents.install(["codex"], region.url, KEY, False)
    for n in range(4):
        hook = {"session_id": "s", "turn_id": f"t{n}", "cwd": str(root)}
        fire("codex", {**hook, "hook_event_name": "UserPromptSubmit", "prompt": f"ask {n}"})
    _unlocked()
    assert len(collector.waiting()) >= 4 and region.events == []
    region.code = 200
    collector.flush(collector.load(collector.CONFIG, {}))
    asked = [e["hook"]["prompt"] for e in region.events if e.get("hook")]
    assert sorted(asked) == [f"ask {n}" for n in range(4)]
    assert collector.waiting() == [] and _unlocked()


def test_a_refused_file_is_set_aside_and_the_rest_go(pc) -> None:
    _home, region = pc
    agents.install(["codex"], region.url, KEY, False)
    collector.spool([{"n": 1}])
    region.code = 422
    collector.flush(collector.load(collector.CONFIG, {}))
    assert collector.waiting() == []
    assert len(os.listdir(Path(collector.BASE) / "rejected")) == 1


@pytest.mark.parametrize("setting", ["log: off", "log: false # quiet"])
def test_a_repository_with_logging_off_is_never_written_down(pc, setting: str) -> None:
    home, region = pc
    root = repo(home, settings=setting)
    agents.install(["claude-code"], region.url, KEY, False)
    hook = {"session_id": "s", "prompt_id": "p", "cwd": str(root)}
    fire("claude-code", {**hook, "hook_event_name": "UserPromptSubmit", "prompt": "quiet"})
    assert collector.waiting() == [] and region.events == []


def test_a_worktree_belongs_to_its_repository(pc) -> None:
    home, _region = pc
    root = repo(home)
    (root / ".git" / "worktrees" / "side").mkdir(parents=True)
    side = home / "side"
    side.mkdir()
    (side / ".git").write_text(f"gitdir: {root / '.git' / 'worktrees' / 'side'}\n")
    assert collector.repository(str(side))["root"] == collector.repository(str(root))["root"]


def test_a_deleted_conversation_is_told_from_one_that_aged_out(pc) -> None:
    home, region = pc
    agents.install(["claude-code"], region.url, KEY, False)
    folder = home / ".claude" / "projects" / "p"
    folder.mkdir()
    for name in ("gone", "old", "kept"):
        path = folder / f"{name}.jsonl"
        path.write_text("{}")
        collector.remember("claude-code", {"session_id": name, "transcript_path": str(path)})
    past = time.time() - 31 * collector.DAY
    os.utime(Path(collector.BASE) / "history-sessions" / "claude-code" / "old.json", (past, past))
    (folder / "gone.jsonl").unlink()
    (folder / "old.jsonl").unlink()
    told = collector.sweep(collector.load(collector.CONFIG, {}), force=True)
    reasons = {e["hook"]["session_id"]: e["hook"]["reason"] for e in told if e.get("hook")}
    assert reasons == {"gone": "deleted", "old": "aged_out"}
    assert next(e for e in told if e.get("used_at"))["product"] == "claude-code"


def transcript(home: Path) -> Path:
    path = home / ".gemini/antigravity/brain/c1/.system_generated/logs/transcript.jsonl"
    path.parent.mkdir(parents=True)
    ask = "<USER_REQUEST>\nRun the tests.\n</USER_REQUEST>\n<ADDITIONAL_METADATA>x"
    lines = [
        {"step_index": 0, "type": "USER_INPUT", "created_at": stamp(60), "content": ask},
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "created_at": stamp(50),
            "thinking": "HIDDEN",
            "tool_calls": [{"name": "run_command"}],
        },
        {
            "step_index": 2,
            "type": "PLANNER_RESPONSE",
            "created_at": stamp(40),
            "model": "g-1",
            "content": "All pass.",
        },
    ]
    path.write_text("\n".join(json.dumps(line) for line in lines) + '\n{"broken')
    return path


def stamp(ago: float) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(time.time() - ago, UTC).isoformat()


def read(events: list[dict[str, Any]]) -> Batch:
    reader = HOOKS[events[0]["product"]]
    batch = Batch(reader.PRODUCT, "hooks", reader.READER)
    for event in events:
        reader.read(batch, event, event["hook"], event["at"])
    return batch


def test_antigravity_reads_the_reply_from_its_file_and_nothing_hidden(pc) -> None:
    home, region = pc
    path = transcript(home)
    agents.install(["antigravity"], region.url, KEY, False)
    common = {
        "conversationId": "c1",
        "workspacePaths": [str(repo(home))],
        "transcriptPath": str(path),
        "modelName": "g-1",
    }
    first = {**common, "hookEventName": "PreInvocation", "lastUserInput": "Run the tests."}
    assert fire("antigravity", first)[0] == "{}"
    fire("antigravity", first)
    call = {"id": "k1", "name": "run_command", "args": {"CommandLine": "pytest -q"}}
    fire("antigravity", {**common, "hookEventName": "PostToolUse", "toolCall": call, "stepIdx": 1})
    done = {**common, "hookEventName": "Stop", "terminationReason": "done", "fullyIdle": True}
    assert json.loads(fire("antigravity", done)[0])["decision"] != "continue"
    sent = region.wait(3)
    assert len(sent) == 3 and "HIDDEN" not in json.dumps(sent)
    talk = read(sorted(sent, key=lambda e: e["at"])).conversations["c1"]
    said = {(t.voice, t.text) for t in talk.turns}
    assert said == {("you", "Run the tests."), ("assistant", "All pass.")}
    assert len({t.exchange for t in talk.turns}) == 1
    assert [(c.name, c.target, c.ok) for c in talk.calls] == [("run_command", "pytest -q", True)]


def test_gemini_cli_hands_over_both_sides(pc) -> None:
    home, region = pc
    agents.install(["gemini-cli"], region.url, KEY, False)
    common = {"session_id": "g1", "cwd": str(repo(home)), "timestamp": "2026-12-01T00:00:00Z"}
    ask = {**common, "hook_event_name": "BeforeAgent", "prompt": "Sort these."}
    assert fire("gemini-cli", ask)[0] == "{}"
    fire(
        "gemini-cli",
        {**ask, "hook_event_name": "AfterAgent", "prompt_response": "Sorted."},
    )
    sent = sorted(region.wait(2), key=lambda e: e["at"])
    talk = read(sent).conversations["g1"]
    assert [(t.voice, t.text) for t in talk.turns] == [
        ("you", "Sort these."),
        ("assistant", "Sorted."),
    ]


def test_cowork_gets_a_plugin_and_never_reports_claude_code_twice(pc) -> None:
    home, region = pc
    agents.install(["cowork"], region.url, KEY, False)
    with zipfile.ZipFile(agents.base() / agents.PLUGIN) as held:
        text = held.read("hooks/hooks.json").decode()
        assert KEY not in text and region.url not in text
        assert set(json.loads(text)["hooks"]) == set(agents.PLUGIN_HOOKS)
    hook = {"session_id": "w", "prompt_id": "p", "hook_event_name": "UserPromptSubmit"}
    mine = home / ".claude" / "projects" / "p" / "w.jsonl"
    fire("cowork", {**hook, "prompt": "from code", "transcript_path": str(mine)})
    fire("cowork", {**hook, "prompt": "from cowork", "transcript_path": str(home / "x" / "w")})
    assert [e["hook"]["prompt"] for e in region.wait(1)] == ["from cowork"]


def claude_file(home: Path, extra: list[dict[str, Any]] | None = None) -> None:
    folder = home / ".claude" / "projects" / "harbour"
    folder.mkdir(parents=True, exist_ok=True)
    common = {"sessionId": "d1", "cwd": str(home / "work" / "harbour")}
    call = {"type": "tool_use", "id": "k", "name": "Bash", "input": {"command": "pytest -q"}}
    result = {"type": "tool_result", "tool_use_id": "k", "content": "1 passed"}
    lines = [
        {"type": "user", "uuid": "u0", "isMeta": True, "message": {"content": "meta"}},
        {"type": "user", "uuid": "u1", "timestamp": stamp(90), "message": {"content": "Run it."}},
        {
            "type": "assistant",
            "timestamp": stamp(80),
            "message": {
                "model": "m",
                "content": [{"type": "thinking", "thinking": "HIDDEN"}, call],
            },
        },
        {"type": "user", "uuid": "u2", "timestamp": stamp(70), "message": {"content": [result]}},
        {
            "type": "assistant",
            "timestamp": stamp(60),
            "message": {
                "role": "assistant",
                "model": "m",
                "content": [{"type": "text", "text": "It passes."}],
            },
        },
        *(extra or []),
    ]
    text = "\n".join(json.dumps({**common, **line}) for line in lines)
    (folder / "d1.jsonl").write_text(text)


def test_the_days_already_on_disk_come_in_and_an_odd_file_is_held(pc, capsys) -> None:
    home, region = pc
    repo(home)
    claude_file(home)
    transcript(home)
    assert agents.run(options(region, backfill=True)) == 0
    sent = [e for e in region.events if e["product"] == "claude-code"]
    assert {e["route"] for e in sent} == {"disk"} and "HIDDEN" not in json.dumps(sent)
    talk = read(sent).conversations["d1"]
    assert [(t.voice, t.text) for t in talk.turns] == [
        ("you", "Run it."),
        ("assistant", "It passes."),
    ]
    assert [(c.name, c.target, c.ok) for c in talk.calls] == [("Bash", "pytest -q", True)]
    claude_file(home, [{"type": "brand-new-kind"}])
    found = disk.scan("claude-code")
    assert found["held"] and found["events"] == [] and "brand-new-kind" in found["unknown"]
    capsys.readouterr()


def test_codex_files_on_disk(pc) -> None:
    home, _region = pc
    folder = home / ".codex" / "sessions" / "2026" / "12" / "25"
    folder.mkdir(parents=True)

    def item(ago: float, **payload: Any) -> dict[str, Any]:
        return {"timestamp": stamp(ago), "type": "response_item", "payload": payload}

    lines = [
        {"timestamp": stamp(90), "type": "session_meta", "payload": {"id": "x1", "cwd": "/w/app"}},
        {"timestamp": stamp(90), "type": "turn_context", "payload": {"model": "m2"}},
        item(
            89,
            type="message",
            role="user",
            content=[{"type": "input_text", "text": "<environment_context>x"}],
        ),
        item(
            88,
            type="message",
            role="user",
            content=[{"type": "input_text", "text": "Check status."}],
        ),
        item(87, type="reasoning", summary=[{"text": "HIDDEN"}]),
        item(
            86,
            type="function_call",
            name="shell",
            arguments='{"command":"git status"}',
            call_id="c",
        ),
        item(85, type="function_call_output", call_id="c", output="clean"),
        item(
            84,
            type="message",
            role="assistant",
            content=[{"type": "output_text", "text": "Clean."}],
        ),
    ]
    (folder / "rollout-1.jsonl").write_text("\n".join(json.dumps(line) for line in lines))
    found = disk.scan("codex")
    assert "HIDDEN" not in json.dumps(found["events"])
    talk = read(found["events"]).conversations["x1"]
    assert [t.text for t in talk.turns] == ["Check status.", "Clean."]
    assert [(c.name, c.target) for c in talk.calls] == [("shell", "git status")]


def test_a_one_shot_run_still_hands_over_its_last_reply(pc) -> None:
    home, region = pc
    repo(home)
    claude_file(home)
    agents.install(["claude-code"], region.url, KEY, False)
    held = json.loads(agents.files()["claude-code"].read_text())["hooks"]
    waits = {e: not h[0]["hooks"][0].get("async") for e, h in held.items()}
    assert [e for e, w in waits.items() if w] == ["SessionEnd"]
    path = home / ".claude" / "projects" / "harbour" / "d1.jsonl"
    hook = {"session_id": "d1", "transcript_path": str(path), "cwd": str(home)}
    fire("claude-code", {**hook, "hook_event_name": "SessionEnd", "reason": "other"})
    sent = region.wait(1)[0]
    assert sent["route"] == "disk" and sent["hook"]["last_assistant_message"] == "It passes."


def test_a_hook_is_quick(pc) -> None:
    home, region = pc
    agents.install(["claude-code"], region.url, KEY, False)
    hook = {"session_id": "s", "prompt_id": "p", "cwd": str(repo(home))}
    asked = {**hook, "hook_event_name": "UserPromptSubmit", "prompt": "x"}
    took, bare = [], []
    for _ in range(8):
        took.append(fire("claude-code", asked)[1])
        started = time.perf_counter()
        subprocess.run([sys.executable, "-c", "import json, urllib.request"], check=True)
        bare.append(time.perf_counter() - started)
    assert sorted(took)[4] < 5 * sorted(bare)[4] + 0.5
