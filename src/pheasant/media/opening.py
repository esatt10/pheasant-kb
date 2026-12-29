from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pheasant.media.trouble import Later, Unreadable

LONGEST_SECONDS = 4 * 3600.0


class Opener:
    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)

    def ask(self, op: str, path: Path | None, work: Path, **args: Any) -> dict[str, Any]:
        request = {"op": op, "path": str(path or ""), "work": str(work), "args": args}
        reply = self._send(json.dumps(request).encode() + b"\n")
        if not reply.get("ok"):
            code = str(reply.get("code") or "unreadable")
            if code == "opener_missing":
                raise Later(f"the media worker is not complete: {reply.get('error')}", 3600)
            raise Unreadable(str(reply.get("error") or "it could not be opened"), code)
        return reply

    def _send(self, request: bytes) -> dict[str, Any]:
        raise NotImplementedError

    @contextmanager
    def desk(self, source: Path):
        self.folder.mkdir(parents=True, exist_ok=True)
        work = self.folder / f"job-{uuid.uuid4().hex}"
        work.mkdir()
        try:
            held = work / f"source{source.suffix.lower()}"
            try:
                os.link(source, held)
            except OSError:
                shutil.copyfile(source, held)
            for one in (work, held):
                one.chmod(0o777 if one.is_dir() else 0o644)
            yield held, work
        finally:
            shutil.rmtree(work, ignore_errors=True)


class Local(Opener):
    def _send(self, request: bytes) -> dict[str, Any]:
        script = Path(__file__).with_name("opener.py")
        done = subprocess.run(
            [sys.executable, "-I", str(script), "one"],
            input=request,
            capture_output=True,
            timeout=LONGEST_SECONDS,
            check=False,
        )
        try:
            return json.loads(done.stdout)
        except ValueError:
            return {"ok": False, "code": "unreadable", "error": "the opener stopped"}


class Socket(Opener):
    def __init__(self, folder: Path, address: str) -> None:
        super().__init__(folder)
        self.address = address

    def _send(self, request: bytes) -> dict[str, Any]:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as line:
                line.settimeout(15)
                line.connect(self.address)
                line.sendall(request)
                line.settimeout(LONGEST_SECONDS)
                held = b""
                while not held.endswith(b"\n"):
                    piece = line.recv(1 << 20)
                    if not piece:
                        break
                    held += piece
            return json.loads(held)
        except (OSError, ValueError) as exc:
            raise Later("the media worker is not answering", 60, "opener_down") from exc


def from_config(config: Any) -> Opener:
    media = config.ingestion.media
    there = os.path.exists(media.opener_socket)
    if media.opener == "socket" or (media.opener == "auto" and there):
        return Socket(Path(media.opener_spool), media.opener_socket)
    return Local(Path(tempfile.gettempdir()) / "pheasant-media")
