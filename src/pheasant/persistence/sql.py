from __future__ import annotations

import functools
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

_GROUP_CONCAT = re.compile(r"\bGROUP_CONCAT\s*\(", re.IGNORECASE)

_INSERT_OR_REPLACE = re.compile(r"\bINSERT\s+OR\s+REPLACE\s+INTO\b", re.IGNORECASE)


class Row(dict):
    __slots__ = ("_order",)

    def __init__(self, mapping: Any, order: list[str] | None = None):
        super().__init__(mapping)
        object.__setattr__(self, "_order", list(self) if order is None else order)

    def __missing__(self, key: Any) -> Any:
        if isinstance(key, int):
            return dict.__getitem__(self, self._order[key])
        raise KeyError(key)

    def keys(self):  # type: ignore[override]
        return list(self._order)


@dataclass(frozen=True)
class Dialect:
    name: str
    paramstyle: str
    fulltext: str
    types: dict[str, str] = field(default_factory=dict)

    @property
    def is_postgres(self) -> bool:
        return self.name == "postgres"

    def in_clause(self, column: str, values: Sequence[Any]) -> tuple[str, list[Any]]:
        return f"{column} = ANY(?)", [list(values)]

    def translate(self, sql: str) -> str:
        return _compile_postgres(sql).text

    def compile(self, sql: str) -> Compiled:
        return _compile_postgres(sql)


@dataclass(frozen=True)
class Compiled:
    text: str
    names: tuple[str, ...] | None

    def bind(self, params: Any) -> tuple[Any, ...]:
        if params is None:
            return ()
        if self.names is not None:
            if not isinstance(params, dict):
                raise TypeError("this statement takes named parameters; pass a dict")
            return tuple(params[name] for name in self.names)
        if isinstance(params, dict):
            raise TypeError("this statement takes positional parameters; pass a tuple")
        return tuple(params)


@functools.lru_cache(maxsize=2048)
def _compile_postgres(sql: str) -> Compiled:
    sql = _GROUP_CONCAT.sub("string_agg(", sql)
    sql = _INSERT_OR_REPLACE.sub("INSERT INTO", sql)
    return _rewrite_placeholders(sql)


def _rewrite_placeholders(sql: str) -> Compiled:
    out: list[str] = []
    names: list[str] = []
    positional = 0
    i, length = 0, len(sql)
    while i < length:
        char = sql[i]
        if char == "'" or char == '"':
            end = i + 1
            while end < length:
                if sql[end] == char:
                    if end + 1 < length and sql[end + 1] == char:
                        end += 2
                        continue
                    break
                end += 1
            out.append(sql[i : end + 1])
            i = end + 1
        elif char == "-" and sql.startswith("--", i):
            end = sql.find("\n", i)
            end = length if end < 0 else end
            out.append(sql[i:end])
            i = end
        elif char == "?":
            positional += 1
            out.append(f"${positional}")
            i += 1
        elif (
            char == ":"
            and i + 1 < length
            and (sql[i + 1].isalpha() or sql[i + 1] == "_")
            and (i == 0 or sql[i - 1] != ":")
        ):
            end = i + 1
            while end < length and (sql[end].isalnum() or sql[end] == "_"):
                end += 1
            name = sql[i + 1 : end]
            if name not in names:
                names.append(name)
            out.append(f"${names.index(name) + 1}")
            i = end
        else:
            out.append(char)
            i += 1
    if positional and names:
        raise ValueError("a statement mixes ? and :name placeholders")
    return Compiled("".join(out), tuple(names) if names else None)


POSTGRES = Dialect(
    name="postgres",
    paramstyle="numeric",
    fulltext="tsvector",
    types={
        "INTEGER PRIMARY KEY": "BIGINT PRIMARY KEY",
        "INTEGER": "BIGINT",
        "REAL": "DOUBLE PRECISION",
    },
)
