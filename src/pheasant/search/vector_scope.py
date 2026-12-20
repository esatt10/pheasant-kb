from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class VectorScope:
    include: frozenset[str] | None = None
    exclude: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def from_criteria(
        cls,
        source_name: str | None = None,
        source_names: Iterable[str] | None = None,
        exclude_sources: Iterable[str] | None = None,
    ) -> VectorScope | None:
        include: set[str] | None = None
        if source_name:
            include = {str(source_name)}
        names = {str(name) for name in (source_names or ()) if name}
        if names:
            include = names if include is None else include & names
        exclude = frozenset(str(name) for name in (exclude_sources or ()) if name)
        if include is None and not exclude:
            return None
        return cls(None if include is None else frozenset(include - exclude), exclude)

    def admits(self, source_id: object) -> bool:
        value = str(source_id or "")
        if self.include is not None and value not in self.include:
            return False
        return value not in self.exclude

    @property
    def empty(self) -> bool:
        return self.include is not None and not self.include

    def where(self, column: str = "source_id") -> str | None:
        clauses: list[str] = []
        if self.include is not None:
            clauses.append(f"{column} IN ({_quoted(self.include) or _quote('')})")
        if self.exclude:
            clauses.append(f"{column} NOT IN ({_quoted(self.exclude)})")
        return " AND ".join(clauses) or None


def _quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _quoted(values: Iterable[str]) -> str:
    return ", ".join(_quote(value) for value in sorted(values))


def scope_kwargs(source_names: Any = None, exclude_sources: Any = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if source_names:
        out["source_names"] = source_names
    if exclude_sources:
        out["exclude_sources"] = exclude_sources
    return out
