from __future__ import annotations

import hashlib
import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol, runtime_checkable

from pheasant.artifacts.normalize import acl_class_for, normalized_digest
from pheasant.config.schema import PheasantConfig, SourceConfig, SourceType
from pheasant.registry.kb_names import owner_of

logger = logging.getLogger(__name__)


@runtime_checkable
class ReinforcementIndex(Protocol):
    def find(self, canon_digest: str, *, now: str) -> str | None: ...

    def foldable(self, record_id: str, *, now: str) -> str | None: ...

    def reinforce(self, record_id: str, *, submitted_text: str, now: datetime) -> None: ...


MEMORY_RECORD_VERSION = 2
VALID_SCOPES = ("session", "user", "org")

DEFAULT_KIND = "fact"
VALID_KINDS = (
    *("fact", "decision", "dead_end", "how_to"),
    *("alias", "preference", "exclusion"),
)

_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.S)

_FORBIDDEN_IN_FIELD = ("\n", "\r")


def _checked_field(name: str, value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value)
    if any(char in text for char in _FORBIDDEN_IN_FIELD):
        raise ValueError(f"memory {name} must not contain a line break")
    return text


def _checked_instant(name: str, value: str | None) -> str | None:
    text = _checked_field(name, value)
    if text is None:
        return None
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"memory {name} must be an ISO-8601 instant, got {value!r}") from None
    return text


def strip_frontmatter(text: str) -> tuple[str, int]:
    match = _FRONTMATTER_RE.match(text or "")
    if not match:
        return text, 0
    body = text[match.end() :]
    content = body.lstrip("\r\n")
    consumed = body[: len(body) - len(content)]
    return content, match.group(0).count("\n") + consumed.count("\n")


def _digest_input(
    scope: str,
    subject: str | None,
    text: str,
    kind: str,
    written_by: str | None,
    valid_from: str,
    valid_until: str | None,
    asserted_at: str,
) -> str:
    base = f"{scope}|{subject or ''}|{text}"
    extras: list[str] = []
    if kind != DEFAULT_KIND:
        extras.append(f"kind={kind}")
    if written_by:
        extras.append(f"by={written_by}")
    if valid_from and valid_from != asserted_at:
        extras.append(f"from={valid_from}")
    if valid_until:
        extras.append(f"until={valid_until}")
    return base + ("|" + "|".join(extras) if extras else "")


def artifact_source(
    config: PheasantConfig, state: object | None = None, kb_id: str | None = None
) -> SourceConfig | None:
    configured = config.knowledge_base_id
    owner = kb_id or configured
    for source in config.sources:
        if (
            source.enabled
            and source.type in {SourceType.memory, SourceType.artifact}
            and owner_of(source.name, configured) == owner
        ):
            return source
    if state is None:
        return None
    try:
        rows = state.rows(  # type: ignore[attr-defined]
            "SELECT name, config_json FROM sources WHERE type IN ('memory','artifact') "
            "AND enabled=1 ORDER BY name"
        )
    except Exception:  # pragma: no cover - defensive; a missing table is not fatal
        return None
    for row in rows:
        if owner_of(str(row["name"]), configured) != owner:
            continue
        try:
            import json

            payload = json.loads(row["config_json"])
            resolved = PheasantConfig.model_validate({"sources": [payload]}).sources[0]
        except Exception:  # pragma: no cover - a malformed row is not fatal
            continue
        config.sources.append(resolved)
        return resolved
    return None


def record_owners(config: PheasantConfig, state: object) -> list[str]:
    rows = state.rows(  # type: ignore[attr-defined]
        "SELECT name FROM sources WHERE type IN ('memory','artifact') AND enabled=1"
    )
    return sorted({owner_of(str(row["name"]), config.knowledge_base_id) for row in rows})


@dataclass(frozen=True)
class ConsolidationReport:
    archived_superseded: tuple[str, ...]
    archived_expired: tuple[str, ...]
    kept: int

    @property
    def archived(self) -> int:
        return len(self.archived_superseded) + len(self.archived_expired)

    def as_dict(self) -> dict[str, object]:
        return {
            "archived_superseded": list(self.archived_superseded),
            "archived_expired": list(self.archived_expired),
            "archived": self.archived,
            "kept": self.kept,
        }


@dataclass(frozen=True)
class ArtifactRecord:
    record_id: str
    scope: str
    subject: str | None
    text: str
    asserted_at: str
    supersedes: str | None
    tags: tuple[str, ...]
    path: Path
    kind: str = DEFAULT_KIND
    written_by: str | None = None
    valid_from: str = ""
    valid_until: str | None = None

    schema_version: int = MEMORY_RECORD_VERSION

    def as_dict(self) -> dict[str, object]:
        return {
            "record_id": self.record_id,
            "scope": self.scope,
            "subject": self.subject,
            "text": self.text,
            "asserted_at": self.asserted_at,
            "supersedes": self.supersedes,
            "tags": list(self.tags),
            "path": str(self.path),
            "schema_version": self.schema_version,
            "kind": self.kind,
            "written_by": self.written_by,
            "valid_from": self.valid_from or self.asserted_at,
            "valid_until": self.valid_until,
        }


def _supersession_instants(records: list[MemoryRecord]) -> dict[str, str]:
    out: dict[str, str] = {}
    for record in records:
        target = record.supersedes
        if not target or not record.asserted_at:
            continue
        previous = out.get(target)
        if previous is None or record.asserted_at < previous:
            out[target] = record.asserted_at
    return out


class ArtifactRecordStore:
    def __init__(self, root: Path | str, *, pool: str | None = None):
        self.root = Path(root)
        self.pool = pool
        self._record_cache: dict[Path, tuple[int, int, MemoryRecord]] = {}
        self.last_outcome: str | None = None
        self.last_fold: str | None = None

    def append(
        self,
        text: str,
        *,
        scope: str = "user",
        subject: str | None = None,
        supersedes: str | None = None,
        tags: tuple[str, ...] | list[str] = (),
        now: datetime | None = None,
        kind: str = DEFAULT_KIND,
        written_by: str | None = None,
        valid_from: str | None = None,
        valid_until: str | None = None,
        reinforcement: ReinforcementIndex | None = None,
        writer: Callable[[Path, str], None] | None = None,
    ) -> tuple[MemoryRecord, bool]:
        text = (text or "").strip()
        if not text:
            raise ValueError("memory text must be a non-empty string")
        if scope not in VALID_SCOPES:
            raise ValueError(f"memory scope must be one of {VALID_SCOPES}, got {scope!r}")
        if kind not in VALID_KINDS:
            raise ValueError(f"memory kind must be one of {VALID_KINDS}, got {kind!r}")
        subject = _checked_field("subject", subject)
        supersedes = _checked_field("supersedes", supersedes)
        written_by = _checked_field("written_by", written_by)
        tags = tuple(str(_checked_field("tag", tag)) for tag in tags)
        instant = (now or datetime.now(tz=UTC)).astimezone(UTC).replace(microsecond=0)
        asserted_at = instant.isoformat().replace("+00:00", "Z")
        valid_from = _checked_instant("valid_from", valid_from) or asserted_at
        valid_until = _checked_instant("valid_until", valid_until)
        digest = hashlib.blake2b(
            (
                _digest_input(
                    scope, subject, text, kind, written_by, valid_from, valid_until, asserted_at
                )
                + (f"|kb={self.pool}" if self.pool else "")
            ).encode(),
            digest_size=8,
        ).hexdigest()
        record_id = f"mem-{instant.strftime('%Y%m%dT%H%M%SZ')}-{digest}"
        canon_digest = normalized_digest(
            scope=scope,
            subject=subject,
            kind=kind,
            acl_class=acl_class_for(scope, written_by),
            text=text,
        )
        existing = next(iter(sorted((self.root / scope).glob(f"mem-*-{digest}.md"))), None)
        if existing is None:
            revived = next(
                iter(sorted((self.root / scope).glob(f"mem-*-{digest}.md.archived"))), None
            )
            if revived is not None:
                record_id = revived.name[: -len(".md.archived")]
        path = self.root / scope / f"{record_id}.md"
        if existing is not None:
            folded = self._fold_target(reinforcement, self.load(existing), asserted_at)
            if folded is not None:
                self.last_outcome = "reinforced" if reinforcement is not None else "duplicate"
                self.last_fold = "exact"
                self._reinforce(reinforcement, folded, text, instant)
                return folded, False
        if reinforcement is not None:
            near_dup_id = reinforcement.find(canon_digest, now=asserted_at)
            if near_dup_id:
                near_dup_path = self.root / scope / f"{near_dup_id}.md"
                if near_dup_path.exists():
                    record = self._load_cached(near_dup_path)
                    self.last_outcome = "reinforced"
                    self.last_fold = "normalized"
                    self._reinforce(reinforcement, record, text, instant)
                    return record, False
        record = MemoryRecord(
            record_id=record_id,
            scope=scope,
            subject=subject,
            text=text,
            asserted_at=asserted_at,
            supersedes=supersedes,
            tags=tuple(tags),
            path=path,
            kind=kind,
            written_by=written_by,
            valid_from=valid_from,
            valid_until=valid_until,
        )
        if path.exists():
            folded = self._fold_target(reinforcement, self.load(path), asserted_at)
            if folded is not None:
                self.last_outcome = "reinforced" if reinforcement is not None else "duplicate"
                self.last_fold = "exact"
                self._reinforce(reinforcement, folded, text, instant)
                return folded, False
            record = self.load(path)
            self.last_outcome = "duplicate"
            self.last_fold = "exact"
            return record, False
        if writer is not None:
            writer(path, _render(record))
        else:
            write_record_file(path, _render(record))
        self.last_outcome = "created"
        self.last_fold = None
        return record, True

    def _fold_target(
        self,
        reinforcement: ReinforcementIndex | None,
        matched: MemoryRecord,
        now: str,
    ) -> MemoryRecord | None:
        if reinforcement is None:
            return matched
        try:
            target_id = reinforcement.foldable(matched.record_id, now=now)
        except Exception:
            logger.warning("fold target unresolved for %s", matched.record_id, exc_info=True)
            return matched
        if not target_id:
            return None
        if target_id == matched.record_id:
            return matched
        target_path = self.root / matched.scope / f"{target_id}.md"
        if not target_path.exists():
            return matched
        try:
            return self._load_cached(target_path)
        except (ValueError, OSError):
            return matched

    def _reinforce(
        self,
        reinforcement: ReinforcementIndex | None,
        record: MemoryRecord,
        submitted_text: str,
        now: datetime,
    ) -> None:
        if reinforcement is None:
            return
        try:
            reinforcement.reinforce(record.record_id, submitted_text=submitted_text, now=now)
        except Exception:
            logger.warning(
                "memory reinforcement not recorded for %s", record.record_id, exc_info=True
            )

    def load(self, path: Path) -> MemoryRecord:
        raw = Path(path).read_text(encoding="utf-8")
        match = _FRONTMATTER_RE.match(raw)
        if not match:
            raise ValueError(f"not a memory record (missing frontmatter): {path}")
        fields: dict[str, str] = {}
        for line in match.group(1).splitlines():
            key, _, value = line.partition(":")
            fields.setdefault(key.strip(), value.strip())
        tags = tuple(t.strip() for t in fields.get("tags", "").split(",") if t.strip())
        asserted_at = fields.get("asserted_at", "")
        try:
            version = int(fields.get("schema_version", "1"))
        except ValueError:
            version = 1
        return MemoryRecord(
            record_id=fields.get("record_id", Path(path).stem),
            scope=fields.get("memory_scope", "user"),
            subject=fields.get("memory_subject") or None,
            text=raw[match.end() :].strip(),
            asserted_at=asserted_at,
            supersedes=fields.get("supersedes") or None,
            tags=tags,
            path=Path(path),
            kind=fields.get("kind") or DEFAULT_KIND,
            written_by=fields.get("written_by") or None,
            valid_from=fields.get("valid_from") or asserted_at,
            valid_until=fields.get("valid_until") or None,
            schema_version=version,
        )

    def _load_cached(self, path: Path) -> MemoryRecord:
        stat = path.stat()
        cached = self._record_cache.get(path)
        if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
            return cached[2]
        record = self.load(path)
        self._record_cache[path] = (stat.st_mtime_ns, stat.st_size, record)
        return record

    def list_records(
        self, scope: str | None = None, *, current_only: bool = False
    ) -> list[MemoryRecord]:
        if scope is not None and scope not in VALID_SCOPES:
            raise ValueError(f"memory scope must be one of {VALID_SCOPES}, got {scope!r}")
        everything: list[MemoryRecord] = []
        for name in VALID_SCOPES:
            scope_dir = self.root / name
            if not scope_dir.is_dir():
                continue
            for path in sorted(scope_dir.glob("mem-*.md")):
                try:
                    everything.append(self._load_cached(path))
                except (ValueError, OSError):
                    logger.warning("skipping unreadable memory record: %s", path, exc_info=True)
        if current_only:
            superseded = self.superseded_ids(everything)
            everything = [r for r in everything if r.record_id not in superseded]
        if scope is not None:
            everything = [r for r in everything if r.scope == scope]
        everything.sort(key=lambda r: (r.asserted_at, r.record_id))
        return everything

    @staticmethod
    def superseded_ids(records: list[MemoryRecord]) -> set[str]:
        return {r.supersedes for r in records if r.supersedes}

    def consolidate(
        self,
        *,
        now: datetime | None = None,
        session_ttl_days: int | None = None,
        user_ttl_days: int | None = None,
        org_ttl_days: int | None = None,
        supersede_retention_days: int = 0,
        records: list[MemoryRecord] | None = None,
    ) -> ConsolidationReport:
        instant = (now or datetime.now(tz=UTC)).astimezone(UTC)
        ttls = {"session": session_ttl_days, "user": user_ttl_days, "org": org_ttl_days}
        records = self.list_records() if records is None else records
        superseded_at = _supersession_instants(records)
        archived_superseded: list[str] = []
        archived_expired: list[str] = []
        for record in records:
            is_superseded = record.record_id in superseded_at
            end_at: str | None = None
            if is_superseded:
                end_at = superseded_at[record.record_id]
            else:
                ttl_days = ttls.get(record.scope)
                if ttl_days is not None and record.asserted_at:
                    asserted = datetime.fromisoformat(record.asserted_at.replace("Z", "+00:00"))
                    if asserted.tzinfo is None:
                        asserted = asserted.replace(tzinfo=UTC)
                    deadline = asserted + timedelta(days=ttl_days)
                    if instant >= deadline:
                        end_at = deadline.isoformat().replace("+00:00", "Z")
            if end_at is None:
                continue
            end_instant = datetime.fromisoformat(str(end_at).replace("Z", "+00:00"))
            if end_instant.tzinfo is None:
                end_instant = end_instant.replace(tzinfo=UTC)
            if (instant - end_instant).days < supersede_retention_days:
                continue
            self._archive(record)
            if is_superseded:
                archived_superseded.append(record.record_id)
            else:
                archived_expired.append(record.record_id)
        kept = len(records) - len(archived_superseded) - len(archived_expired)
        return ConsolidationReport(
            archived_superseded=tuple(sorted(archived_superseded)),
            archived_expired=tuple(sorted(archived_expired)),
            kept=kept,
        )

    @staticmethod
    def archive(record: MemoryRecord) -> None:
        os.replace(record.path, record.path.parent / (record.path.name + ".archived"))

    _archive = archive


def write_record_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def _render(record: MemoryRecord) -> str:
    lines = [
        "---",
        f"schema_version: {MEMORY_RECORD_VERSION}",
        f"record_id: {record.record_id}",
        f"memory_scope: {record.scope}",
    ]
    if record.subject:
        lines.append(f"memory_subject: {record.subject}")
    lines.append(f"asserted_at: {record.asserted_at}")
    if record.supersedes:
        lines.append(f"supersedes: {record.supersedes}")
    if record.tags:
        lines.append(f"tags: {', '.join(record.tags)}")
    if record.kind != DEFAULT_KIND:
        lines.append(f"kind: {record.kind}")
    if record.written_by:
        lines.append(f"written_by: {record.written_by}")
    if record.valid_from and record.valid_from != record.asserted_at:
        lines.append(f"valid_from: {record.valid_from}")
    if record.valid_until:
        lines.append(f"valid_until: {record.valid_until}")
    lines.append("---")
    return "\n".join(lines) + "\n\n" + record.text + "\n"


MemoryRecord = ArtifactRecord
MemoryStore = ArtifactRecordStore
memory_source = artifact_source
