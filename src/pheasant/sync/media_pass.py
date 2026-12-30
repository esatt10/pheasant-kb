from __future__ import annotations

import contextlib
import hashlib
import logging
import mimetypes
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path
from typing import Any

from pheasant.config.schema import DEFAULT_INCLUDES
from pheasant.ingestion.chunking import TextChunk
from pheasant.ingestion.pipeline import ParsedArtifact, sha256_bytes, sha256_file, utc_now
from pheasant.media import choices, kinds, records
from pheasant.media import pictures as vectors
from pheasant.media.library import library, pending
from pheasant.media.marking import seeks_sponsors
from pheasant.media.reader import finished
from pheasant.persistence import media_tables as tables
from pheasant.sync.content_guard_pass import GuardPass
from pheasant.sync.preparation import _PreparedItem

logger = logging.getLogger(__name__)

SIDECARS = {
    kinds.PICTURE: (".caption.txt",),
    kinds.VIDEO: (".transcript.txt", ".vtt", ".srt"),
    kinds.AUDIO: (".transcript.txt", ".vtt", ".srt"),
    kinds.PAGES: (".extract.txt",),
    kinds.SLIDES: (),
}
CARD = "card"
ONLINE_TYPES = frozenset({"web_collection", "media_links"})
FOLDER_TYPES = frozenset({"document_folder", "single_file", "gdrive", "sharepoint"})
MOST_SIDECAR_BYTES = 8 << 20


def wanted_kinds(settings: Any) -> set[str]:
    out: set[str] = set()
    if settings.pages != "off":
        out |= {kinds.PICTURE, kinds.PAGES, kinds.SLIDES}
    if settings.recordings != "off":
        out |= {kinds.VIDEO, kinds.AUDIO}
    return out


def _globs(suffixes: frozenset[str]) -> list[str]:
    return [f"**/*{case}" for s in sorted(suffixes) for case in (s, s.upper())]


def widen(engine: Any, source: Any) -> Any:
    settings, _ = choices.for_source(engine.config, engine.state, source.name)
    held = {str(pattern).lower() for pattern in source.include or ()}
    media = {f"**/*{suffix}" for suffix in kinds.PICTURES | kinds.RECORDINGS | {".pdf"}}
    kind = getattr(source.type, "value", str(source.type))
    if not held or not (kind in FOLDER_TYPES or held & media):
        return source
    if kind not in FOLDER_TYPES and list(source.include) == list(DEFAULT_INCLUDES):
        return source
    jobs = engine.state.rows("SELECT 1 FROM media_jobs WHERE source_id=? LIMIT 1", (source.name,))
    if not settings.on and not jobs:
        return source
    more: list[str] = []
    if settings.pages != "off" or jobs:
        more += _globs(kinds.PICTURES)
    if settings.recordings != "off" or jobs:
        more += _globs(kinds.RECORDINGS)
    source.include = [*source.include, *(p for p in more if p not in source.include)]
    return source


def guard(engine: Any, source: Any, connector: Any) -> Any:
    inner = GuardPass.for_source(engine, source, connector)
    settings, kb_id = choices.for_source(engine.config, engine.state, source.name)
    jobs = {
        str(row["relative_path"]): dict(row)
        for row in engine.state.rows("SELECT * FROM media_jobs WHERE source_id=?", (source.name,))
    }
    linked = getattr(source.type, "value", str(source.type)) == "media_links"
    if not settings.on and not jobs and not linked:
        return inner
    return MediaPass(inner, engine, source, connector, settings, kb_id, jobs)


def prepared(engine: Any, held: Any) -> Any:
    return held.prepared_items if isinstance(held, MediaPass) else engine._prepared_items


def placeholder(relative_path: str, kind: str) -> TextChunk:
    name = Path(relative_path).stem.replace("_", " ").replace("-", " ").strip()
    said = {kinds.VIDEO: "video file", kinds.AUDIO: "sound file"}.get(kind, "picture")
    return TextChunk(0, f"{name} ({said}: {Path(relative_path).name})", 1, 1, name)


class _Keeping:
    def __init__(self, inner: Any, held: MediaPass) -> None:
        self._inner = inner
        self._held = held

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def read_item(self, item: Any) -> Any:
        kept = self._held.kept_copy(item)
        if kept is not None:
            from pheasant.sync.connectors import ConnectorPayload

            content = kept.read_bytes()
            return ConnectorPayload(
                item, content, item.mime_type, len(content), sha256_bytes(content), item.mtime
            )
        payload = self._inner.read_item(item)
        self._held.saw(item, payload)
        return payload


@dataclass
class MediaPass:
    inner: Any
    engine: Any
    source: Any
    connector: Any
    settings: Any
    kb_id: str
    jobs: dict[str, dict[str, Any]]
    files: dict[str, Path] = field(default_factory=dict)
    built: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    applying: dict[str, dict[str, Any]] = field(default_factory=dict)
    sidecars: dict[str, str | None] = field(default_factory=dict)

    def __getattr__(self, name: str) -> Any:
        if name == "inner":
            raise AttributeError(name)
        return getattr(self.inner, name)

    @property
    def state(self) -> Any:
        return self.engine.state

    @property
    def origin(self) -> str:
        kind = getattr(self.source.type, "value", str(self.source.type))
        return "online" if kind in ONLINE_TYPES else "own"

    def mode_for(self, kind: str) -> str:
        held = (
            self.settings.pages if kind not in kinds.RECORDINGS_KINDS else self.settings.recordings
        )
        return "read" if kind == kinds.PICTURE else held

    def kept_copy(self, item: Any) -> Path | None:
        row = self.jobs.get(item.relative_path)
        if row is None or row["state"] != tables.READY or not row.get("file_path"):
            return None
        path = Path(row["file_path"])
        return path if "media-pending" in str(path) and path.is_file() else None

    def saw(self, item: Any, payload: Any) -> None:
        kind = kinds.kind_of(item.relative_path)
        local = (item.metadata or {}).get("path")
        if kind not in wanted_kinds(self.settings) or (local and Path(local).is_file()):
            return
        if payload.content and item.relative_path not in self.files:
            self.files[item.relative_path] = self._spool(item.relative_path, payload.content)

    def _spool(self, relative_path: str, content: bytes) -> Path:
        folder = pending(self.engine.config)
        folder.mkdir(parents=True, exist_ok=True)
        name = hashlib.sha256(f"{self.source.name}\x1f{relative_path}".encode()).hexdigest()[:32]
        target = folder / f"{name}{kinds.suffix_of(relative_path)}"
        partial = target.with_name(f".{name}.{uuid.uuid4().hex}")
        partial.write_bytes(content)
        os.replace(partial, target)
        return target

    def _beside(self, item: Any, kind: str) -> str | None:
        given = (item.metadata or {}).get("captions")
        if given:
            return f"given.vtt\n{given}"
        local = (item.metadata or {}).get("path")
        if not local:
            return None
        path = Path(local)
        for suffix in SIDECARS[kind]:
            for found in (path.with_name(path.name + suffix), path.with_suffix(suffix)):
                with contextlib.suppress(OSError):
                    if found.is_file() and found.stat().st_size <= MOST_SIDECAR_BYTES:
                        return f"{found.name}\n{found.read_text('utf-8', 'replace')}"
        return None

    def _kind(self, item: Any) -> str | None:
        local = (item.metadata or {}).get("path")
        stated = (item.metadata or {}).get("media_kind")
        if stated:
            return str(stated)
        if local and Path(local).is_file():
            return kinds.kind_of_path(item.relative_path, Path(local))
        return kinds.kind_of(item.relative_path)

    def prepared_items(
        self,
        connector: Any,
        source: Any,
        mode: str,
        artifacts: dict[str, Any],
        git_metadata: Any,
        items: list[Any],
        idle: Any = None,
    ) -> Iterator[_PreparedItem]:
        wanted = wanted_kinds(self.settings)
        usual, ours = [], []
        for position, item in enumerate(items, start=1):
            if (item.metadata or {}).get("card"):
                ours.append((position, item, CARD, None))
                continue
            kind = self._kind(item)
            row = self.jobs.get(item.relative_path)
            broken = "archive_error" in (item.metadata or {})
            if kind is None or broken or (kind not in wanted and row is None):
                usual.append(item)
            elif kind in {kinds.PAGES, kinds.SLIDES}:
                self._page_item(item, kind, row, artifacts, mode)
                usual.append(item)
            else:
                ours.append((position, item, kind, row))
        proxy = _Keeping(connector, self)
        yield from self.engine._prepared_items(
            proxy, source, mode, artifacts, git_metadata, usual, idle=idle
        )
        for position, item, kind, row in ours:
            if idle is not None:
                idle()
            if kind == CARD:
                yield self._card_item(mode, artifacts, position, item)
                continue
            yield self._own_item(proxy, mode, artifacts, git_metadata, position, item, kind, row)

    def _page_item(
        self, item: Any, kind: str, row: dict | None, artifacts: dict[str, Any], mode: str
    ) -> None:
        self.sidecars[item.relative_path] = self._beside(item, kind)
        if row is not None and row["state"] == tables.READY:
            artifacts.pop(item.relative_path, None)
            return
        previous = artifacts.get(item.relative_path)
        local = (item.metadata or {}).get("path")
        if mode != "incremental" or previous is None or not local:
            return
        if kind not in wanted_kinds(self.settings):
            return
        self._want(
            str(previous["artifact_id"]), item, kind, str(previous["sha256"]), Path(local), row
        )

    def _content(self, sha256: str, sidecar: str | None) -> str:
        beside = hashlib.sha256(sidecar.encode()).hexdigest() if sidecar else ""
        return tables.content_id(self.kb_id, sha256, beside)

    def _settled(self, content: str, kind: str, mode: str) -> bool:
        if finished(self.state, content, mode) is None:
            return False
        if kind not in kinds.RECORDINGS_KINDS or not self.seeks_sponsors:
            return True
        return tables.part(self.state, content, "sponsors") is not None

    @cached_property
    def seeks_sponsors(self) -> bool:
        chosen = tables.source_choices(self.state, self.source.name)
        return seeks_sponsors(self.settings, chosen, self.origin)

    def _want(
        self, artifact_id: str, item: Any, kind: str, sha256: str, file: Path, row: dict | None
    ) -> dict[str, Any]:
        sidecar = self.sidecars.get(item.relative_path)
        content = self._content(sha256, sidecar)
        mode = self.mode_for(kind)
        same = (
            row is not None
            and row["artifact_id"] == artifact_id
            and row["content_id"] == content
            and row["mode"] == mode
        )
        if same and row is not None:
            if row.get("code") == tables.GONE and file.is_file():
                again = {"state": tables.MEASURING, "code": None, "reason": None}
                tables.change(self.state, artifact_id, file_path=str(file), **again)
                return {**row, **again, "file_path": str(file)}
            if row["file_path"] != str(file):
                tables.change(self.state, artifact_id, file_path=str(file))
            return row
        wanted = {
            "artifact_id": artifact_id,
            "kb_id": self.kb_id,
            "source_id": self.source.name,
            "relative_path": item.relative_path,
            "sha256": sha256,
            "content_id": content,
            "kind": kind,
            "mode": mode,
            "origin": self.origin,
            "file_path": str(file),
            "sidecar": sidecar,
            "state": tables.READY if self._settled(content, kind, mode) else tables.MEASURING,
        }
        tables.want(self.state, wanted)
        if row is not None and row["content_id"] != content:
            library(self.engine.config).forget(tables.orphans(self.state, {str(row["content_id"])}))
        self.jobs[item.relative_path] = {**(row or {}), **wanted}
        return self.jobs[item.relative_path]

    def _own_item(
        self,
        connector: Any,
        mode: str,
        artifacts: dict[str, Any],
        git_metadata: Any,
        position: int,
        item: Any,
        kind: str,
        row: dict | None,
    ) -> _PreparedItem:
        from pheasant import cancel_scope
        from pheasant.sync.connectors import ConnectorUnavailable, ItemNotModified

        previous = artifacts.get(item.relative_path)
        refused = self.engine._decide_before_read("full", artifacts, position, item)
        if refused is not None:
            return refused
        ready = row is not None and row["state"] == tables.READY
        local = (item.metadata or {}).get("path")
        unchanged = _PreparedItem(position, item, previous, skipped=True, transfer_skipped=True)
        try:
            if local and Path(local).is_file():
                file, sha256 = Path(local), sha256_file(Path(local))
            elif ready and row is not None and previous is not None:
                file, sha256 = Path(str(row["file_path"] or "")), str(row["sha256"])
            else:
                fetch = getattr(self.connector, "fetch_media", None)
                if callable(fetch) and item.metadata.get("media_kind"):
                    file = Path(fetch(item, pending(self.engine.config)))
                    sha256 = sha256_file(file)
                else:
                    payload = connector.read_item(item)
                    if not payload.content:
                        return unchanged
                    sha256 = sha256_bytes(payload.content)
                    file = self.files[item.relative_path]
        except ItemNotModified:
            return unchanged
        except (ConnectorUnavailable, cancel_scope.Stopped):
            raise
        except Exception as exc:  # noqa: BLE001 - one unreadable item is not the source
            said = f"{type(exc).__name__}: {exc}"[:500]
            code = getattr(exc, "code", None)
            status = code if isinstance(code, int) else None
            return _PreparedItem(
                position, item, previous, skipped=True, read_error=said, read_status=status
            )
        branch, commit = (git_metadata or (None, None, False))[:2]
        artifact_id = f"file:{self.source.name}:{item.relative_path}:branch={branch or 'none'}"
        self.sidecars[item.relative_path] = self._beside(item, kind)
        if kind in wanted_kinds(self.settings):
            job = self._want(artifact_id, item, kind, sha256, file, row)
        else:
            job = row or {}
        ready = job.get("state") == tables.READY
        if mode == "incremental" and previous and previous.get("sha256") == sha256 and not ready:
            return unchanged
        chunks, places = [placeholder(item.relative_path, kind)], [None]
        if job:
            record = finished(self.state, job["content_id"], job["mode"])
            if record is not None:
                chunks, places = self._chunks(item, kind, record)
                self.applying[artifact_id] = {**job, "artifact_id": artifact_id}
        self.built[item.relative_path] = places
        return _PreparedItem(
            position,
            item,
            previous,
            parsed=ParsedArtifact(
                id=artifact_id,
                source_id=self.source.name,
                path=Path(local) if local else item.uri,
                relative_path=item.relative_path,
                type="image" if kind == kinds.PICTURE else kind,
                mime_type=kinds.mime_of(item.relative_path)
                or item.mime_type
                or mimetypes.guess_type(item.relative_path)[0],
                size_bytes=file.stat().st_size if file.is_file() else int(item.size_bytes or 0),
                sha256=sha256,
                mtime=item.mtime or utc_now(),
                git_branch=branch,
                git_commit=commit,
                chunks=chunks,
            ),
            fetched=True,
            media=self._small(file, kind),
        )

    def _card_item(
        self, mode: str, artifacts: dict[str, Any], position: int, item: Any
    ) -> _PreparedItem:
        previous = artifacts.get(item.relative_path)
        refused = self.engine._decide_before_read("full", artifacts, position, item)
        if refused is not None:
            return refused
        if mode == "incremental" and previous and previous.get("sha256") == item.sha256:
            return _PreparedItem(position, item, previous, skipped=True, transfer_skipped=True)
        artifact_id = f"file:{self.source.name}:{item.relative_path}:branch=none"
        chunks, places = item.metadata["card"]
        content = tables.content_id(self.kb_id, item.uri)
        self.applying[artifact_id] = {"content_id": content, "kind": CARD}
        self.built[item.relative_path] = places
        parsed = ParsedArtifact(
            id=artifact_id,
            source_id=self.source.name,
            path=item.uri,
            relative_path=item.relative_path,
            type="video_link",
            mime_type="text/markdown",
            size_bytes=int(item.size_bytes or 0),
            sha256=str(item.sha256),
            mtime=item.mtime or utc_now(),
            git_branch=None,
            git_commit=None,
            chunks=chunks,
        )
        return _PreparedItem(position, item, previous, parsed=parsed, fetched=True)

    def _small(self, file: Path, kind: str) -> bytes | None:
        from pheasant.ingestion.media import MAX_MEDIA_BYTES

        shown = kind == kinds.PICTURE and kinds.suffix_of(file.name) in kinds.WEB_PICTURES
        if not shown or not file.is_file() or file.stat().st_size > MAX_MEDIA_BYTES:
            return None
        return file.read_bytes()

    def _chunks(self, item: Any, kind: str, record: dict[str, Any]) -> tuple[list, list]:
        name = Path(item.relative_path).stem.replace("_", " ").replace("-", " ").strip()
        title = str((item.metadata or {}).get("title") or "") or name
        if kind == kinds.PICTURE:
            authored = self.sidecars.get(item.relative_path)
            words = authored.partition("\n")[2].strip() if authored else None
            return records.picture(title, record["units"], words)
        held = {**record, "units": self._marked(record, item)}
        if (item.metadata or {}).get("title"):
            held["title"] = title
        chunks, places = records.recording(title, held)
        address = (item.metadata or {}).get("url")
        if address:
            for place in places:
                seconds = int(place.get("start_ms") or 0) // 1000
                place["link"] = f"{address}#t={seconds}" if seconds else address
        return chunks, places

    def _marked(self, record: dict[str, Any], item: Any) -> list[dict[str, Any]]:
        row = self.jobs[item.relative_path]
        said = tables.marks(self.state, row["content_id"])
        asks = "ask_sponsors" in (record.get("notes") or [])
        units = []
        for unit in record["units"]:
            found = unit.get("sponsor")
            if found and not self.seeks_sponsors:
                unit = {name: value for name, value in unit.items() if name != "sponsor"}
            elif asks and found and found.get("mark") == "sure":
                unit = {**unit, "sponsor": {**found, "mark": "ask"}}
            units.append(tables.with_mark(unit, said))
        return units

    def screen(self, parsed: Any, artifacts: dict[str, Any]) -> Any:
        path = parsed.relative_path
        kind = kinds.kind_of(path)
        places = self.built.pop(path, None)
        paged = places is None and kind in {kinds.PAGES, kinds.SLIDES}
        job = None
        if paged and (kind in wanted_kinds(self.settings) or path in self.jobs):
            job = self.jobs.get(path)
            sidecar = self.sidecars.get(path)
            content = self._content(parsed.sha256, sidecar)
            mode = self.mode_for(kind) if kind in wanted_kinds(self.settings) else job["mode"]  # type: ignore[index]
            record = finished(self.state, content, mode)
            if record is not None:
                word = "Page" if kind == kinds.PAGES else "Slide"
                chunks, places = records.pages(parsed.chunks, record["units"], word)
                parsed = replace(parsed, chunks=chunks)
        screened = self.inner.screen(parsed, artifacts)
        if screened is None:
            tables.place(self.state, parsed.id, [])
            self.state.execute("DELETE FROM media_jobs WHERE artifact_id=?", (parsed.id,))
            self.applying.pop(parsed.id, None)
            return None
        if paged and kind in wanted_kinds(self.settings):
            local = self.files.get(path) or Path(str(parsed.path))
            if local.is_file():
                job = self._want(
                    parsed.id, _Named(path), kind, parsed.sha256, local, self.jobs.get(path)
                )
        if job is not None and places is not None:
            self.applying[parsed.id] = {**job, "artifact_id": parsed.id}
        self._place(screened, places or [])
        return screened

    def _place(self, parsed: Any, places: list[dict[str, Any] | None]) -> None:
        job = self.applying.get(parsed.id)
        scanner = getattr(self.inner, "scanner", None)
        rows = []
        for chunk, place in zip(parsed.chunks, places, strict=False):
            if place is None or job is None:
                continue
            if scanner is not None:
                clean = _masked(place, scanner)
                if clean != place:
                    hidden = {"still", "stills", "slide_still", "regions"}
                    clean = {name: held for name, held in clean.items() if name not in hidden}
                place = clean
            chunk_id = (
                f"chunk:{self.source.name}:{parsed.relative_path}:"
                f"sha256={chunk.text_hash}:chunk={chunk.index:04d}"
            )
            rows.append((chunk_id, self.source.name, job["content_id"], place))
        tables.place(self.state, parsed.id, rows)

    def finish(self, artifacts: dict[str, Any], details: dict[str, Any]) -> int:
        removed = self.inner.finish(artifacts, details)
        held = {str(entry.get("artifact_id")) for entry in artifacts.values()}
        done = 0
        store = self._store()
        for artifact_id, job in self.applying.items():
            if artifact_id not in held or job["kind"] == CARD:
                continue
            if store is not None:
                self._vectors(store, artifact_id, job)
            if job["state"] == tables.READY:
                tables.change(self.state, artifact_id, state=tables.APPLIED)
                if "media-pending" in str(job.get("file_path")):
                    Path(job["file_path"]).unlink(missing_ok=True)
            done += 1
        if store is not None and done:
            with contextlib.suppress(Exception):
                store.flush()
        if done:
            details["media_read"] = done
        return removed

    def _store(self) -> Any:
        if not self.applying or vectors.embedder(self.engine.config) is None:
            return None
        try:
            return vectors.open_store(self.engine.config)
        except Exception:  # noqa: BLE001 - words are searchable without picture vectors
            logger.warning("picture vectors could not be opened", exc_info=True)
            return None

    def _vectors(self, store: Any, artifact_id: str, job: dict[str, Any]) -> None:
        by_still: dict[str, str] = {}
        for place in tables.of_artifact(self.state, artifact_id):
            for still in (*place.get("stills", ()), place.get("still"), place.get("slide_still")):
                if still:
                    by_still.setdefault(still, place["chunk_id"])
            for page in place.get("pages") or ():
                by_still.setdefault(f"page-{int(page):05d}", place["chunk_id"])
        ids, rows, payloads = [], [], []
        for part in tables.parts(self.state, job["content_id"], "vector").values():
            chunk = by_still.get(part["still"])
            if chunk is None:
                continue
            ids.append(vectors.vector_id(chunk, part["still"]))
            rows.append(vectors.unpack(part["v"]))
            payloads.append({"source_id": self.source.name, "artifact_id": artifact_id})
        try:
            store.delete(artifact_id=artifact_id)
            if ids:
                store.upsert(ids, rows, payloads)
        except Exception:  # noqa: BLE001 - words are searchable without picture vectors
            logger.warning("%s: picture vectors were not saved", artifact_id, exc_info=True)


@dataclass(frozen=True)
class _Named:
    relative_path: str


def _masked(value: Any, scanner: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        return {name: _masked(held, scanner, name) for name, held in value.items()}
    if isinstance(value, list):
        return [_masked(held, scanner, key) for held in value]
    if isinstance(value, str) and key in {"text", "said", "shown", "seen", "sponsor"}:
        return scanner.mask_text(value)[0]
    return value


def after_sync(engine: Any, source_name: str, mode: str, result: Any) -> None:
    from pheasant.sync import page_video_pass

    page_video_pass.after_sync(engine, source_name)
    gone = tables.forget_gone(engine.state, source_name)
    if gone:
        library(engine.config).forget(gone)
