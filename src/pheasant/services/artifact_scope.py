from __future__ import annotations

from typing import Any

from pheasant.registry.kb_names import local_name, qualify
from pheasant.services.errors import InvalidRequest

ARTIFACTS_SOURCE = "artifacts"
ARTIFACT_MODES = ("include", "exclude", "only")


def source_for(kb_id: str | None, configured: str) -> str:
    return qualify(kb_id or configured, ARTIFACTS_SOURCE, configured)


def source_of(context: Any) -> str:
    return source_for(context.knowledge_base(), context.config.knowledge_base_id)


def is_artifacts_source(name: str | None) -> bool:
    return bool(name) and local_name(str(name)) == ARTIFACTS_SOURCE


def artifacts_mode(value: Any) -> str:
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
    mode = artifacts_mode(value)
    from pheasant.artifacts.migration import retrieval_source_ids

    own = source_for(kb_id, configured) if kb_id and configured else ARTIFACTS_SOURCE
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
