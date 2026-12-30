from __future__ import annotations

import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path
from typing import Any

from pheasant.services import ServiceContext
from pheasant.services.errors import InvalidRequest

MAX_ADDRESSES = 25
CHECK_SECONDS = 3.0
COUNT_SECONDS = 12.0
PASSAGES_PER_FILE = 6
TOKENS_PER_PASSAGE = 260
WORDS_PER_SECOND = (60.0, 170.0)
MEANING_PER_SECOND = (40.0, 160.0)
LINKS_PER_SECOND = (150.0, 600.0)

INVALID, BLOCKED = "invalid", "blocked"
FIXES = {
    "sign_in": "sign_in",
    "not_found": "edit",
    "invalid": "edit",
    "path_missing": "edit",
    "blocked": "edit",
    "network": "retry",
}


def addresses(value: Any) -> list[str]:
    if isinstance(value, str):
        value = value.splitlines()
    found = list(dict.fromkeys(str(one).strip() for one in value or [] if str(one).strip()))
    if not found:
        raise InvalidRequest("name something to add: a path, a URL, or gdrive:")
    if len(found) > MAX_ADDRESSES:
        raise InvalidRequest(f"check at most {MAX_ADDRESSES} addresses at a time")
    return found


def check(
    context: ServiceContext,
    targets: Any,
    *,
    connection: str | None = None,
    count: bool = True,
    allow_private: bool = True,
) -> list[dict[str, Any]]:
    from pheasant.security.authorization import require_permission

    require_permission("sources.manage")
    found = addresses(targets)
    with ThreadPoolExecutor(max_workers=min(8, len(found))) as pool:
        jobs = [
            pool.submit(copy_context().run, _check, context, one, connection, count, allow_private)
            for one in found
        ]
        return [job.result() for job in jobs]


def _refused(address: str, reason: str, detail: str) -> dict[str, Any]:
    from pheasant.sync.failures import WORDS

    return {
        "address": address,
        "readable": False,
        "reason": reason,
        "message": WORDS.get(reason, detail),
        "detail": detail[:300],
        "fix": FIXES.get(reason, "retry"),
        "files": None,
        "estimate": None,
    }


def _check(
    context: ServiceContext,
    address: str,
    connection: str | None,
    count: bool,
    allow_private: bool,
) -> dict[str, Any]:
    from pheasant.security.path_policy import PathPolicyError, resolve_source_path
    from pheasant.sync.failures import reason_of
    from pheasant.targets import TargetError, resolve_targets

    if not connection:
        from pheasant.services import media_links

        told = media_links.as_address(context, address, allow_private)
        if told is not None:
            return told
    base = Path(context.config.pheasant.workspace_root)
    target: Any = None
    try:
        resolved = resolve_targets(
            [address], clone_root=base / "sources", workspace=base / "external"
        )
        target = resolved[0]
        if not allow_private and (web := target.urls or [target.clone_url or ""]) != [""]:
            _public(web)
        if target.clone_url:
            if connection:
                target.connector = {**(target.connector or {}), "connection": connection}
            files = _repository(target, count)
        elif target.urls and target.type in {"web_collection", "api"}:
            files = _page(context, target.urls)
        elif target.local:
            files = _folder(Path(resolve_source_path(target.path, context.config)))
        else:
            files = None
    except (TargetError, PathPolicyError, OSError, subprocess.SubprocessError, ValueError) as exc:
        text = str(exc) or type(exc).__name__
        reason = getattr(exc, "reason", None) or reason_of(text)
        if reason == "network" and "timed out" in text.lower():
            return {
                **_refused(address, reason, text),
                "readable": True,
                "unchecked": True,
                "message": "It did not answer in time. It will be tried again once added.",
                "fix": None,
                "name": target.name if target is not None else None,
                "type": str(target.type) if target is not None else None,
            }
        return _refused(address, reason if reason != "error" else INVALID, text)
    return {
        "address": address,
        "readable": True,
        "reason": None,
        "message": None,
        "detail": None,
        "fix": None,
        "name": target.name,
        "type": str(target.type),
        "unchecked": False,
        "files": files,
        "estimate": estimate(context, files),
    }


def _repository(target: Any, count: bool) -> int | None:
    from pheasant.targets import listed_files, reachable

    reachable(target, timeout=CHECK_SECONDS)
    if not count:
        return None
    with tempfile.TemporaryDirectory(prefix="pheasant-count-") as folder:
        try:
            paths = listed_files(target, Path(folder) / "repo", timeout=COUNT_SECONDS)
        except (subprocess.SubprocessError, OSError, ValueError):
            return None
    return sum(1 for path in paths if _indexed(path))


def _indexed(path: str) -> bool:
    from pheasant.ingestion.content_types import DOCUMENT_EXTENSIONS, is_text_file

    return is_text_file(path) or Path(path).suffix.lower() in DOCUMENT_EXTENSIONS


class _Unreadable(ValueError):
    def __init__(self, reason: str, text: str) -> None:
        self.reason = reason
        super().__init__(text)


def _public(urls: list[str]) -> None:
    from pheasant.security.url_policy import UrlPolicyError, require_public_urls

    try:
        require_public_urls([url for url in urls if url.startswith(("http://", "https://"))])
    except UrlPolicyError as exc:
        raise _Unreadable(BLOCKED, str(exc)) from exc


def _page(context: ServiceContext, urls: list[str]) -> int:
    from pheasant.web.reader import PageReader, PageRefused

    reader = PageReader.from_settings(context.config.assistant.web)
    reader.timeout = CHECK_SECONDS
    for url in urls:
        try:
            status, _, _ = reader._get(url)
        except PageRefused as exc:
            raise _Unreadable("network", str(exc)) from exc
        if status in {401, 403}:
            raise _Unreadable("sign_in", f"{url} answered HTTP {status}")
        if status in {404, 410}:
            raise _Unreadable("not_found", f"{url} answered HTTP {status}")
        if status >= 500:
            raise _Unreadable("network", f"{url} answered HTTP {status}")
    return len(urls)


def _folder(path: Path) -> int:
    if not path.exists():
        raise _Unreadable("path_missing", f"path does not exist: {path}")
    if path.is_file():
        return 1
    total = 0
    for _, folders, names in os.walk(path):
        folders[:] = [name for name in folders if name not in {".git", "node_modules"}]
        total += sum(1 for name in names if _indexed(name))
        if total > 200_000:
            break
    return total


def span(amount: float, rates: tuple[float, float], floor: float = 2.0) -> dict[str, int]:
    slow, fast = rates
    low = max(floor, amount / fast)
    return {"low": round(low), "high": round(max(low + floor, amount / slow + 10))}


def embedding_cost(context: ServiceContext, tokens: int) -> float | None:
    from pheasant.telemetry import spend

    settings = context.config.search.embeddings
    if not settings.enabled or not tokens:
        return 0.0
    overrides = spend.read_price_overrides(context.config, context.state).get("prices")
    price = spend.effective_prices(context.config, overrides).get(str(settings.model or ""))
    if not price or price[0] is None:
        return None
    return round(tokens * float(price[0]) / 1_000_000, 4)


def estimate(context: ServiceContext, files: int | None) -> dict[str, Any] | None:
    if files is None:
        return None
    passages = files * PASSAGES_PER_FILE
    embeds = context.config.search.embeddings.enabled
    tokens = passages * TOKENS_PER_PASSAGE if embeds else 0
    return {
        "passages": passages,
        "words_seconds": span(passages, WORDS_PER_SECOND),
        "meaning_seconds": span(passages, MEANING_PER_SECOND) if tokens else None,
        "links_seconds": span(passages, LINKS_PER_SECOND),
        "cost": {"words": 0.0, "meaning": embedding_cost(context, tokens), "links": 0.0},
        "embedding_tokens": tokens,
    }
