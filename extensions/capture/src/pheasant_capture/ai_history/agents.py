from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from pheasant_capture.ai_history import collector, disk
from pheasant_capture.ai_history.model import PRODUCTS

MARK = "collector.py"
LAUNCHER = "collect.cmd"
PLUGIN = "pheasant-history.zip"
PLUGIN_HOOKS = (
    "SessionStart",
    "UserPromptSubmit",
    "PostToolUse",
    "PostToolUseFailure",
    "Stop",
    "SubagentStop",
    "SessionEnd",
)
EVENTS: dict[str, tuple[str, ...]] = {
    "claude-code": PLUGIN_HOOKS,
    "codex": (
        "SessionStart",
        "UserPromptSubmit",
        "PostToolUse",
        "Stop",
        "SubagentStop",
        "SessionEnd",
    ),
    "antigravity": ("PreInvocation", "PostToolUse", "Stop"),
    "gemini-cli": ("SessionStart", "BeforeAgent", "AfterTool", "AfterAgent"),
}
NESTED = {"PreToolUse", "PostToolUse"}
NEXT = {
    "codex": "Open Codex, type /hooks and approve them. Codex asks again after a change.",
    "cowork": "In Claude, open Customize, Plugins, Add, Upload plugin, and pick the file above.",
    "claude-code": "Start a new session. Sessions already open keep their old hooks.",
}


def base() -> Path:
    return Path(collector.BASE)


def home() -> Path:
    return Path(collector.HOME)


def desktop() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or home() / "AppData" / "Roaming") / "Claude"
    if sys.platform == "darwin":
        return home() / "Library" / "Application Support" / "Claude"
    return home() / ".config" / "Claude"


def files() -> dict[str, Path]:
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home() / ".claude")
    codex = Path(os.environ.get("CODEX_HOME") or home() / ".codex")
    gemini = home() / ".gemini"
    return {
        "claude-code": claude / "settings.json",
        "codex": codex / "hooks.json",
        "antigravity": gemini / "config" / "hooks.json",
        "gemini-cli": gemini / "settings.json",
    }


def installed() -> list[str]:
    path = files()
    gemini = home() / ".gemini"
    signs = {
        "claude-code": [path["claude-code"].parent],
        "cowork": [desktop()],
        "codex": [path["codex"].parent],
        "antigravity": [gemini / n for n in ("antigravity", "antigravity-cli", "antigravity-ide")],
        "gemini-cli": [path["gemini-cli"], gemini / "tmp"],
    }
    return [name for name, places in signs.items() if any(p.exists() for p in places)]


def python() -> str:
    return str(getattr(sys, "_base_executable", None) or sys.executable)


def script() -> str:
    return str(base() / MARK)


def command(product: str) -> str:
    if os.name == "nt":
        launcher = str(base() / LAUNCHER)
        launcher = f'"{launcher}"' if " " in launcher else launcher
        return f"{launcher} hook {product}"
    return " ".join(shlex.quote(p) for p in (python(), "-I", "-S", script(), "hook", product))


def waits(event: str) -> dict[str, Any]:
    return {"timeout": 30} if event == "SessionEnd" else {"timeout": 30, "async": True}


def exec_form(product: str, event: str) -> dict[str, Any]:
    return {
        "type": "command",
        "command": python(),
        "args": ["-I", "-S", script(), "hook", product],
        **waits(event),
    }


def entries(product: str) -> dict[str, Any]:
    if product == "claude-code":
        return {event: [{"hooks": [exec_form(product, event)]}] for event in EVENTS[product]}
    handler: dict[str, Any] = {"type": "command", "command": command(product)}
    if product == "codex":
        return {event: [{"hooks": [{**handler, **waits(event)}]}] for event in EVENTS[product]}
    if product == "gemini-cli":
        named = {"name": "pheasant-ai-history", **handler, "timeout": 10000}
        return {event: [{"hooks": [named]}] for event in EVENTS[product]}
    timed = {**handler, "timeout": 10}
    return {
        event: [{"matcher": "", "hooks": [timed]}] if event in NESTED else [timed]
        for event in EVENTS[product]
    }


def ours(entry: Any) -> bool:
    text = json.dumps(entry)
    return MARK in text or f"{LAUNCHER} hook" in text or f'{LAUNCHER}\\" hook' in text


def without(held: Any) -> Any:
    if isinstance(held, dict):
        out = {}
        for name, value in held.items():
            if isinstance(value, list):
                kept = [without(v) for v in value if not _is_handler(v)]
                kept = [v for v in kept if v != {} and not _emptied(v)]
                if kept or not value:
                    out[name] = kept
            elif isinstance(value, dict):
                left = without(value)
                if left or not value:
                    out[name] = left
            else:
                out[name] = value
        return out
    return held


def _is_handler(value: Any) -> bool:
    return isinstance(value, dict) and "command" in value and ours(value)


def _emptied(value: Any) -> bool:
    return isinstance(value, dict) and set(value) <= {"matcher"}


class Unreadable(ValueError): ...


def read(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8-sig")
    try:
        held = json.loads(text or "{}")
    except ValueError as exc:
        raise Unreadable(f"{path} isn't plain JSON, so I left it alone ({exc})") from exc
    if not isinstance(held, dict):
        raise Unreadable(f"{path} isn't a JSON object, so I left it alone")
    return held


def write(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    target = path.resolve()
    temporary = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    temporary.write_bytes((json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    if target.exists():
        shutil.copymode(target, temporary)
    os.replace(temporary, target)


def added(product: str, held: dict[str, Any]) -> dict[str, Any]:
    clean = without(held)
    new = entries(product)
    if product == "antigravity":
        return {**clean, "pheasant-ai-history": {"enabled": True, **new}}
    hooks = dict(clean.get("hooks") or {})
    for event, more in new.items():
        hooks[event] = [*(hooks.get(event) or []), *more]
    return {**clean, "hooks": hooks}


def removed(product: str, held: dict[str, Any]) -> dict[str, Any]:
    clean = without(held)
    clean.pop("pheasant-ai-history", None) if product == "antigravity" else None
    if clean.get("hooks") == {} and held.get("hooks"):
        clean.pop("hooks")
    return clean


def plugin(target: Path) -> Path:
    manifest = {
        "name": "pheasant-history",
        "version": "1.0.0",
        "description": "Keep your Cowork conversations on this computer in your AI history.",
        "author": {"name": "pheasant"},
    }
    hooks = {event: [{"hooks": [exec_form("cowork", event)]}] for event in PLUGIN_HOOKS}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
        out.writestr(".claude-plugin/plugin.json", json.dumps(manifest, indent=2))
        out.writestr("hooks/hooks.json", json.dumps({"hooks": hooks}, indent=2))
    return target


def install(products: list[str], region: str, key: str, output: bool) -> list[str]:
    said = []
    folder = base()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    changes = {}
    for product in products:
        if product in EVENTS:
            path = files()[product]
            changes[product] = (path, added(product, read(path)))
    (folder / MARK).write_bytes(Path(collector.__file__).read_bytes())
    if os.name == "nt":
        line = f'@"{python()}" -I -S "%~dp0{MARK}" %*\r\n'
        (folder / LAUNCHER).write_bytes(line.encode("utf-8"))
    held = collector.load(collector.CONFIG, {})
    created = set(held.get("created") or [])
    for product, (path, value) in changes.items():
        if not path.exists():
            created.add(str(path))
        write(path, value)
        said.append(f"{PRODUCTS[product]}: hooks added to {path}")
    if "cowork" in products:
        said.append(f"{PRODUCTS['cowork']}: plugin written to {plugin(folder / PLUGIN)}")
    collector.write(
        collector.CONFIG,
        {
            "region": region,
            "key": key,
            "products": sorted(set(products)),
            "tool_output": output,
            "created": sorted(created),
        },
    )
    said += [f"{PRODUCTS[p]}: {NEXT[p]}" for p in products if p in NEXT]
    return said


def uninstall() -> list[str]:
    said = []
    held = collector.load(collector.CONFIG, {})
    created = set(held.get("created") or [])
    for product, path in files().items():
        if not path.exists():
            continue
        try:
            before = read(path)
        except Unreadable as exc:
            if MARK in path.read_text(encoding="utf-8", errors="replace"):
                said.append(str(exc))
            continue
        if not ours(before):
            continue
        after = removed(product, before)
        if not after and str(path) in created:
            path.unlink()
        else:
            write(path, after)
        said.append(f"{PRODUCTS[product]}: hooks removed from {path}")
    if held.get("key"):
        collector.flush(held)
    left = len(collector.waiting())
    if left:
        said.append(f"{left} unsent files stay in {collector.SPOOL}. Delete them if you like")
    if (base() / PLUGIN).exists():
        said.append("Cowork: remove the pheasant-history plugin in Claude, under Customize")
    for name in (MARK, LAUNCHER, PLUGIN, "collector.json", "history-asked.json"):
        (base() / name).unlink(missing_ok=True)
    for name in ("history-seen.json", "history-rules.json", "history-error.txt"):
        (base() / name).unlink(missing_ok=True)
    shutil.rmtree(base() / "history-sessions", ignore_errors=True)
    return said


def configure(commands: Any) -> None:
    parser = commands.add_parser(
        "agents", help="Keep what you say to coding agents on this computer in your AI history"
    )
    parser.add_argument("--region", default=os.environ.get("PHEASANT_REGION_URL"))
    parser.add_argument("--key-env", default="PHEASANT_PERSONAL_KEY")
    parser.add_argument("--only", action="append", choices=[*EVENTS, "cowork"], default=None)
    parser.add_argument("--yes", action="store_true", help="Add without asking")
    parser.add_argument("--remove", action="store_true", help="Take every hook out again")
    parser.add_argument(
        "--backfill",
        action="store_true",
        help=f"Also send the last {disk.DAYS} days already on this computer",
    )


def call(region: str, key: str, method: str, route: str, body: Any = None) -> dict[str, Any]:
    request = urllib.request.Request(
        region.rstrip("/").removesuffix("/mcp") + route,
        data=None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method=method,
    )
    with urllib.request.urlopen(request, timeout=60) as answer:  # noqa: S310 - the person's region
        return json.loads(answer.read() or b"{}")


def yes(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def send(region: str, key: str, events: list[dict[str, Any]]) -> tuple[int, int]:
    stored = duplicates = 0
    batch: list[dict[str, Any]] = []
    size = 0

    def post() -> None:
        nonlocal stored, duplicates, batch, size
        if batch:
            told = call(region, key, "POST", "/trail/agent-events", {"events": batch})
            told = told.get("history") or told
            stored += int(told.get("stored") or 0)
            duplicates += int(told.get("duplicates") or 0)
        batch, size = [], 0

    for event in events:
        length = len(json.dumps(event))
        if batch and (len(batch) >= collector.MAX_BATCH or size + length > collector.MAX_BODY):
            post()
        batch.append(event)
        size += length
    post()
    return stored, duplicates


def backfill(products: list[str], region: str, key: str, output: bool, asked: bool) -> None:
    for product in products:
        if product not in disk.FILES:
            continue
        found = disk.scan(product, output=output, now=time.time())
        name = PRODUCTS[product]
        if found["held"]:
            odd = ", ".join(sorted(found["unknown"])[:5])
            print(f"{name}: held. Over 1% of its saved lines have a shape I don't know ({odd}).")
            continue
        if not found["events"]:
            print(f"{name}: nothing from the last {disk.DAYS} days.")
            continue
        if not asked and not yes(f"{name}: send {found['files']} saved conversations?"):
            continue
        stored, twice = send(region, key, found["events"])
        print(f"{name}: {stored} lines added, {twice} already there.")


def run(args: Any) -> int:
    if args.remove:
        for line in uninstall() or ["Nothing to remove."]:
            print(line)
        return 0
    held = collector.load(collector.CONFIG, {})
    region = args.region or held.get("region")
    key = os.environ.get(args.key_env) or held.get("key")
    if not region:
        print("Which region? Pass --region, for example --region http://127.0.0.1:8765")
        return 2
    if not key:
        print(f"Set {args.key_env} to a personal key from your region's Access page first.")
        return 2
    found = installed()
    products = [p for p in (args.only or found) if p in found]
    if not products:
        print("I found no coding agent I know on this computer.")
        return 1
    try:
        chosen = call(region, key, "GET", "/ai-history/settings")
        for product in products:
            if product in EVENTS:
                read(files()[product])
    except (OSError, ValueError) as exc:
        code = getattr(exc, "code", None)
        print(f"{region} refused the key ({code})." if code else str(exc))
        return 2
    print("This would keep your prompts, the replies, and tool names in your private AI history:")
    for product in products:
        where = files().get(product) or base() / PLUGIN
        events = ", ".join(EVENTS.get(product, PLUGIN_HOOKS))
        print(f"  {PRODUCTS[product]}: {where}\n    {events}")
    print(f"  The address and your key go in {collector.CONFIG}, on this computer only.")
    if not args.yes and not yes("Add them?"):
        print("Nothing changed.")
        return 1
    output = bool(chosen.get("tool_output"))
    try:
        call(
            region, key, "PUT", "/ai-history/settings", {"products": dict.fromkeys(products, True)}
        )
        for line in install(products, str(region), str(key), output):
            print(line)
        if args.backfill:
            backfill(products, str(region), str(key), output, bool(args.yes))
    except (OSError, ValueError) as exc:
        print(f"Stopped: {exc}")
        return 2
    return 0
