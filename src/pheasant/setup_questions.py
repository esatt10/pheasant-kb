from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from pheasant.config.flagship import default_config, resolve_defaults
from pheasant.config.schema import PheasantConfig

QuestionKind = str
QuestionValidator = Callable[[Any], Any]


def schema_default(dotted: str) -> Any:
    cursor: Any = _default_config(resolve_defaults())
    for part in dotted.split("."):
        cursor = getattr(cursor, part)
    if isinstance(cursor, Path):
        return str(cursor)
    return cursor


@cache
def _default_config(profile: str) -> PheasantConfig:
    return default_config(profile)


@dataclass
class Choice:
    value: str
    label: str
    detail: str = ""


@dataclass
class Question:
    key: str
    prompt: str
    help: str = ""
    kind: QuestionKind = "text"
    default: Any = None
    choices: Sequence[Choice] = ()
    when: Callable[[dict[str, Any]], bool] | None = None
    advanced: bool = False
    secret_env_key: str | None = None
    validate: QuestionValidator | None = None

    def resolved_default(self) -> Any:
        if self.default is not None or self.kind == "secret":
            return self.default
        return schema_default(self.key)


@dataclass
class Section:
    id: str
    title: str
    blurb: str
    covers: tuple[str, ...]
    questions: list[Question] = field(default_factory=list)
