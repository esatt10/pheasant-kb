from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

TEXT_KINDS = {
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
    ".html": "html",
    ".htm": "html",
    ".rst": "text",
    ".csv": "text",
    ".json": "text",
}
STATE_FILE = ".pheasant-capture.json"

Poster = Callable[[dict[str, Any]], dict[str, Any]]


def configure(parser: Any) -> None:
    commands = parser.add_subparsers(dest="capture_command", required=True)
    watch = commands.add_parser("watch", help="Watch a folder and capture new or changed files")
    watch.add_argument("folder")
    watch.add_argument(
        "--region", default=os.environ.get("PHEASANT_REGION_URL", "http://127.0.0.1:8765")
    )
    watch.add_argument("--token-env", default="PHEASANT_API_TOKEN")
    watch.add_argument("--knowledge-base", default=None)
    watch.add_argument("--interval", type=float, default=5.0)
    watch.add_argument("--once", action="store_true")
    watch.add_argument(
        "--trail",
        action="store_true",
        help="Report the folder's files to your trail, where the four gates decide what is kept",
    )
    watch.add_argument("--key-env", default="PHEASANT_PERSONAL_KEY")
    from pheasant_capture.ai_history import agents

    agents.configure(commands)


def http_poster(region: str, token: str | None, route: str = "/captures") -> Poster:
    def post(body: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            region.rstrip("/") + route,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                **({"Authorization": f"Bearer {token}"} if token else {}),
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=60) as answer:  # noqa: S310 - the operator's region
            return json.loads(answer.read() or b"{}")

    return post


def _load(folder: Path) -> dict[str, str]:
    try:
        return dict(json.loads((folder / STATE_FILE).read_bytes()))
    except (OSError, ValueError):
        return {}


def scan_once(
    folder: Path, post: Poster, knowledge_base: str | None = None
) -> list[dict[str, Any]]:
    seen = _load(folder)
    sent = []
    for path in sorted(folder.rglob("*")):
        kind = TEXT_KINDS.get(path.suffix.lower())
        if kind is None or not path.is_file() or path.name == STATE_FILE:
            continue
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        key = path.relative_to(folder).as_posix()
        if seen.get(key) == digest:
            continue
        body = {
            "url": path.resolve().as_uri(),
            "title": path.stem,
            "origin": "added",
            kind: data.decode("utf-8", errors="replace"),
            "knowledge_base": knowledge_base,
        }
        sent.append(post(body))
        seen[key] = digest
    (folder / STATE_FILE).write_bytes(json.dumps(seen, indent=1, sort_keys=True).encode("utf-8"))
    return sent


def trail_once(
    folder: Path, post: Poster, knowledge_base: str | None = None, batch: int = 500
) -> list[dict[str, Any]]:
    seen = _load(folder)
    events: list[dict[str, Any]] = []
    for path in sorted(folder.rglob("*")):
        kind = TEXT_KINDS.get(path.suffix.lower())
        if kind is None or not path.is_file() or path.name == STATE_FILE:
            continue
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        key = path.relative_to(folder).as_posix()
        if seen.get(key) == digest:
            continue
        events.append(
            {
                "id": f"{key}:{digest[:16]}",
                "url": path.resolve().as_uri(),
                "title": path.stem,
                "at": path.stat().st_mtime,
                kind: data.decode("utf-8", errors="replace"),
            }
        )
        seen[key] = digest
    answers = [
        post(
            {
                "origin": "folder",
                "events": events[at : at + batch],
                "knowledge_base": knowledge_base,
            }
        )
        for at in range(0, len(events), batch)
    ]
    (folder / STATE_FILE).write_bytes(json.dumps(seen, indent=1, sort_keys=True).encode("utf-8"))
    return answers


def watch_trail(folder: Path, post: Poster, knowledge_base: str | None = None) -> Any:
    from pheasant.config.schema import PheasantConfig, SourceConfig, SourceType
    from pheasant.sync.watcher import WatcherService

    config = PheasantConfig()
    config.sync.watcher.enabled = True
    config.sources = [
        SourceConfig(
            name="trail-folder",
            type=SourceType.document_folder,
            path=folder,
            include=[f"**/*{suffix}" for suffix in TEXT_KINDS],
        )
    ]
    return WatcherService(
        None, config, on_change=lambda _source: trail_once(folder, post, knowledge_base)
    )


def _trail(args: Any, folder: Path) -> int:
    post = http_poster(args.region, os.environ.get(args.key_env), "/trail/events")
    for answer in trail_once(folder, post, args.knowledge_base):
        print(f"trail: {answer.get('received')} seen, {answer.get('kept')} kept")
    if args.once:
        return 0
    watcher = watch_trail(folder, post, args.knowledge_base)
    watcher.start()
    try:
        while True:
            time.sleep(max(0.5, float(args.interval)))
    finally:
        watcher.stop()


def run(args: Any) -> int:
    if getattr(args, "capture_command", None) == "agents":
        from pheasant_capture.ai_history import agents

        return agents.run(args)
    folder = Path(args.folder)
    if not folder.is_dir():
        print(f"not a folder: {folder}")
        return 2
    if getattr(args, "trail", False):
        return _trail(args, folder)
    post = http_poster(args.region, os.environ.get(args.token_env))
    while True:
        for result in scan_once(folder, post, args.knowledge_base):
            print(f"captured {result.get('path')} v{result.get('version')}")
        if args.once:
            return 0
        time.sleep(max(0.5, float(args.interval)))
