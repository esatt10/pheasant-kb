from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from typing import Any

HELP = "print what the knowledge base already knows about a task or a change"


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("task", nargs="?", default="", help="what you are about to do")
    parser.add_argument(
        "--diff",
        nargs="?",
        const="origin/main",
        metavar="BASE",
        help="list decisions and findings on the files changed since BASE (default origin/main)",
    )
    parser.add_argument("--knowledge-base", default=None)
    parser.add_argument("--since", default=None, help="ISO time; adds what changed after it")
    parser.add_argument("--max-tokens", type=int, default=1500)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--url",
        default=os.environ.get("PHEASANT_REGION_URL", ""),
        help="ask a running region (default $PHEASANT_REGION_URL; key in $PHEASANT_PERSONAL_KEY)",
    )
    parser.add_argument("--config", "-c", default="pheasant.yaml")


def changed_files(base: str) -> list[str]:
    done = subprocess.run(
        ["git", "diff", "--name-only", f"{base}...HEAD"], capture_output=True, text=True
    )
    if done.returncode:
        raise SystemExit(f"git could not compare with {base}: {done.stderr.strip()}")
    return [line for line in done.stdout.splitlines() if line.strip()]


def _remote(url: str, body: dict[str, Any]) -> dict[str, Any]:
    if not url.startswith(("http://", "https://")):
        raise SystemExit("--url must start with http:// or https://")
    headers = {"Content-Type": "application/json"}
    key = os.environ.get("PHEASANT_PERSONAL_KEY") or os.environ.get("PHEASANT_API_TOKEN")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(
        url.rstrip("/").removesuffix("/mcp") + "/briefs", json.dumps(body).encode(), headers
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            return json.loads(answer.read())
    except urllib.error.HTTPError as exc:
        raise SystemExit(
            f"the region refused: {exc.read().decode(errors='replace')[:300]}"
        ) from exc
    except OSError as exc:
        raise SystemExit(f"the region did not answer: {exc}") from exc


def _local(path: str, body: dict[str, Any]) -> dict[str, Any]:
    from pathlib import Path

    from pheasant.config.loader import load_config
    from pheasant.mcp_server.tools import PheasantTools
    from pheasant.services import briefs

    tools = PheasantTools(load_config(Path(path)))
    try:
        return briefs.build(
            tools.services, briefs.BriefRequest(**{**body, "paths": tuple(body["paths"])})
        )
    finally:
        tools.engine.close()


def run(args: argparse.Namespace) -> int:
    paths = changed_files(args.diff) if args.diff else []
    if args.diff and not paths:
        print(f"No files changed since {args.diff}.")
        return 0
    if not args.task and not paths:
        raise SystemExit("say what the task is, or pass --diff")
    body = {
        "task": args.task,
        "knowledge_base": args.knowledge_base,
        "since": args.since,
        "max_tokens": args.max_tokens,
        "paths": paths,
    }
    found = _remote(args.url, body) if args.url else _local(args.config, body)
    if args.json:
        print(json.dumps(found, indent=2))
    else:
        out = found["text"] or f"Nothing to say: {found['reason']}."
        sys.stdout.buffer.write((out + "\n").encode("utf-8"))
    return 0
