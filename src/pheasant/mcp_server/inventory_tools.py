"""What the knowledge base holds, over MCP: its overview and its documents.

A mixin plus a registration function, like ``readiness_tools.py`` and
``graph_tools.py``. `tools.py` and `server.py` both sit near their ceilings
in `tests/test_module_budget.py`, and the split the ratchet asks for is by
bounded context. Two adapters over `services.inventory`:

* ``describe_knowledge_base`` — identity, every source with its document
  count, and the file types in play;
* ``list_documents`` — the indexed documents, filtered by source, extension
  or path, and paged;
* ``describe_source`` / ``describe_document`` — one source or one document in
  detail, links in and out included (`services.inventory_detail`);
* ``list_document_links`` — document-to-document links, per source pair and
  edge type, paged;
* ``list_quality_issues`` — the files flagged for cleanup, each with its
  state and reasons (`services.quality`);
* ``browse_source`` / ``read_document`` — a source as folders and files, one
  level at a time, and one file's content classified for a viewer
  (`services.source_browser`);
* ``export_source`` — every document of one source as one zip, JSONL or
  Parquet file, paged by size (`services.source_export`).

``ask_knowledge_base`` answers "list the sources" from these same functions
(``assistant.inventory``), so an agent that calls the tool and a person who
asks the question get one answer.
"""

from __future__ import annotations

from typing import Any

from pheasant.mcp_server.descriptions import TOOLS


class InventoryTools:
    """``services.inventory`` adapters. Parse, call, return."""

    services: Any

    def _require_knowledge_base(self, knowledge_base: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def describe_knowledge_base(
        self,
        knowledge_base: str,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import inventory

        return inventory.overview(self.services, knowledge_base, principal, principal_groups)

    def list_documents(  # noqa: PLR0913 - one argument per filter
        self,
        knowledge_base: str,
        source_name: str | None = None,
        extensions: list[str] | None = None,
        path_contains: str | None = None,
        order: str = "path",
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        path_prefix: str | None = None,
        exclude_documents: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import inventory

        return inventory.documents(
            self.services,
            inventory.DocumentsRequest(
                knowledge_base=knowledge_base,
                source_name=source_name,
                extensions=list(extensions or []),
                path_contains=path_contains,
                order=order,
                limit=limit,
                offset=offset,
                principal=principal,
                principal_groups=principal_groups,
                path_prefix=path_prefix,
                exclude_documents=list(exclude_documents or []),
            ),
        )

    def describe_source(
        self,
        knowledge_base: str,
        source_name: str,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import inventory_detail

        return inventory_detail.source(
            self.services, source_name, knowledge_base, principal, principal_groups
        )

    def describe_document(
        self,
        knowledge_base: str,
        path: str,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import inventory_detail

        return inventory_detail.document(
            self.services, path, source_name, knowledge_base, principal, principal_groups
        )

    def get_entity(
        self,
        knowledge_base: str,
        entity_id: str | None = None,
        name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import entities

        return entities.card(
            self.services,
            entity_id=entity_id,
            name=name,
            knowledge_base=knowledge_base,
            principal=principal,
            principal_groups=principal_groups,
        )

    def list_quality_issues(  # noqa: PLR0913 - one argument per filter
        self,
        knowledge_base: str,
        source_name: str | None = None,
        severity: str | None = None,
        code: str | None = None,
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import quality

        return quality.quality_issues(
            self.services,
            quality.QualityRequest(
                knowledge_base=knowledge_base,
                source_name=source_name,
                severity=severity,
                code=code,
                limit=limit,
                offset=offset,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )

    def list_document_links(  # noqa: PLR0913 - one argument per filter
        self,
        knowledge_base: str,
        source_name: str | None = None,
        other_source: str | None = None,
        edge_types: list[str] | None = None,
        cross_source_only: bool = False,
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        document: str | None = None,
        direction: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import inventory_detail

        return inventory_detail.links(
            self.services,
            inventory_detail.LinksRequest(
                knowledge_base=knowledge_base,
                source_name=source_name,
                other_source=other_source,
                edge_types=list(edge_types or []),
                cross_source_only=cross_source_only,
                document=document,
                direction=direction,
                limit=limit,
                offset=offset,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )

    def browse_source(  # noqa: PLR0913 - one argument per filter
        self,
        knowledge_base: str,
        source_name: str | None = None,
        path: str = "",
        limit: int = 200,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import source_browser

        return source_browser.browse(
            self.services,
            source_browser.BrowseRequest(
                knowledge_base=knowledge_base,
                source_name=source_name,
                path=path,
                limit=limit,
                offset=offset,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )

    def read_document(  # noqa: PLR0913 - one argument per filter
        self,
        knowledge_base: str,
        path: str,
        source_name: str | None = None,
        chunk_id: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import source_browser

        return source_browser.read_document(
            self.services,
            source_browser.ReadRequest(
                path=path,
                knowledge_base=knowledge_base,
                source_name=source_name,
                chunk_id=chunk_id,
                principal=principal,
                principal_groups=principal_groups,
            ),
        )

    def export_source(  # noqa: PLR0913 - one argument per option
        self,
        knowledge_base: str,
        source_name: str,
        format: str = "zip",  # noqa: A002 - the tool's public argument name
        offset: int = 0,
        include_chunks: bool = False,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        path_prefix: str | None = None,
    ) -> dict:
        self._require_knowledge_base(knowledge_base)
        from pheasant.services import source_export

        return source_export.export_source(
            self.services,
            source_export.ExportRequest(
                source_name=source_name,
                knowledge_base=knowledge_base,
                format=format,
                offset=offset,
                include_chunks=include_chunks,
                principal=principal,
                principal_groups=principal_groups,
                path_prefix=path_prefix,
            ),
        )


def register_inventory_tools(mcp: Any, tools: Any, anticipated: Any) -> None:
    """Register the inventory tools. ``mcp`` and ``anticipated`` are handed in so
    this module imports no SDK, for the reason ``register_readiness_tools`` gives."""

    @mcp.tool(description=TOOLS["describe_knowledge_base"])
    @anticipated
    def describe_knowledge_base(
        knowledge_base: str,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        """Describe what this knowledge base holds, without searching it.

        Returns its name and description, every source with its type, status,
        last-indexed time and document count, totals, and the file types in
        play. Use it for "which sources are there" or "how many documents",
        which search_context cannot answer: a search returns the passages that
        best match the words, not a list. Memory records and internal sources
        are not counted. With security.acl_enforced on, only documents the
        principal may read are counted.
        """

        return tools.describe_knowledge_base(knowledge_base, principal, principal_groups)

    @mcp.tool(description=TOOLS["list_documents"])
    @anticipated
    def list_documents(  # noqa: PLR0913 - one argument per filter
        knowledge_base: str,
        source_name: str | None = None,
        extensions: list[str] | None = None,
        path_contains: str | None = None,
        order: str = "path",
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        path_prefix: str | None = None,
        exclude_documents: list[str] | None = None,
    ) -> dict:
        """List the indexed documents, not search them.

        Filters: source_name (one source), extensions (["pdf", ".md"]),
        path_contains (a case-insensitive substring of the relative path),
        path_prefix (one folder or file of source_name, exact, as
        browse_source lists it) and exclude_documents (names, paths or ids to
        leave out; a name matching nothing in scope is refused).
        order is "path" (by source, then path) or "recent" (last indexed
        first). Pages with limit (at most 500) and offset, and returns the
        total with has_more. Each document's id is its graph node id, so
        get_graph_neighbors, explain_node and get_file_summary (with its path)
        follow on. Artifact records are not listed (use list_artifact_records). With
        security.acl_enforced on, only documents the principal may read.
        """

        return tools.list_documents(
            knowledge_base,
            source_name,
            extensions,
            path_contains,
            order,
            limit,
            offset,
            principal,
            principal_groups,
            path_prefix,
            exclude_documents,
        )

    @mcp.tool(description=TOOLS["describe_source"])
    @anticipated
    def describe_source(
        knowledge_base: str,
        source_name: str,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        """Describe one source in detail, without searching it.

        Returns its type, location, status and last-indexed time; its document
        count and size; its documents by file type and by top-level directory;
        the five most recently indexed; and link counts per other source and
        edge type, outgoing (its documents link to) and incoming (linked from).
        Links are graph edges between two indexed documents: resolved imports,
        references, embeds and the like. With security.acl_enforced on, only
        documents the principal may read are counted.
        """

        return tools.describe_source(knowledge_base, source_name, principal, principal_groups)

    @mcp.tool(description=TOOLS["describe_document"])
    @anticipated
    def describe_document(
        knowledge_base: str,
        path: str,
        source_name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        """Describe one indexed document: its row, outline, symbols and links.

        path is a relative path, "<source>/<path>", or a unique tail of one
        ("deploy.md"), matched without regard to case. When it names several
        documents, "document" is null and "candidates" lists them. Returns the
        chunk count, the section headings, the symbols it defines, the
        documents it links to ("links_to") and that link to it
        ("linked_from"), each with edge types and whether it crosses sources,
        and references that resolve to nothing this region holds.
        document.quality is the file's state (ok, warning, error) and its
        flags, each with a reason. For the text itself use get_file_summary.
        """

        return tools.describe_document(
            knowledge_base, path, source_name, principal, principal_groups
        )

    @mcp.tool(description=TOOLS["get_entity"])
    @anticipated
    def get_entity(
        knowledge_base: str,
        entity_id: str | None = None,
        name: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        """One entity's card, by entity_id (an entity or mention node) or name.

        The spellings it goes by, its sources, and the documents mentioning it,
        counted only from documents the caller may read; none readable is an
        UNKNOWN_ENTITY refusal.
        """

        return tools.get_entity(knowledge_base, entity_id, name, principal, principal_groups)

    @mcp.tool(description=TOOLS["list_quality_issues"])
    @anticipated
    def list_quality_issues(  # noqa: PLR0913 - one argument per filter
        knowledge_base: str,
        source_name: str | None = None,
        severity: str | None = None,
        code: str | None = None,
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        """List the files that need cleaning up, each with its state and the reason.

        Every file is ok, warning or error. Each issue carries "flags", one per
        problem, with "code", "severity" and "reason": unreadable (the last
        sync could not read it and the index holds nothing for it: error),
        stale (its last read failed, so the text served is older: warning),
        script_shell (its server sent only a JavaScript shell), no_text and
        little_text (it extracted no text, or almost none), sensitive (the
        content guard masked or held values). Errors come first.
        Filter by source_name, severity ("warning" or "error") or one code;
        "totals" counts every file by state and by code. A URL removed with
        edit_source_urls or a document archived is no longer listed. One
        file's own flags are in describe_document's document.quality.
        """

        return tools.list_quality_issues(
            knowledge_base,
            source_name,
            severity,
            code,
            limit,
            offset,
            principal,
            principal_groups,
        )

    @mcp.tool(description=TOOLS["list_document_links"])
    @anticipated
    def list_document_links(  # noqa: PLR0913 - one argument per filter
        knowledge_base: str,
        source_name: str | None = None,
        other_source: str | None = None,
        edge_types: list[str] | None = None,
        cross_source_only: bool = False,
        limit: int = 50,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        document: str | None = None,
        direction: str | None = None,
    ) -> dict:
        """List links between indexed documents: how sources and files relate.

        A link is a graph edge whose two ends are both documents (resolved
        imports, references, embeds, links_to ...; never containment).
        source_name keeps links with an end in that source; with other_source
        too, links between the two in either direction. document (a path
        describe_document accepts, naming one document) keeps the links
        touching it, with direction "in" (links to it) or "out" (from it);
        this pages a document's backlinks. edge_types and cross_source_only
        narrow it. Returns a summary per (from_source,
        to_source, edge_type) and one row per linked document pair, paged with
        limit (at most 500) and offset.
        """

        return tools.list_document_links(
            knowledge_base,
            source_name,
            other_source,
            edge_types,
            cross_source_only,
            limit,
            offset,
            principal,
            principal_groups,
            document,
            direction,
        )

    @mcp.tool(description=TOOLS["browse_source"])
    @anticipated
    def browse_source(  # noqa: PLR0913 - one argument per filter
        knowledge_base: str,
        source_name: str | None = None,
        path: str = "",
        limit: int = 200,
        offset: int = 0,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        """Browse a source like a file collection: one folder at a time.

        With no source_name, lists the sources themselves as folders. With one,
        lists the folder at path ("" is the source's root): its sub-folders,
        each with the number of documents beneath it, and the files directly
        in it (paged with limit, at most 500, and offset). breadcrumbs and
        parent lead back up. Each file carries its viewer ("markdown", "code",
        "pdf", "table" ...) and its id, which is its graph node id; read it
        with read_document. Each file carries "quality" (ok, warning or error,
        and its flags with reasons), and each folder -- and the folder listed
        -- "health": the percent readable and the ok / warning / error counts
        beneath it. A file the source lists and never read appears with id
        null and its url. Reads what was indexed, not the filesystem. With
        security.acl_enforced on, only documents the principal may read.
        """

        return tools.browse_source(
            knowledge_base, source_name, path, limit, offset, principal, principal_groups
        )

    @mcp.tool(description=TOOLS["read_document"])
    @anticipated
    def read_document(  # noqa: PLR0913 - one argument per filter
        knowledge_base: str,
        path: str,
        source_name: str | None = None,
        chunk_id: str | None = None,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
    ) -> dict:
        """Read one indexed document's whole content, as the index holds it.

        path is spelled as describe_document takes it, and must name exactly
        one document. Returns the text (the original file when it is still
        the one indexed, otherwise the chunks reassembled in order; PDFs and
        office documents as their extracted text), how to render it (viewer,
        language), its section outline with line numbers, and, given a cited
        passage's chunk_id, the lines that passage spans (focus).
        """

        return tools.read_document(
            knowledge_base, path, source_name, chunk_id, principal, principal_groups
        )

    @mcp.tool(description=TOOLS["export_source"])
    @anticipated
    def export_source(  # noqa: PLR0913 - one argument per option
        knowledge_base: str,
        source_name: str,
        format: str = "zip",  # noqa: A002 - the tool's public argument name
        offset: int = 0,
        include_chunks: bool = False,
        principal: str | None = None,
        principal_groups: list[str] | None = None,
        path_prefix: str | None = None,
    ) -> dict:
        """Export every document of one source as a single file to keep.

        path_prefix narrows it to one folder (everything beneath it) or one
        file, as browse_source names them.

        format is "zip" (each document at its path under files/, its original
        bytes while they are still the ones indexed, else the indexed text;
        plus manifest.jsonl and a README), "jsonl" (one object per document:
        metadata, text, outline) or "parquet" (the same rows as one table).
        include_chunks adds every chunk with its line span and heading path.
        Returns filename, media_type, encoding ("base64" for zip and parquet,
        "utf-8" for jsonl) and content. Paged by size: when has_more is true,
        call again with offset=next_offset for the next part. The documents
        are the ones list_documents lists; with security.acl_enforced on,
        only those the principal may read.
        """

        return tools.export_source(
            knowledge_base,
            source_name,
            format,
            offset,
            include_chunks,
            principal,
            principal_groups,
            path_prefix=path_prefix,
        )
