from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import Any

from pheasant.ingestion.content_types import MEMORY_ARTIFACT_TYPE
from pheasant.search.criteria import Exclusion, path_scope, path_scope_sql
from pheasant.services import ServiceContext
from pheasant.services.errors import DocumentNotFound, InvalidRequest
from pheasant.services.inventory import ARTIFACT_SCOPE, reader

MAX_EXCLUDE_NAMES = 50
MAX_EXCLUDED_DOCUMENTS = 500


@dataclass(frozen=True)
class Scope:
    source_name: str | None = None
    path_prefix: str | None = None
    kind: str | None = None
    exclusion: Exclusion = field(default_factory=Exclusion)
    excluded: tuple[str, ...] = ()
    unresolved: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    missing: str | None = None

    @property
    def active(self) -> bool:
        return bool(self.path_prefix or self.exclusion or self.notes or self.keywords)

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_name": self.source_name,
            "path_prefix": self.path_prefix,
            "kind": self.kind,
            "excluded": list(self.excluded),
            "unresolved": list(self.unresolved),
            "notes": list(self.notes),
            "keywords": list(self.keywords),
            "missing": self.missing,
        }


def resolve(
    context: ServiceContext,
    *,
    source_name: str | None = None,
    path_prefix: str | None = None,
    exclude_documents: list[str] | None = None,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
    strict: bool = True,
    filters: dict[str, Any] | None = None,
) -> Scope:
    from pheasant.extensions import search_within

    prefix = path_scope(path_prefix) or None
    within = search_within(context, filters)
    names = _names(exclude_documents)
    kind = _kind(context, source_name, prefix)
    scope = Scope(
        source_name=source_name, path_prefix=prefix, kind=kind, exclusion=Exclusion(within=within)
    )
    if not names:
        return scope
    if len(names) > MAX_EXCLUDE_NAMES:
        raise InvalidRequest(
            f"exclude_documents names {len(names)} documents; at most {MAX_EXCLUDE_NAMES}"
        )
    admit = reader(context, principal, principal_groups)
    rows: dict[str, Any] = {}
    unresolved: list[str] = []
    for name in names:
        found = _matches(context, name, source_name, prefix, admit)
        if not found and (
            not (source_name or prefix) or not _matches(context, name, None, None, admit)
        ):
            unresolved.append(name)
        for row in found:
            rows[str(row["id"])] = row
    if unresolved and strict:
        raise DocumentNotFound(f"{unresolved[0]} (no document by that name to exclude)")
    if len(rows) > MAX_EXCLUDED_DOCUMENTS:
        raise InvalidRequest(
            f"exclude_documents matches {len(rows)} documents; at most {MAX_EXCLUDED_DOCUMENTS}"
        )
    ordered = sorted(rows.values(), key=lambda r: (str(r["source_id"]), str(r["relative_path"])))
    exclusion = Exclusion(
        ids=frozenset(rows),
        pairs=frozenset((str(r["source_id"]), str(r["relative_path"])) for r in ordered),
        within=within,
    )
    notes = tuple(f"no document named “{name}” to leave out" for name in unresolved)
    return replace(
        scope,
        exclusion=exclusion,
        excluded=tuple(f"{r['source_id']}/{r['relative_path']}" for r in ordered),
        unresolved=tuple(unresolved),
        notes=notes,
    )


def resolve_keywords(
    context: ServiceContext,
    *,
    keyword: str | None,
    current_document: str | None,
    current_directory: str | None,
    source_name: str | None,
    path_prefix: str | None,
    exclude_documents: list[str] | None,
    used: tuple[str, ...] = (),
    filters: dict[str, Any] | None = None,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
) -> Scope:
    notes: list[str] = []
    missing: str | None = None
    if keyword == "document":
        located = locate(context, current_document, directory=False) if current_document else None
        if located:
            source_name, path_prefix = located
        else:
            held = f"; “{current_document}” is not one this region holds"
            missing = "@current"
            notes.append(
                "@current needs an open document (current_document)"
                + (held if current_document else "")
            )
    elif keyword == "directory":
        located = None
        if current_directory:
            located = locate(context, current_directory, directory=True)
        elif current_document:
            document = locate(context, current_document, directory=False)
            if document:
                located = (document[0], str(PurePosixPath(document[1]).parent).strip("."))
        if located:
            source_name, path_prefix = located[0], located[1] or None
        else:
            missing = "@dir"
            notes.append(
                "@dir needs a folder or an open document (current_directory or current_document)"
            )
    elif keyword == "wiki":
        from pheasant.services import wiki_store, wiki_upkeep

        if wiki_upkeep.visible(context, context.knowledge_base()):
            source_name, path_prefix = wiki_store.source_of(context), wiki_store.FOLDER
        else:
            missing = "@wiki"
            notes.append("The wiki is off here. An Admin can turn it on.")
    scope = resolve(
        context,
        source_name=source_name,
        path_prefix=path_prefix,
        exclude_documents=exclude_documents,
        principal=principal,
        principal_groups=principal_groups,
        strict=False,
        filters=filters,
    )
    return replace(scope, notes=(*notes, *scope.notes), keywords=used, missing=missing)


def locate(
    context: ServiceContext, locator: str | None, *, directory: bool
) -> tuple[str, str] | None:
    text = str(locator or "").strip().strip("`'\"").strip()
    if not text:
        return None
    if text.startswith("file:") and ":branch=" in text:
        rows = context.state.rows(
            "SELECT source_id, relative_path FROM artifacts WHERE id=? LIMIT 1", (text,)
        )
        if not rows:
            return None
        source, path = str(rows[0]["source_id"]), str(rows[0]["relative_path"] or "")
        return (source, str(PurePosixPath(path).parent).strip(".")) if directory else (source, path)
    head, _, rest = text.lstrip("/").partition("/")
    if not context.state.get_source(head):
        return None
    path = path_scope(rest)
    if directory:
        if not path:
            return head, ""
        where, params = path_scope_sql(path, column="relative_path")
        rows = context.state.rows(
            f"SELECT 1 AS hit FROM artifacts WHERE source_id = ?{where} LIMIT 1", (head, *params)
        )
        return (head, path) if rows else None
    rows = context.state.rows(
        "SELECT 1 AS hit FROM artifacts WHERE source_id = ? AND relative_path = ? LIMIT 1",
        (head, path),
    )
    return (head, path) if rows else None


def named(
    context: ServiceContext,
    name: str,
    *,
    source_name: str | None = None,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
) -> list[Any]:
    return _matches(context, name, source_name, None, reader(context, principal, principal_groups))


def under(
    context: ServiceContext,
    source_name: str,
    prefix: str,
    *,
    principal: str | None = None,
    principal_groups: list[str] | None = None,
) -> list[Any]:
    admit = reader(context, principal, principal_groups)
    acl = ", a.acl" if admit is not None else ""
    where, scoped = path_scope_sql(prefix, column="a.relative_path")
    rows = context.state.rows(
        f"SELECT a.id, a.source_id, a.relative_path{acl} FROM artifacts a "
        f"WHERE {ARTIFACT_SCOPE} AND a.source_id = ?{where} ORDER BY a.relative_path",
        (MEMORY_ARTIFACT_TYPE, source_name, *scoped),
    )
    return list(admit(rows) if admit is not None else rows)


def names(raw: Any) -> list[str]:
    return _names(raw)


def _names(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = raw.split(",")
    out: list[str] = []
    for value in raw:
        for part in str(value or "").split(","):
            name = part.strip().strip("`'\"“”").strip()
            if name and name not in out:
                out.append(name)
    return out


def _kind(context: ServiceContext, source_name: str | None, prefix: str | None) -> str | None:
    if not prefix:
        return None
    if source_name:
        rows = context.state.rows(
            "SELECT 1 AS hit FROM artifacts WHERE source_id = ? AND relative_path = ? LIMIT 1",
            (source_name, prefix),
        )
        return "file" if rows else "folder"
    return "folder"


def _matches(
    context: ServiceContext, name: str, source_name: str | None, prefix: str | None, admit: Any
) -> list[Any]:
    acl = ", a.acl" if admit is not None else ""
    base = f"SELECT a.id, a.source_id, a.relative_path{acl} FROM artifacts a WHERE {ARTIFACT_SCOPE}"
    params: list[Any] = [MEMORY_ARTIFACT_TYPE]
    if source_name:
        base += " AND a.source_id = ?"
        params.append(source_name)
    where, scoped = path_scope_sql(prefix, column="a.relative_path")
    base += where
    params.extend(scoped)
    if name.startswith("file:") and ":branch=" in name:
        rows = context.state.rows(f"{base} AND a.id = ?", (*params, name))
    else:
        wanted = name.lower().strip("/")
        tail = wanted.rsplit("/", 1)[-1]
        rows = [
            row
            for row in context.state.rows(
                f"{base} AND LOWER(a.relative_path) LIKE ? ESCAPE '\\'",
                (*params, f"%{_escape_like(tail)}"),
            )
            if _named(row, wanted)
        ]
    return list(admit(rows) if admit is not None else rows)


def _named(row: Any, wanted: str) -> bool:
    relative = str(row["relative_path"] or "").lower()
    qualified = f"{str(row['source_id']).lower()}/{relative}"
    return wanted in {relative, qualified} or relative.endswith(f"/{wanted}")


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
