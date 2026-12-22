from __future__ import annotations

from collections.abc import Iterable
from types import SimpleNamespace
from typing import Any

from pheasant.services import kb_scope, workspace_search

OVERFETCH = 4
MAX_FETCH = 5000


def resolve(context: Any, names: Iterable[str]) -> tuple[str, ...]:
    from pheasant.services.errors import KnowledgeBaseNotServedHere

    found = workspace_search.knowledge_bases(context, [str(name or "") for name in names])
    bounds = kb_scope.endpoint_bounds()
    if bounds is not None and bounds[1]:
        for name in found:
            if name not in bounds[1]:
                raise KnowledgeBaseNotServedHere(name, list(bounds[1]))
    return tuple(found)


def describe(names: tuple[str, ...]) -> dict[str, Any]:
    return {"knowledge_bases": list(names)}


class WorkspaceSearcher:
    def __init__(self, inner: Any, context: Any, names: tuple[str, ...]) -> None:
        self._inner = inner
        self._context = context
        self._names = names

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def search_context(
        self,
        knowledge_base: str,
        query: str,
        mode: str = "hybrid",
        max_results: int = 10,
        source_name: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        from pheasant.search.criteria import source_of

        names = self._names
        configured = self._context.config.knowledge_base_id
        limit = max(1, int(max_results or 10))
        kwargs.pop("source_names", None)
        kwargs.pop("exclude_sources", None)
        asked = SimpleNamespace(
            source_name=None, source_names=None, exclude_sources=None, artifacts=None
        )
        one, several, excluded = workspace_search._scope(self._context, list(names), asked)
        payload = dict(
            self._inner.search_context(
                configured,
                query,
                mode,
                min(MAX_FETCH, limit * OVERFETCH),
                one,
                **kwargs,
                **({"source_names": several} if several else {}),
                **({"exclude_sources": excluded} if excluded else {}),
            )
        )
        kept = []
        for hit in payload.get("results") or []:
            owner = kb_scope.owner_of(str(source_of(hit) or ""), configured)
            if owner in names:
                kept.append({**hit, "knowledge_base": owner})
        per_kb = max(1, -(-limit // len(names)))
        payload["results"] = workspace_search.share(kept, limit, per_kb)
        payload["workspace_scope"] = describe(names)
        return payload
