"""Which sources a vector query may return, applied *before* the top-k.

The vector arm used to fetch ``k x filter_overfetch`` nearest neighbours from
the whole table and drop the ones outside the request's sources afterwards.
That is fine while a scope is most of the table and wrong once it is a sliver
of it: a pooled knowledge base holding 1% of a region's chunks gets, on
average, ``k x overfetch / 100`` of its own chunks back from a fetch sized for
a whole region -- usually none -- and the hybrid answer silently degrades to
its text arm. The cloud efficiency proposal measured it as the first finding.

A :class:`VectorScope` is the same rule as the criteria the text arm already
pushes into SQL (``source_name``, ``source_names``, ``exclude_sources``),
spelled for the three places a vector query can run:

* LanceDB, as a prefilter ``WHERE`` on the ``source_id`` column every row has
  carried since the table was first written -- no schema change, so no
  migration of a region's vectors;
* the resident copy (:mod:`.vector_resident`), as a boolean mask over a
  per-row source code;
* the flat numpy store, as a predicate on each row's payload.

``None`` means "every source", and every caller that passes no scope gets
exactly the query it ran before.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class VectorScope:
    """Only ``include`` (when set), never ``exclude``. Source ids, as stored."""

    include: frozenset[str] | None = None
    exclude: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def from_criteria(
        cls,
        source_name: str | None = None,
        source_names: Iterable[str] | None = None,
        exclude_sources: Iterable[str] | None = None,
    ) -> VectorScope | None:
        """The scope for a search's source criteria, or ``None`` for all of it.

        ``source_names`` narrows ``source_name`` rather than widening it, as
        :func:`pheasant.search.criteria.scoped_sources` folds them: a request
        naming one source and a list is scoped to their intersection.
        """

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
        """No row can pass: an ``include`` that names nothing."""

        return self.include is not None and not self.include

    def where(self, column: str = "source_id") -> str | None:
        """The predicate as LanceDB SQL, or ``None`` when it admits every row."""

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
    """Source criteria as search keywords, empty ones left out.

    Passed down to the arms that filter inside themselves (the vector arm's
    prefilter), so a pooled knowledge base's rows are ranked among themselves
    rather than cut from the whole table's top k; the shared post-filter still
    applies.
    """

    out: dict[str, Any] = {}
    if source_names:
        out["source_names"] = source_names
    if exclude_sources:
        out["exclude_sources"] = exclude_sources
    return out
