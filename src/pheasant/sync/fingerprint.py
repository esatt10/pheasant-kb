"""What counts as a change big enough to invalidate what is already indexed.

Restarting a container must not re-index anything: the state directory holds
the artifacts, chunks, vectors and graph, and an unchanged config over
unchanged content is zero work. But some config edits *do* invalidate stored
state — re-chunking with different bounds produces different chunk ids,
widening an include glob admits files that were never read, and a different
embedding model produces vectors that are not comparable with the old ones.

So each scope carries a fingerprint of exactly the settings whose change would
make stored state wrong. Same fingerprint → resume. Different → redo, and only
the part that is actually invalid:

* **source fingerprint** covers what the *content* pipeline does (globs, depth,
  chunking, connector identity). A change re-reads that source in full.
* **embedding fingerprint** covers the vector space (provider, model,
  dimensions, store). A change re-embeds from the chunks already in SQLite —
  no file is re-read, because the text did not change, only its projection.

Everything else — a new chat model, a scheduler interval, log level, Obsidian
options — is deliberately *not* in either fingerprint: it cannot make one
stored byte wrong, so it must never trigger re-indexing.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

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
    """Check under the source lease so a cancelled clear cannot race the decision."""
    from pheasant.persistence.commit_fence import FULL_RESUME_SCOPE

    if resume or mode not in {"incremental", "repair"}:
        return False
    previous = state.get_fingerprint(SOURCE_SCOPE.format(name=name))
    if previous is not None and previous != fingerprint:
        return True
    # An interrupted clear can leave the prior manifest describing absent rows.
    return bool(state.get_fingerprint(FULL_RESUME_SCOPE.format(name=name)))


def _digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


#: Bumped when the *code* — not the config — changes what text a memory source
#: produces. Step 33.5 stopped indexing record frontmatter as prose, so chunks
#: written before it are wrong, and a re-read is the fix. Carrying it in the
#: fingerprint means the existing "config changed → escalate to full" path does
#: the migration itself: no bespoke marker, no one-shot script, idempotent
#: because the new fingerprint is stored once the full pass succeeds.
MEMORY_TEXT_PIPELINE = "33.5-frontmatter-stripped"


#: The same, for web collections. Listed URLs stopped being filtered through
#: the folder-walk include globs, and HTML is now recognised by the served
#: content type as well as by extension — so a page indexed before as raw
#: markup, or never indexed at all, is wrong in the store. One full pass per
#: web source fixes both and is then recorded, so it never recurs.
WEB_TEXT_PIPELINE = "listed-urls-html-by-content-type"


#: What reads a PDF's or EPUB's text. PDF text came from MuPDF and comes from
#: PDFium now (`ingestion/pdf_pages.py`), and EPUB from the builtin reader, so
#: text stored by the old reader is re-read once. Deliberately a revision
#: rather than the package versions: a patch release of pypdfium2 that does
#: not change what pheasant reads must not re-read every document source, and
#: one that does is reviewed and bumps `pdf_pages.ADAPTER_REVISION`.
def document_text_pipeline() -> str:
    from pheasant.ingestion.pdf_pages import ADAPTER_REVISION

    return f"pdf:pdfium-r{ADAPTER_REVISION};epub:builtin"


def holds_documents(state: Any, source: SourceConfig) -> bool:
    """Whether ``source`` can hold, or already stores, a PDF's or an EPUB's text.

    The store is asked only when the configuration does not admit one, so a
    source of code reads no extra row; one bounded seek finds a web page served
    as a PDF from a URL with no ``.pdf``. A store that cannot answer says no.
    """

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
    """Fingerprint the settings that decide *what text* a source produces.

    ``extractor`` is ``ingestion.extractor``; its ``html_text`` switch is
    folded in for web collections only, where every item is a page and
    turning it on changes all of their text. A folder source keeps its
    fingerprint, so flipping it does not re-read every repository in the
    region. Its ``math`` switch is folded in, when on, for sources whose
    ``include`` admits a document, for the same reason.

    The document reader (:func:`document_text_pipeline`) is folded in for a
    source that can carry a PDF or EPUB -- its ``include`` or URLs admit one,
    or it already stores one (``holds_documents``, or asked of ``state``:
    :func:`holds_documents`), which is how a web page served as a PDF from a
    URL without the suffix is found. A source of code and Markdown keeps its
    fingerprint.
    """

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
            # `fixed` keeps the spelling every stored fingerprint was taken
            # with, so writing `strategy: fixed` for the default `semantic`
            # (one behaviour, two names) re-indexes nothing, and a value
            # nothing ever read is still fingerprinted as it was written.
            "strategy": "semantic"
            if str(getattr(chunking, "strategy", "") or "").strip().lower() == "fixed"
            else getattr(chunking, "strategy", None),
            "max_chars": getattr(chunking, "max_chars", None),
            "overlap_chars": getattr(chunking, "overlap_chars", None),
        },
    }
    if strategy != "fixed":
        # The planner decides chunk sizes and heading rules per file, so its
        # rules are part of what text a source produces: bumping
        # PLANNER_VERSION re-indexes exactly the sources that use it.
        payload["chunk_planner"] = PLANNER_VERSION
    taxonomy = source.taxonomy
    if taxonomy.enabled:
        # Off is omitted so existing non-taxonomy sources keep their stored
        # fingerprint. Enabling it changes chunk boundaries and graph nodes;
        # every on/off or rule change therefore requires a full source pass.
        payload["taxonomy"] = {
            "max_depth": taxonomy.max_depth,
            "detect": taxonomy.detect,
            "graph_nodes": taxonomy.graph_nodes,
            "split_on_sections": taxonomy.split_on_sections,
        }
    if source_type in {"memory", "artifact"}:
        if taxonomy.enabled and strategy == "auto":
            # Outline-only upgrade: retain record/chunk IDs and re-derive the
            # headings the auto record profile previously suppressed.
            payload["artifact_outline"] = 1
        # Scoped to memory on purpose. Every other source's text pipeline is
        # unchanged, and adding this key unconditionally would invalidate every
        # fingerprint in every deployment — re-reading a 2,000-file repository
        # to fix agent memory is a re-index nobody asked for.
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
            # Only a collection listing an adapted URL carries it, so adding
            # an adapter re-reads that collection once (its pages' text and
            # paths both change) and no other fingerprint moves.
            payload["site_adapters"] = {"names": adapters, "version": WEB_ADAPTERS_VERSION}
        if html_chrome_enabled(extractor):
            # Omitted while off, so no stored fingerprint moves until someone
            # turns it on; bumping HTML_CHROME_VERSION re-reads exactly the
            # collections that strip.
            payload["html_chrome"] = HTML_CHROME_VERSION
    documents = source_includes_documents(source)
    if not documents and not holds_documents and state is not None:
        holds_documents = _stores_documents(state, source)
    if documents or holds_documents:
        # Changing the PDF engine changes the text of documents already
        # indexed; a source that can hold none keeps its fingerprint.
        payload["document_reader"] = document_text_pipeline()
    if math_enabled(extractor) and documents:
        # Equations as LaTeX change the text of every document holding one.
        # Off is omitted, so no stored fingerprint moves until someone turns it
        # on, and only sources that can carry a document re-read; bumping
        # MATH_VERSION re-reads exactly those.
        payload["math"] = MATH_VERSION
    return _digest(payload)


def embedding_fingerprint(config: PheasantConfig) -> str:
    """Fingerprint the vector space. ``"disabled"`` when embeddings are off.

    ``base_url`` is excluded on purpose: pointing at a mirror of the same model
    yields the same vectors, and re-embedding a large corpus because someone
    switched hostnames is exactly the kind of surprise cost this guards
    against.
    """

    embeddings = config.search.embeddings
    if not embeddings.enabled:
        return "disabled"
    return _digest(
        {
            "provider": embeddings.provider,
            "model": embeddings.model,
            "dimensions": embeddings.dimensions,
            "store": config.search.vector_store.provider,
        }
    )


def embedding_change(previous: str | None, current: str) -> str:
    """Classify an embedding-config transition.

    * ``"none"``      — same space (or still disabled): nothing to do.
    * ``"introduced"`` — embeddings are new (or were never fingerprinted), so
      existing chunks have no vectors yet: embed them, keep what is there.
    * ``"invalidated"`` — the space changed under us: drop the old vectors
      first, they are not comparable with the new ones.
    * ``"disabled"``  — embeddings were turned off: leave stored vectors alone
      (turning them back on is then a no-op rather than a re-embed).
    """

    if current == previous:
        return "none"
    if current == "disabled":
        return "disabled"
    if previous is None or previous == "disabled":
        return "introduced"
    return "invalidated"
