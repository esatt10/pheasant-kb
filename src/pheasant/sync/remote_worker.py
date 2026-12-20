from __future__ import annotations

import base64
import json
import threading
from collections import OrderedDict
from dataclasses import asdict, fields
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from pheasant.config.schema import ExtractorSettings, PheasantConfig, SourceConfig
from pheasant.ingestion.chunk_plan import PLANNER_VERSION
from pheasant.ingestion.chunking import TextChunk
from pheasant.ingestion.content_types import DOCUMENT_EXTENSIONS, is_text_file
from pheasant.ingestion.extractor import build_extractor
from pheasant.ingestion.pipeline import ParsedArtifact, parse_connector_payload
from pheasant.ingestion.taxonomy import Ordinal, SectionHeading
from pheasant.sync.connectors import ConnectorItem, ConnectorPayload


class RemoteWorkerError(RuntimeError): ...


REMOTE_DOCUMENT_EXTENSIONS = frozenset(DOCUMENT_EXTENSIONS)


def _remote_text_path(path: str) -> bool:
    candidate = Path(path)
    return candidate.suffix.lower() not in {".html"} and is_text_file(candidate)


def _remote_preparation_path(path: str, *, html_text: bool = False) -> bool:
    candidate = Path(path)
    suffix = candidate.suffix.lower()
    return (
        _remote_text_path(path)
        or suffix in REMOTE_DOCUMENT_EXTENSIONS
        or (html_text and suffix in {".html", ".htm", ".xhtml"})
    )


def configured_token(env_name: str, identity: Any = None) -> str:
    from pheasant.security.service_auth import outbound_token

    token = outbound_token(env_name, identity)
    if not token:
        raise RemoteWorkerError(
            f"Remote indexing requires a token in environment variable {env_name!r}"
        )
    return token


class IncompatibleResult(RemoteWorkerError): ...


def _heading_to_wire(heading: SectionHeading) -> dict[str, Any]:
    payload = asdict(heading)
    payload["ordinal"] = asdict(heading.ordinal) if heading.ordinal is not None else None
    return payload


def _heading_from_wire(payload: dict[str, Any]) -> SectionHeading:
    raw = dict(payload)
    ordinal = raw.pop("ordinal", None)
    if ordinal is not None:
        ordinal = Ordinal(**{**ordinal, "parts": tuple(ordinal["parts"])})
    return SectionHeading(**raw, ordinal=ordinal)


def parsed_to_wire(parsed: ParsedArtifact | None) -> dict[str, Any] | None:
    if parsed is None:
        return None
    return {
        "id": parsed.id,
        "source_id": parsed.source_id,
        "path": str(parsed.path),
        "relative_path": parsed.relative_path,
        "type": parsed.type,
        "mime_type": parsed.mime_type,
        "size_bytes": parsed.size_bytes,
        "sha256": parsed.sha256,
        "mtime": parsed.mtime,
        "git_branch": parsed.git_branch,
        "git_commit": parsed.git_commit,
        "chunks": [asdict(chunk) for chunk in parsed.chunks],
        "headings": [_heading_to_wire(heading) for heading in parsed.headings],
        "chunk_plan": parsed.chunk_plan,
        "okf": parsed.okf,
        "page_lines": parsed.page_lines,
    }


def parsed_from_wire(payload: dict[str, Any] | None) -> ParsedArtifact | None:
    if payload is None:
        return None
    plan = payload.get("chunk_plan")
    if plan is not None and plan.get("planner") != PLANNER_VERSION:
        raise IncompatibleResult(
            f"worker planned chunks with {plan.get('planner')!r}, this process with "
            f"{PLANNER_VERSION!r}"
        )
    if "okf" not in payload and str(payload.get("relative_path", "")).lower().endswith(".md"):
        raise IncompatibleResult("worker predates OKF parsing; preparing locally")
    if "page_lines" not in payload and str(payload.get("relative_path", "")).lower().endswith(
        ".pdf"
    ):
        raise IncompatibleResult("worker predates page numbers; preparing locally")
    return ParsedArtifact(
        id=str(payload["id"]),
        source_id=str(payload["source_id"]),
        path=str(payload["path"]),
        relative_path=str(payload["relative_path"]),
        type=str(payload["type"]),
        mime_type=payload.get("mime_type"),
        size_bytes=int(payload["size_bytes"]),
        sha256=str(payload["sha256"]),
        mtime=str(payload["mtime"]),
        git_branch=payload.get("git_branch"),
        git_commit=payload.get("git_commit"),
        chunks=[_chunk_from_wire(row) for row in payload.get("chunks") or []],
        headings=[_heading_from_wire(row) for row in payload.get("headings") or []],
        chunk_plan=plan,
        okf=payload.get("okf"),
        page_lines=payload.get("page_lines"),
    )


_CHUNK_FIELDS = frozenset(field.name for field in fields(TextChunk))


def _chunk_from_wire(row: dict[str, Any]) -> TextChunk:
    return TextChunk(**{key: value for key, value in row.items() if key in _CHUNK_FIELDS})


def task_payload(
    source: SourceConfig,
    item: ConnectorItem,
    payload: ConnectorPayload,
    git_metadata: tuple[str | None, str | None, bool] | None,
    extractor_settings: ExtractorSettings | None = None,
) -> dict[str, Any]:
    return {
        "source": {
            "name": source.name,
            "type": source.type.value,
            "path": str(source.path),
            "chunking": source.chunking.model_dump(mode="json"),
            "taxonomy": source.taxonomy.model_dump(mode="json"),
        },
        "item": asdict(item),
        "payload": {
            "content_base64": base64.b64encode(payload.content).decode("ascii"),
            "mime_type": payload.mime_type,
            "size_bytes": payload.size_bytes,
            "sha256": payload.sha256,
            "mtime": payload.mtime,
            "metadata": payload.metadata,
        },
        "git_metadata": list(git_metadata) if git_metadata is not None else None,
        "extractor": (
            extractor_settings.model_dump(mode="json") if extractor_settings is not None else None
        ),
    }


def prepare_task(task: dict[str, Any]) -> dict[str, Any] | None:
    source = PheasantConfig.model_validate({"sources": [task["source"]]}).sources[0]
    item = ConnectorItem(**task["item"])
    extractor_raw = task.get("extractor")
    extractor_settings = (
        PheasantConfig.model_validate(
            {"ingestion": {"extractor": extractor_raw}}
        ).ingestion.extractor
        if isinstance(extractor_raw, dict)
        else None
    )
    html_text = bool(extractor_settings and extractor_settings.html_text)
    if not _remote_preparation_path(item.relative_path, html_text=html_text):
        raise RemoteWorkerError(
            f"Remote preparation does not support this content type: {item.relative_path}"
        )
    raw = task["payload"]
    payload = ConnectorPayload(
        item=item,
        content=base64.b64decode(raw["content_base64"], validate=True),
        mime_type=raw.get("mime_type"),
        size_bytes=raw.get("size_bytes"),
        sha256=raw.get("sha256"),
        mtime=raw.get("mtime"),
        metadata=raw.get("metadata") or {},
    )
    git_raw = task.get("git_metadata")
    git_metadata = tuple(git_raw) if git_raw is not None else None
    extractor = None
    if Path(item.relative_path).suffix.lower() in REMOTE_DOCUMENT_EXTENSIONS or html_text:
        if extractor_settings is None:
            raise RemoteWorkerError(
                f"Remote document preparation requires extractor settings: {item.relative_path}"
            )
        extractor = build_extractor(extractor_settings)
    parsed = parse_connector_payload(  # type: ignore[arg-type]
        source,
        item,
        payload,
        git_metadata,
        extractor=extractor,
    )
    return parsed_to_wire(parsed)


class ResultCache:
    def __init__(self, maxsize: int = 256) -> None:
        self._maxsize = max(1, int(maxsize))
        self._entries: OrderedDict[str, dict[str, Any] | None] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> tuple[bool, dict[str, Any] | None]:
        with self._lock:
            if key in self._entries:
                self._entries.move_to_end(key)
                self.hits += 1
                return True, self._entries[key]
            self.misses += 1
            return False, None

    def put(self, key: str, value: dict[str, Any] | None) -> None:
        with self._lock:
            self._entries[key] = value
            self._entries.move_to_end(key)
            while len(self._entries) > self._maxsize:
                self._entries.popitem(last=False)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


class DeadlineExceeded(RemoteWorkerError): ...


def prepare_batch_tasks(
    tasks: list[dict[str, Any]],
    keys: list[str] | None = None,
    *,
    cache: ResultCache | None = None,
    deadline: Any = None,
) -> list[dict[str, Any]]:
    supplied = list(keys or [])
    results: list[dict[str, Any]] = []
    for position, task in enumerate(tasks):
        if deadline is not None and position:
            remaining = deadline()
            if remaining is not None and remaining <= 0:
                raise DeadlineExceeded(
                    f"caller deadline passed after {position} of {len(tasks)} tasks"
                )
        key = supplied[position] if position < len(supplied) else ""
        if cache is not None and key:
            found, cached = cache.get(key)
            if found:
                results.append({"parsed": cached})
                continue
        parsed = prepare_task(task)
        if cache is not None and key:
            cache.put(key, parsed)
        results.append({"parsed": parsed})
    return results


def prepare_remote(
    endpoint: str,
    token: str,
    task: dict[str, Any],
    *,
    timeout: float,
) -> ParsedArtifact | None:
    url = endpoint.rstrip("/") + "/internal/indexing/prepare"
    request = Request(
        url,
        data=json.dumps(task, separators=(",", ":")).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "pheasant-index-coordinator/1",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise RemoteWorkerError(f"Remote preparation failed at {url}: {exc}") from exc
    return parsed_from_wire(body.get("parsed"))
