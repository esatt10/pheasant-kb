from __future__ import annotations

import hashlib
import json
from typing import Any

from pheasant.config import model_abilities
from pheasant.config.schema import PheasantConfig, SourceConfig
from pheasant.ingestion.chunk_plan import PLANNER_VERSION, strategy_of
from pheasant.ingestion.extractor import (
    HTML_CHROME_VERSION,
    html_chrome_enabled,
    math_enabled,
    source_includes_documents,
)
from pheasant.ingestion.pdf_math import MATH_VERSION
from pheasant.sync.web_adapters import WEB_ADAPTERS_VERSION, adapted_names

SOURCE_SCOPE = "source:{name}"
EMBEDDING_SCOPE = "embeddings"


def needs_rebuild(state: Any, name: str, fingerprint: str, mode: str, resume: bool) -> bool:
    from pheasant.persistence.commit_fence import FULL_RESUME_SCOPE

    if resume or mode not in {"incremental", "repair"}:
        return False
    previous = state.get_fingerprint(SOURCE_SCOPE.format(name=name))
    if previous is not None and previous != fingerprint:
        return True
    return bool(state.get_fingerprint(FULL_RESUME_SCOPE.format(name=name)))


def _digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


MEMORY_TEXT_PIPELINE = "33.5-frontmatter-stripped"


WEB_TEXT_PIPELINE = "listed-urls-html-by-content-type"


def document_text_pipeline() -> str:
    from pheasant.ingestion.pdf_pages import ADAPTER_REVISION

    return f"pdf:pdfium-r{ADAPTER_REVISION};epub:builtin"


def holds_documents(state: Any, source: SourceConfig) -> bool:
    return source_includes_documents(source) or _stores_documents(state, source)


def _stores_documents(state: Any, source: SourceConfig) -> bool:
    try:
        return bool(
            state.rows(
                "SELECT 1 FROM artifacts WHERE source_id=? AND ("
                "mime_type IN ('application/pdf', 'application/epub+zip') "
                "OR LOWER(relative_path) LIKE '%.pdf' OR LOWER(relative_path) LIKE '%.epub'"
                ") LIMIT 1",
                (source.name,),
            )
        )
    except Exception:  # noqa: BLE001 - "no" re-reads nothing it should not
        return False


def source_fingerprint(
    source: SourceConfig,
    extractor: Any = None,
    *,
    holds_documents: bool = False,
    state: Any = None,
) -> str:
    chunking = getattr(source, "chunking", None)
    source_type = getattr(source.type, "value", str(source.type))
    strategy = strategy_of(source)
    payload: dict[str, Any] = {
        "type": source_type,
        "path": str(getattr(source, "path", "") or ""),
        "url": str(getattr(source, "url", "") or ""),
        "include": sorted(source.include or []),
        "exclude": sorted(source.exclude or []),
        "max_depth": getattr(source, "max_depth", None),
        "chunking": {
            "enabled": getattr(chunking, "enabled", None),
            "strategy": "semantic"
            if str(getattr(chunking, "strategy", "") or "").strip().lower() == "fixed"
            else getattr(chunking, "strategy", None),
            "max_chars": getattr(chunking, "max_chars", None),
            "overlap_chars": getattr(chunking, "overlap_chars", None),
        },
    }
    if strategy != "fixed":
        payload["chunk_planner"] = PLANNER_VERSION
    taxonomy = source.taxonomy
    if taxonomy.enabled:
        payload["taxonomy"] = {
            "max_depth": taxonomy.max_depth,
            "detect": taxonomy.detect,
            "graph_nodes": taxonomy.graph_nodes,
            "split_on_sections": taxonomy.split_on_sections,
        }
    if source_type in {"memory", "artifact"}:
        if taxonomy.enabled and strategy == "auto":
            payload["artifact_outline"] = 1
        payload["text_pipeline"] = MEMORY_TEXT_PIPELINE
    if source_type == "web_collection":
        payload["text_pipeline"] = WEB_TEXT_PIPELINE
        payload["html_text"] = bool(getattr(extractor, "html_text", False))
        adapters = (
            adapted_names(list(source.urls or []))
            if getattr(source.connector, "site_adapters", True)
            else []
        )
        if adapters:
            payload["site_adapters"] = {"names": adapters, "version": WEB_ADAPTERS_VERSION}
        if html_chrome_enabled(extractor):
            payload["html_chrome"] = HTML_CHROME_VERSION
    documents = source_includes_documents(source)
    if not documents and not holds_documents and state is not None:
        holds_documents = _stores_documents(state, source)
    if documents or holds_documents:
        payload["document_reader"] = document_text_pipeline()
    if math_enabled(extractor) and documents:
        payload["math"] = MATH_VERSION
    return _digest(payload)


def embedding_fingerprint(config: PheasantConfig) -> str:
    embeddings = config.search.embeddings
    if not embeddings.enabled:
        return "disabled"
    label = model_abilities.embedding(embeddings.model).document_label
    return _digest(
        {
            "provider": embeddings.provider,
            "model": embeddings.model,
            "dimensions": embeddings.dimensions,
            "store": config.search.vector_store.provider,
            **({"document_label": label} if label else {}),
        }
    )


def embedding_change(previous: str | None, current: str) -> str:
    if current == previous:
        return "none"
    if current == "disabled":
        return "disabled"
    if previous is None or previous == "disabled":
        return "introduced"
    return "invalidated"
