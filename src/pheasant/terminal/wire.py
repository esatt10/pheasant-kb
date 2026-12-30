from __future__ import annotations

import ipaddress
import json
import mimetypes
import os
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from pheasant.version import __version__

HERE = "http://127.0.0.1:8765"
URL_NAMES = ("PHEASANT_REGION_URL", "PHEASANT_URL")
KEY_NAMES = ("PHEASANT_PERSONAL_KEY", "PHEASANT_API_TOKEN")
KB_NAME = "PHEASANT_KNOWLEDGE_BASE"
PIECE = 1 << 16
OK, REFUSED, USAGE, UNREACHED, SIGN_IN, LATER = 0, 1, 2, 3, 4, 75


class Failed(Exception):
    def __init__(self, says: str, code: int = REFUSED, detail: Any = None):
        super().__init__(says)
        self.says, self.code, self.detail = says, code, detail


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class Region:
    url: str
    key: str = ""
    knowledge_base: str = ""
    told_by: str = "the default"


def settings_folder() -> Path:
    if held := os.environ.get("PHEASANT_CONFIG_HOME"):
        return Path(held)
    if os.name == "nt" and (roaming := os.environ.get("APPDATA")):
        return Path(roaming) / "pheasant"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "pheasant"


def saved() -> dict[str, Any]:
    try:
        held = json.loads((settings_folder() / "region.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return held if isinstance(held, dict) else {}


def save(values: dict[str, Any]) -> Path:
    folder = settings_folder()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "region.json"
    fresh = folder / f"region.{uuid.uuid4().hex}.tmp"
    handle = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        json.dump(values, out, indent=2)
    os.replace(fresh, path)
    return path


def forget() -> bool:
    path = settings_folder() / "region.json"
    held = path.is_file()
    path.unlink(missing_ok=True)
    return held


def _first(names: Iterable[str]) -> tuple[str, str]:
    return next(
        ((os.environ[n].strip(), n) for n in names if os.environ.get(n, "").strip()), ("", "")
    )


def clean_url(said: str) -> str:
    url = said.strip().rstrip("/")
    if "://" not in url:
        url = ("http://" if _near(urlsplit(f"//{url}").hostname or "") else "https://") + url
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise Failed(f"{said} is not an address that starts with http:// or https://", USAGE)
    if parts.username or parts.password:
        raise Failed("leave the name and password out of the address", USAGE)
    path = parts.path.rstrip("/").removesuffix("/mcp")
    return f"{parts.scheme}://{parts.netloc}{path}"


def region(url: str | None = None, knowledge_base: str | None = None) -> Region:
    held = saved()
    named, from_name = _first(URL_NAMES)
    chosen = clean_url(url or named or held.get("url") or HERE)
    told = (
        "--region" if url else from_name or ("pheasant login" if held.get("url") else "the default")
    )
    key, _ = _first(KEY_NAMES)
    if not key and held.get("url") == chosen:
        key = str(held.get("key") or "")
    base = knowledge_base or os.environ.get(KB_NAME, "").strip()
    if not base and held.get("url") == chosen:
        base = str(held.get("knowledge_base") or "")
    return Region(chosen, key, base, told)


def _near(host: str) -> bool:
    host = host.strip("[]").lower()
    if not host or "." not in host and ":" not in host or host.endswith((".localhost", ".test")):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


def _headers(place: Region, more: dict[str, str]) -> dict[str, str]:
    parts = urlsplit(place.url)
    if place.key and parts.scheme == "http" and not _near(parts.hostname or ""):
        raise Failed(
            f"{place.url} is not encrypted, so your key is not sent there. Use https://.", USAGE
        )
    out = {"User-Agent": f"pheasant-cli/{__version__}", "X-Pheasant-Modality": "cli", **more}
    if place.key:
        out["Authorization"] = f"Bearer {place.key}"
    return out


def _words(body: bytes) -> tuple[str, Any]:
    try:
        held = json.loads(body)
    except ValueError:
        return body.decode("utf-8", "replace").strip()[:300], None
    detail = held.get("detail", held) if isinstance(held, dict) else held
    if isinstance(detail, dict):
        return str(detail.get("message") or detail.get("detail") or detail), held
    if isinstance(detail, list):
        return "; ".join(
            f"{'.'.join(str(x) for x in one.get('loc', ())[1:])}: {one.get('msg')}"
            if isinstance(one, dict)
            else str(one)
            for one in detail
        ), held
    return str(detail), held


def send(
    place: Region,
    method: str,
    path: str,
    body: Any = None,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 600.0,
) -> Any:
    request = urllib.request.Request(
        place.url + path, body, _headers(place, headers or {}), method=method
    )
    opener = urllib.request.build_opener(_Stay)
    try:
        return opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        says, held = _words(exc.read(PIECE))
        if exc.code in {301, 302, 303, 307, 308}:
            raise Failed(
                f"{place.url} sent the request on to {exc.headers.get('Location')}. "
                "Use the address it ends at.",
                UNREACHED,
            ) from exc
        if exc.code == 401:
            raise Failed(
                f"{place.url} needs a key. Set {KEY_NAMES[0]} or run: pheasant login {place.url}",
                SIGN_IN,
                held,
            ) from exc
        later = exc.code in {429, 503} or bool(isinstance(held, dict) and held.get("retryable"))
        raise Failed(says or f"refused with {exc.code}", LATER if later else REFUSED, held) from exc
    except TimeoutError as exc:
        raise Failed(f"{place.url} did not answer in {timeout:.0f} seconds", LATER) from exc
    except (urllib.error.URLError, OSError) as exc:
        why = getattr(exc, "reason", exc)
        raise Failed(
            f"No pheasant answers at {place.url} ({why}). That address came from {place.told_by}; "
            "name another with --region or pheasant login.",
            UNREACHED,
        ) from exc


def ask(place: Region, method: str, path: str, body: Any = None, *, timeout: float = 600.0) -> Any:
    raw = None if body is None else json.dumps(body).encode()
    more = {"Accept": "application/json"} | ({"Content-Type": "application/json"} if raw else {})
    with send(place, method, path, raw, headers=more, timeout=timeout) as answer:
        held = answer.read()
    try:
        return json.loads(held) if held else None
    except ValueError as exc:
        raise Failed(
            f"{place.url} is not a pheasant address: it sent a page, not data", UNREACHED
        ) from exc


def keep(answer: Any, path: str) -> int:
    done = 0
    target = Path(path)
    fresh = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.part")
    try:
        with open(fresh, "xb") as out:
            while piece := answer.read(PIECE):
                out.write(piece)
                done += len(piece)
        os.replace(fresh, target)
    except OSError as exc:
        fresh.unlink(missing_ok=True)
        raise Failed(f"{path} could not be written: {exc}") from exc
    return done


class Form:
    def __init__(self, fields: dict[str, str], files: list[tuple[str, Path]]):
        self.mark = f"pheasant-{uuid.uuid4().hex}"
        self.parts: list[bytes | Path] = []
        for name, value in fields.items():
            self.parts.append(self._head(f'name="{name}"') + value.encode() + b"\r\n")
        for name, path in files:
            safe = name.replace("\\", "/").replace('"', "%22").replace("\r", "").replace("\n", "")
            kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            head = self._head(f'name="files"; filename="{safe}"', kind)
            self.parts += [head, path, b"\r\n"]
        self.parts.append(f"--{self.mark}--\r\n".encode())
        self.size = sum(len(p) if isinstance(p, bytes) else p.stat().st_size for p in self.parts)

    def _head(self, about: str, kind: str = "") -> bytes:
        more = f"Content-Type: {kind}\r\n" if kind else ""
        return f"--{self.mark}\r\nContent-Disposition: form-data; {about}\r\n{more}\r\n".encode()

    def headers(self) -> dict[str, str]:
        return {
            "Content-Type": f"multipart/form-data; boundary={self.mark}",
            "Content-Length": str(self.size),
            "Accept": "application/json",
        }

    def __iter__(self) -> Iterator[bytes]:
        for part in self.parts:
            if isinstance(part, bytes):
                yield part
                continue
            with open(part, "rb") as held:
                while piece := held.read(PIECE):
                    yield piece


def scoped(knowledge_base: str) -> str:
    return f"/k/{quote(knowledge_base, safe='')}" if knowledge_base else ""
