from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ChatAbilities:
    reasoning_efforts: frozenset[str] = frozenset()
    default_effort: str | None = None
    streams_json: bool = False


@dataclass(frozen=True)
class EmbeddingAbilities:
    size_field: str = "dimensions"
    query_label: str | None = None
    document_label: str | None = None

    @property
    def labelled(self) -> bool:
        return bool(self.query_label or self.document_label)


_PLAIN_CHAT = ChatAbilities()
_CHAT = {
    "gpt-6-luna": ChatAbilities(
        reasoning_efforts=frozenset({"none", "low"}), default_effort="medium", streams_json=True
    ),
}

_PLAIN_EMBEDDING = EmbeddingAbilities()
_EMBEDDING_FAMILIES = (("voyage-", EmbeddingAbilities("output_dimension", "query", "document")),)


def chat(model: str | None) -> ChatAbilities:
    return _CHAT.get(str(model or ""), _PLAIN_CHAT)


def embedding(model: str | None) -> EmbeddingAbilities:
    name = str(model or "").casefold()
    for prefix, abilities in _EMBEDDING_FAMILIES:
        if name.startswith(prefix):
            return abilities
    return _PLAIN_EMBEDDING


_SEEING = ("gpt-6", "gpt-5", "gpt-4o", "gpt-4.1", "claude-")


def sees(model: str | None) -> bool:
    return str(model or "").casefold().startswith(_SEEING)
