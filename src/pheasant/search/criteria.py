from __future__ import annotations

from dataclasses import dataclass
from typing import Any


def apply_retrieval_criteria(
    results: list[dict],
    *,
    exclude_sources: list[str] | None = None,
    node_types: list[str] | None = None,
    min_score: float | None = None,
    source_types: list[str] | None = None,
    exclude_source_types: list[str] | None = None,
    source_names: list[str] | None = None,
) -> list[dict]:
    excluded = {str(name) for name in (exclude_sources or [])}
    included = {str(name) for name in (source_names or [])}
    wanted_types = _compat_types(node_types, "memory_record", "artifact_record")
    wanted_source_types = _compat_types(source_types, "memory", "artifact")
    excluded_source_types = _compat_types(exclude_source_types, "memory", "artifact")
    kept: list[dict] = []
    for item in results:
        web = item.get("origin") == "web"
        if excluded and not web and source_of(item) in excluded:
            continue
        if included and not web and source_of(item) not in included:
            continue
        if wanted_types and str(item.get("type") or "") not in wanted_types:
            continue
        if wanted_source_types or excluded_source_types:
            source_type = type_of(item)
            if wanted_source_types and source_type not in wanted_source_types:
                continue
            if source_type and source_type in excluded_source_types:
                continue
        if min_score is not None:
            try:
                if float(item.get("score") or 0.0) < min_score:
                    continue
            except (TypeError, ValueError):
                continue
        kept.append(item)
    return kept


def _compat_types(values: list[str] | None, old: str, canonical: str) -> set[str]:
    names = {str(value) for value in values or []}
    if names & {old, canonical}:
        names.update((old, canonical))
    return names


def section_needle(section: str | None) -> str:
    return (section or "").strip().lower()


def section_matches(heading_path: object, section: str | None) -> bool:
    needle = section_needle(section)
    if not needle:
        return True
    return needle in str(heading_path or "").lower()


def path_scope(path: Any) -> str:
    parts = [p for p in str(path or "").replace("\\", "/").split("/") if p and p not in {".", ".."}]
    return "/".join(parts)


def path_within(relative_path: Any, scope: Any) -> bool:
    wanted = path_scope(scope)
    if not wanted:
        return True
    have = str(relative_path or "").replace("\\", "/").strip("/")
    return have == wanted or have.startswith(f"{wanted}/")


class Within:
    def __init__(self, sql: str, params: Any, holds: Any) -> None:
        self.sql = sql
        self.params = tuple(params)
        self._holds = holds
        self._known: dict[str, bool] = {}

    def prime(self, hits: list[dict]) -> None:
        ids = {self.id_of(h) for h in hits} - set(self._known) - {""}
        if ids:
            held = self._holds(sorted(ids))
            self._known.update({i: i in held for i in ids})

    @staticmethod
    def id_of(hit: dict) -> str:
        node = str(hit.get("node_id") or "")
        return str(hit.get("artifact_id") or (node if node.startswith("file:") else ""))

    def admits(self, hit: dict) -> bool:
        self.prime([hit])
        return self._known.get(self.id_of(hit), False)


@dataclass(frozen=True)
class Exclusion:
    ids: frozenset[str] = frozenset()
    pairs: frozenset[tuple[str, str]] = frozenset()
    within: Within | None = None

    def __bool__(self) -> bool:
        return bool(self.ids or self.pairs or self.within)

    def admits(self, hit: dict) -> bool:
        if self.within is not None and not self.within.admits(hit):
            return False
        if {str(hit.get("node_id") or ""), str(hit.get("artifact_id") or "")} & self.ids:
            return False
        return (source_of(hit), path_of(hit)) not in self.pairs


def path_scope_sql(
    scope: Any, exclude: Exclusion | None = None, column: str = "artifacts.relative_path"
) -> tuple[str, list[Any]]:
    where, params = "", []
    wanted = path_scope(scope)
    if wanted:
        where = f" AND ({column} = ? OR substr({column}, 1, ?) = ?)"
        params = [wanted, len(wanted) + 1, f"{wanted}/"]
    table = column.rsplit(".", 1)[0] if "." in column else "artifacts"
    if exclude and exclude.within is not None:
        where += f" AND {table}.id IN ({exclude.within.sql})"
        params.extend(exclude.within.params)
    if exclude and exclude.ids:
        ids = sorted(exclude.ids)
        where += f" AND {table}.id NOT IN ({', '.join('?' for _ in ids)})"
        params.extend(ids)
    return where, params


def path_of(item: dict) -> str:
    provenance = item.get("provenance")
    if isinstance(provenance, dict) and provenance.get("relative_path"):
        return str(provenance["relative_path"])
    return str(item.get("relative_path") or "")


def scope_hits(
    scope: Any, *arms: list[dict], exclude: Exclusion | None = None
) -> tuple[list[dict], ...]:
    if exclude and exclude.within is not None:
        exclude.within.prime([hit for arm in arms for hit in arm])
    return tuple(
        [
            hit
            for hit in arm
            if path_within(path_of(hit), scope) and (not exclude or exclude.admits(hit))
        ]
        for arm in arms
    )


def scoped_sources(
    source_name: str | None, source_names: list[str] | None
) -> tuple[str | None, list[str] | None]:
    names = [str(n).strip() for n in (source_names or []) if str(n).strip()]
    if source_name and names:
        names = [source_name, *names]
    names = list(dict.fromkeys(names))
    if not names:
        return source_name, None
    if len(names) == 1:
        return names[0], None
    return None, names


def arm_scope(source_name: str | None, source_names: list[str] | None) -> str | list[str] | None:
    if source_name:
        return source_name
    if source_names is None:
        return None
    return list(dict.fromkeys(str(name) for name in source_names))


def source_admits(scope: Any, value: Any) -> bool:
    if scope is None:
        return True
    if isinstance(scope, str):
        return not scope or str(value or "") == scope
    return str(value or "") in {str(name) for name in scope}


def source_of(item: dict) -> str:
    provenance = item.get("provenance")
    if isinstance(provenance, dict) and provenance.get("source_id"):
        return str(provenance["source_id"])
    if item.get("kind") == "relationship":
        return str(item.get("source_id") or "")
    return str(item.get("source_id") or item.get("source") or "")


def criteria_active(
    exclude_sources: list[str] | None,
    node_types: list[str] | None,
    min_score: float | None,
    source_types: list[str] | None = None,
    exclude_source_types: list[str] | None = None,
    source_names: list[str] | None = None,
) -> bool:
    return bool(
        exclude_sources
        or node_types
        or min_score is not None
        or source_types
        or exclude_source_types
        or source_names
    )


def criteria_dict(
    source_name: str | None,
    exclude_sources: list[str] | None,
    node_types: list[str] | None,
    min_score: float | None,
    memory: Any = None,
    source_types: list[str] | None = None,
    exclude_source_types: list[str] | None = None,
    source_names: list[str] | None = None,
) -> dict[str, Any]:
    return {
        **({"source_names": source_names} if source_names else {}),
        "source_name": source_name,
        "exclude_sources": exclude_sources,
        "node_types": node_types,
        "min_score": min_score,
        "memory": memory,
        "source_types": source_types,
        "exclude_source_types": exclude_source_types,
    }


def source_type_map(state: Any) -> dict[str, str]:
    if state is None:
        return {}
    try:
        rows = state.rows("SELECT name, type FROM sources")
    except Exception:  # pragma: no cover - a store without the table yet
        return {}
    return {str(row["name"]): str(row["type"]) for row in rows if row["name"]}


def stamp_source_types(results: list[dict], types: dict[str, str]) -> None:
    if not types:
        return
    for item in results:
        provenance = item.get("provenance")
        if not isinstance(provenance, dict):
            continue
        source_type = types.get(str(provenance.get("source_id") or ""))
        if source_type:
            provenance["source_type"] = source_type


def type_of(item: dict) -> str:
    provenance = item.get("provenance")
    if isinstance(provenance, dict) and provenance.get("source_type"):
        return str(provenance["source_type"])
    return str(item.get("source_type") or "")


def source_scope_sql(
    column: str, source: str | list[str] | tuple[str, ...] | None, excluded: list[str] | None
) -> tuple[str, list]:
    if isinstance(source, (list, tuple)):
        names = list(source)
        if not names:
            sql, params = " AND FALSE", []
        elif len(names) == 1:
            sql, params = f" AND {column} = ?", names
        else:
            sql, params = f" AND {column} IN ({','.join('?' for _ in names)})", names
    else:
        sql, params = (f" AND {column} = ?", [source]) if source else ("", [])
    if excluded:
        sql += f" AND {column} NOT IN ({','.join('?' for _ in excluded)})"
        params.extend(excluded)
    return sql, params


def steering_exclusion_sql(steering: Any) -> tuple[str, list[object]]:
    if not steering or not steering.exclusions:
        return "", []
    clauses = "".join(
        " AND COALESCE(artifacts.relative_path, '') NOT LIKE ?" for _ in steering.exclusions
    )
    params: list[object] = [f"%{pattern.strip('*').strip('/')}%" for pattern in steering.exclusions]
    return clauses, params


def optional_row_value(row, key: str):
    try:
        return row[key]
    except (IndexError, KeyError):
        return None
