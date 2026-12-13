"""The ``artifacts`` switch on search and answers: include, exclude, or only.

Like ``memory`` for memory records, and applied the same way on every
surface (`services.retrieval.search`, `services.assistant.answer`).
"""

from __future__ import annotations

from typing import Any

from pheasant.registry.kb_names import local_name, qualify
from pheasant.services.errors import InvalidRequest

#: The configured knowledge base's artifacts source. A pooled knowledge base
#: keeps its own, ``<kb>~artifacts`` (:func:`source_for`), so what is kept in
#: one knowledge base is listed, searched and removed there and nowhere else.
ARTIFACTS_SOURCE = "artifacts"
#: How a search or an answer treats saved artifacts, like ``memory`` does for
#: memory records: ``include`` (the default: they are knowledge like any other
#: document), ``exclude`` (the corpus as it was before anything was composed
#: from it) or ``only`` (search what has been composed).
ARTIFACT_MODES = ("include", "exclude", "only")


def source_for(kb_id: str | None, configured: str) -> str:
    """The artifacts source of ``kb_id``: bare for the configured knowledge base."""

    return qualify(kb_id or configured, ARTIFACTS_SOURCE, configured)


def source_of(context: Any) -> str:
    """The artifacts source of the knowledge base this call is bound to."""

    return source_for(context.knowledge_base(), context.config.knowledge_base_id)


def is_artifacts_source(name: str | None) -> bool:
    """Whether ``name`` is some knowledge base's artifacts source."""

    return bool(name) and local_name(str(name)) == ARTIFACTS_SOURCE


def artifacts_mode(value: Any) -> str:
    """``include`` / ``exclude`` / ``only`` from what a caller sent, or a refusal.

    A boolean reads as the memory toggle does: ``true`` includes, ``false``
    leaves them out.
    """

    if value is None or value == "" or value is True:
        return "include"
    if value is False:
        return "exclude"
    mode = str(value).strip().lower()
    if mode in ARTIFACT_MODES:
        return mode
    raise InvalidRequest(
        f"artifacts must be one of {', '.join(ARTIFACT_MODES)} (or true/false); got {value!r}"
    )


def scope(
    value: Any,
    source_name: str | None,
    source_names: list[str] | None,
    exclude_sources: list[str] | None,
    *,
    state: Any = None,
    kb_id: str | None = None,
    configured: str | None = None,
) -> tuple[str | None, list[str] | None, list[str] | None]:
    """``(source_name, source_names, exclude_sources)`` with the artifacts toggle applied.

    ``exclude`` is an ordinary source exclusion and ``only`` the ordinary
    single-source scope, so every arm, filter and over-fetch already honours
    it. ``only`` beside a scope naming other sources is refused rather than
    silently overriding it. ``kb_id`` names whose artifacts source that is
    (the configured knowledge base's when unset).
    """

    mode = artifacts_mode(value)
    from pheasant.artifacts.migration import retrieval_source_ids

    own = source_for(kb_id, configured) if kb_id and configured else ARTIFACTS_SOURCE
    # A pooled knowledge base's saved work is its own artifacts source; the
    # configured one's also holds its typed record sources.
    sources = retrieval_source_ids(state) if own == ARTIFACTS_SOURCE else [own]
    if mode == "exclude":
        excluded = list(dict.fromkeys([*(exclude_sources or []), *sources]))
        return source_name, source_names, excluded
    if mode == "only":
        named = {n for n in [source_name, *(source_names or [])] if n} - set(sources)
        if named:
            raise InvalidRequest(
                "artifacts: only searches the artifacts source and cannot be combined "
                f"with a scope naming {', '.join(sorted(named))}"
            )
        if len(sources) > 1:
            return None, sources, exclude_sources
        return sources[0], None, exclude_sources
    return source_name, source_names, exclude_sources


def scope_in(
    context: Any,
    kb_id: str | None,
    value: Any,
    source_name: str | None,
    source_names: list[str] | None,
    exclude_sources: list[str] | None = None,
) -> tuple[str | None, list[str] | None, list[str] | None]:
    """:func:`scope` for ``kb_id``'s own artifacts source, read from ``context``."""

    configured = context.config.knowledge_base_id
    return scope(
        value,
        source_name,
        source_names,
        exclude_sources,
        state=context.state,
        kb_id=kb_id or configured,
        configured=configured,
    )
