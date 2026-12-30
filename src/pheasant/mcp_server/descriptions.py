from __future__ import annotations

from pheasant.mcp_server.private_descriptions import PRIVATE_TOOLS

TOOLS: dict[str, str] = {
    "acknowledge_ingest": "Cross the index barrier for receipts whose artifacts now exist.",
    "add_source": (
        "Add a source from one string, the way the web UI's Add box does.\n"
        "``targets`` takes several; only the ones listed in ``refused`` are not added.\n"
        "\n"
        "``target`` is a folder path, a repository URL (github.com, gitlab.com,\n"
        "dev.azure.com ...), a web page URL, ``gdrive:`` for a Google Drive, any\n"
        "OneDrive or SharePoint link (a site, its Site contents, a library, a\n"
        "folder, a list, a page or a sharing link; one source per site, so a\n"
        "second link into a site joins it), a glob of folders with ``split``, or a\n"
        "video or podcast link (``check_media_link`` first says what is kept).\n"
        "``connection`` names the account to read it with (a private\n"
        "repository's token, a Drive or Microsoft 365 sign-in), from\n"
        "``list_connections``. Detects the type, clones what needs cloning,\n"
        "registers and (with ``sync_now``) starts indexing; follow it with\n"
        "``wait_for_sync``."
    ),
    "apply_composition": "Apply an unchanged, actor-owned composition preview.",
    "apply_pilot_entity_change": "Apply a reviewed entity overlay after rechecking scope.",
    "apply_pilot_task_promotion": (
        "Apply an unchanged, explicitly previewed private composition promotion."
    ),
    "apply_tuning_bundle": (
        "Make a bundle this region's live retrieval overlay, for every replica."
    ),
    "archive_artifacts": (
        "Archive artifacts (out of search, kept, restorable), or restore=true to bring "
        "them back.\n"
        "\n"
        "The selection works as on delete_artifacts. Retention archives the same\n"
        "way on its own (get_artifact_settings: retention_days)."
    ),
    "archive_documents": (
        "Remove documents from the index and keep them out of every later sync.\n"
        "\n"
        'documents names each one by id, "<source>/<path>", path, or a path tail\n'
        "that matches exactly one document (a name matching several is refused\n"
        "with the candidates). Its chunks, full-text rows, embeddings and graph\n"
        "nodes are removed. A document from a folder, repository or connector\n"
        "source is archived: its file stays where it is, and incremental and\n"
        "full syncs skip it until reinstate_documents lets it back. An upload's\n"
        'bytes are deleted, so it cannot be reinstated (disposition "removed").\n'
        'Where the region publishes to an indexer, status is "queued" and the\n'
        "removal lands with that sync. With security.acl_enforced on, only\n"
        "documents the principal may read.\n"
        "\n"
        'folders removes every document beneath each "<source>/<path>" folder\n'
        "(up to 5000 a call; a source's root is refused -- remove_source does\n"
        "that). An artifacts folder retires the artifacts in it."
    ),
    "ask_composition": "Return indexed excerpts from a composition or draft.",
    "ask_knowledge_base": (
        "Answer a question from the knowledge base with citations and facts.\n"
        "\n"
        "Use for synthesized cited answers; search_context returns raw passages.\n"
        'Inventory questions ("list sources", "sync status", or @pheasant …)\n'
        'answer from the index (route.intent="inventory").\n'
        "\n"
        'history: oldest-first [{"question": ..., "answer": ...}] (last 6 used).\n'
        "\n"
        'depth: "short" (default), "medium", or "long"/"deep" (deep research;\n'
        'research_knowledge_base runs it as a job). visual: "diagram", "image",\n'
        '"none", or a shape (e.g. "timeline", "table", "mindmap"); figures appear\n'
        'as [fig:n] in "figures" (fetch via get_image).\n'
        "\n"
        "artifact_policy: same as search_context. path_prefix limits to one\n"
        "file/folder under source_name. exclude_documents omits by name/path/id;\n"
        "@current, @dir and @exclude combine in question text.\n"
        "\n"
        'intent: "knowledge", "procedural", or "compose" (new artifact verified\n'
        "against sources; @compose in question). source_names limits to multiple\n"
        'sources. artifacts: "include" (default), "exclude", "only", or bool.\n'
        "save keeps a composed answer (bool).\n"
        "\n"
        "model / decision_model pick catalog ids from list_models. model_routing\n"
        "overrides selection (mode: openai|anthropic|custom|off, models, criteria,\n"
        "reasoning_levels); send model or model_routing, not both.\n"
        "\n"
        "web: off|fallback|always. session: opaque conversation key.\n"
        "attachments: submit_documents receipt ids. live: same as search_context.\n"
        'reuse: "off" skips cache. "receipt": time, calls, tokens.\n'
        "as_of: answer as things stood on that date (see search_context)."
    ),
    "ask_pilot_task": "Return extractive evidence from the task's frozen eligible revisions.",
    "assess_evidence": (
        "Judge whether YOUR evidence answers a question, and whether an answer is supported.\n"
        "\n"
        "For an agent doing its own retrieval (search_context) that wants to\n"
        "know whether to stop searching: pass the question and the passages you\n"
        'hold, as [{"text": ..., "title": ...}] (up to 24, each read up to 4,000\n'
        "characters). Returns probabilities with the thresholds the region's own\n"
        "agent loop reads them against:\n"
        "\n"
        "- sufficient: {verdict, probability, threshold}: enough to answer?\n"
        '- missing: {kind, description} when it is not: "content" (right\n'
        '  place, facts absent), "location" (right kind of file, wrong\n'
        '  package), "kind" (docs where code is needed, or tests instead of the\n'
        '  implementation) or "absent" (nothing bears on it).\n'
        "- passages: [{index, probability, relevant}] unless relevance=false.\n"
        "- answer: {accepted, grounded, responsive, threshold} when you pass\n"
        "  answer: is it supported by the passages it cites with [n] markers\n"
        "  (numbered as you sent them), and does it answer the question?\n"
        "\n"
        'intent is "knowledge" (understand it), "procedural" (do it: needs a\n'
        'real example) or "compose" (build a new artifact: needs every\n'
        "component documented); unset reads it off the question. Only the text\n"
        "you send is judged. DECISIONS_NOT_CONFIGURED: no key for the Decisions API,\n"
        "or it is off; DECISIONS_UNAVAILABLE: retry."
    ),
    "browse_source": (
        "Browse a source like a file collection: one folder at a time.\n"
        "\n"
        "With no source_name, lists the sources themselves as folders. With one,\n"
        'lists the folder at path ("" is the source\'s root): its sub-folders,\n'
        "each with the number of documents beneath it, and the files directly\n"
        "in it (paged with limit, at most 500, and offset). breadcrumbs and\n"
        'parent lead back up. Each file carries its viewer ("markdown", "code",\n'
        '"pdf", "table" ...) and its id, which is its graph node id; read it\n'
        'with read_document. Each file carries "quality" (ok, warning or error,\n'
        "and its flags with reasons), and each folder -- and the folder listed\n"
        '-- "health": the percent readable and the ok / warning / error counts\n'
        "beneath it. A file the source lists and never read appears with id\n"
        "null and its url. Reads what was indexed, not the filesystem. With\n"
        "security.acl_enforced on, only documents the principal may read."
    ),
    "cancel_retrieval_tuning": (
        "Ask the running tuning batch to stop. Resumable: its trials are already stored."
    ),
    "cancel_sync": (
        "Stop the sync of one source, running now or still waiting in the index queue.\n"
        "\n"
        "A running sync stops at its next item, or inside a long one (a paced\n"
        "web page, a long PDF's next page range), usually within a few seconds,\n"
        'so this answers ``status: "cancel_requested"`` with ``stage:\n'
        '"running"``; get_sync_status and list_jobs show it as cancelled once\n'
        "it has stopped. A sync still waiting for an indexer (get_index_queue)\n"
        'answers ``stage: "queued"`` and never starts, even if the indexer that\n'
        "claimed it dies and the queue delivers it again. It works whichever\n"
        "process is running the sync. A worker that cannot stop is ended after\n"
        "``sync.concurrency.cancel_grace_seconds`` (60). Everything indexed\n"
        "before the stop is kept, and the next incremental sync (sync_source)\n"
        "carries on from there. Refused with SYNC_NOT_RUNNING when nothing of\n"
        "the source is running or waiting. ``reason`` and ``requested_by`` are\n"
        "recorded with the cancel."
    ),
    "compare_composition_history": "Compare two retained, currently authorized evidence runs.",
    "compare_pilot_task_history": "Compare retained runs in the same live task generation.",
    "compose_artifact": (
        "Offload building a NEW artifact to the region: a configuration, script,\n"
        "module or set of files assembled from parts the sources document, when\n"
        "no single passage holds the finished thing.\n"
        "\n"
        "Use it instead of assembling yourself when the parts are spread across\n"
        "many documents. The region plans one search per component, reads each\n"
        "one's reference page, writes the artifact in one pass, then checks and\n"
        "corrects it: arguments against that page, required arguments,\n"
        "undeclared references, invented types, components left out or that\n"
        "would not do what they are for. Values the sources do not give become\n"
        "placeholder variables. For a question the sources answer use\n"
        "ask_knowledge_base; for passages to judge yourself, search_context.\n"
        "\n"
        "request says what to build and how it must behave: name the output\n"
        "files, list each component as a numbered requirement with what it is\n"
        "for, and state conventions (one resource per sub-component, every\n"
        "environment-specific value a variable). source_names keeps every\n"
        "search inside the sources that document the parts (see list_sources).\n"
        "\n"
        "By default it returns a job at once: call get_job(job_id) until status\n"
        'is "succeeded" or "failed" (several minutes). The job\'s result is\n'
        "{summary, files: [{name, language, content}], not_covered (what the\n"
        "sources do not document and the reader must fill in), citations\n"
        "[{index, source, path, section}] for the [n] comments in the files,\n"
        "trace, route, error}. wait=true blocks and returns that result, for\n"
        "clients without a short tool timeout. While a job runs, get_job's\n"
        "progress.phase names the last step it finished and its log every step.\n"
        "\n"
        "The region cannot run the artifact's own tool (a compiler, terraform\n"
        "validate, a linter): run it yourself. To revise, call again with\n"
        "previous_job=<that job_id> and a request naming exactly what to change\n"
        "(the validator's errors, a design fix); the rest is kept. The result's\n"
        "dropped_from_previous lists component types the revision no longer\n"
        "declares. Without the job (another region, or after a restart) pass\n"
        'history=[{"question": request, "answer": <the files>}]: an artifact in\n'
        "the last turn is the draft to edit.\n"
        "\n"
        "save=true keeps the result as an artifact (the job's result names\n"
        "artifact_id); unset follows the region's auto_save. session files it\n"
        "under that conversation."
    ),
    "configure_answer_reuse": (
        "Read or set answer reuse (Admin to set). mode: off, or auto (serve a\n"
        "repeated question's kept answer while its evidence is unchanged).\n"
        "ttl_seconds: the longest a kept answer is served."
    ),
    "configure_artifacts": (
        "Change how this region keeps artifacts, for every replica at once.\n"
        "\n"
        "changes is any of: enabled (bool), auto_save (bool: keep every composed\n"
        "answer), index_interval_seconds (int: the artifacts source is indexed on\n"
        "the beat at most this often), yield_to_content (bool), retention_days\n"
        "(int, 0 keeps), retention_kinds (list of files/report/thread)."
    ),
    "configure_model_routing": (
        "Save region routing defaults (Contributor/Admin). configuration has mode\n"
        "(openai, anthropic, custom or off), models (catalog ids for custom),\n"
        "criteria (the decision model's runtime rubric) and optional reasoning_levels\n"
        "(catalog id to low/medium/high). For an ephemeral session/request choice,\n"
        "pass model_routing to ask_knowledge_base instead; no save permission needed."
    ),
    "configure_sync_defaults": (
        "Set how often every source syncs on the scheduler unless it sets its own.\n"
        "\n"
        "Seconds (900, 1800, 3600, 7200, 21600, 43200, 86400, 604800 are the Syncs\n"
        "page's choices), or null for every scheduler beat. Applies to every\n"
        "replica at once. list_sync_pipelines reports it under defaults."
    ),
    "configure_sync_pipeline": (
        "Change how and when one source syncs. Only the settings given change.\n"
        "\n"
        '``settings`` keys: ``schedule`` ("auto": the scheduler and the source\'s\n'
        'own triggers; "manual": only when asked), ``paused`` (hold an auto\n'
        "schedule), ``pipeline`` (false deletes it: nothing syncs the source),\n"
        "``interval_seconds`` (web: the shortest recheck interval; folders and\n"
        "repositories: unused), ``max_refresh_seconds`` (web: the longest),\n"
        "``max_items_per_run`` (web: pages fetched per run at most),\n"
        "``min_request_interval_seconds`` (web: seconds between requests to a\n"
        "site; null reads its robots.txt), ``respect_robots``, ``on_startup``,\n"
        "``on_file_change``, ``on_git_commit``, ``min_interval_seconds`` (how often\n"
        "the scheduler syncs it, e.g. 3600 hourly or 86400 daily; null follows\n"
        "the region default, configure_sync_defaults), ``yield_to_content``\n"
        '(wait while other sources sync), ``fetch`` (web: "rendered" reads a\n'
        "script-shell page through a page renderer). ``sync_now`` starts a sync after\n"
        "saving. Returns the pipeline as describe_sync_pipeline does."
    ),
    "configure_web_research": (
        "Read or set the region's web research (Admin to set). With no mode or\n"
        "keep, returns the settings and whether a search key is connected. mode:\n"
        "off, fallback (read the web only when the knowledge base cannot answer)\n"
        "or always. keep: register the pages an answer cited as sources.\n"
        "providers: order from searxng, exa. exa_type: lite|auto|deep-lite|deep.\n"
        "exa_monthly_cap_dollars, exa_over_cap (fallback|refuse). scope: workspace\n"
        "sets the default."
    ),
    "configure_web_search": (
        "Read or set the workspace's Exa (security.manage): exa_connection,\n"
        "exa_workspace_monthly_cap_dollars, exa_features (answers, gtm, websets);\n"
        "reset names settings to default."
    ),
    "list_exa_calls": (
        "Exa query log (security.manage): query, KB, feature, cost, outcome.\n"
        "Filters; before takes the previous page's next."
    ),
    "get_exa_spend": (
        "Exa spend (security.manage): totals by workspace, KB (with cap), feature,\n"
        "day and outcome."
    ),
    "preview_exa_webset": "Exa Webset by id: title, entity, criteria, enrichments.",
    "add_past_pages": (
        "Fill in a web source's past from Exa: its pages as they were on as_of,\n"
        "kept as past versions. At most 25 a call (repeat for remaining); billed\n"
        "per page, so dry_run first for the count and price."
    ),
    "list_document_versions": (
        "One document's versions, newest first, with when each was current and\n"
        "why it ended. Pass a version's as_of to read_document. Works for a\n"
        "document its origin has since deleted."
    ),
    "link_exa_webset": (
        "Link an Exa Webset by id as a read-only source: item documents plus\n"
        "table/<table_name>.csv; then sync_source."
    ),
    "conflicts": (
        "Pairs of documents answers found disagreeing (claim, both quotes and\n"
        "dates, stance), and deciding one. action: list (status open, resolved\n"
        "or all), or for conflict_id: prefer (side a or b ranks first for the\n"
        "claim), archive (remove side a or b) or dismiss (not a disagreement)."
    ),
    "connect_organization": (
        "Let a customer's Microsoft Entra tenant sign in (Admin only).\n"
        "\n"
        "``tenant_id`` is that organization's Entra tenant id. ``domains`` are\n"
        "names its people may type at sign-in instead (``contoso.com``).\n"
        "``default_role`` (Reader or Contributor) gives every member that role;\n"
        "without it members are granted one at a time with ``grant_access``.\n"
        "Returns ``admin_consent_url``, which the organization's directory admin\n"
        "opens once, and ``sign_in_url`` for its people. ``workspace`` (operator\n"
        "admin) binds the tenant to one company workspace: its people then see\n"
        "only that workspace."
    ),
    "connect_service": (
        "Connect an account with a token or key: GitHub, GitLab, Azure DevOps,\n"
        "Google Drive (service account or access token), an API token, OpenAI,\n"
        "Azure AI Foundry, Anthropic, Gemini, or any environment variable.\n"
        "\n"
        "``fields`` are the method's fields from ``list_connections`` (e.g.\n"
        '``{"token": "..."}`` for GitHub, ``{"api_key": "...", "endpoint":\n'
        '"https://<resource>.services.ai.azure.com"}`` for Foundry). With\n'
        "``verify`` the service is asked first, and a secret it rejects is not\n"
        "stored (CONNECTION_REJECTED). ``name`` defaults to the provider. A model\n"
        "key stands in for its variable (OPENAI_API_KEY ...) unless the operator\n"
        "set that variable. Then add a private repository or Drive with\n"
        "``add_source(target, connection=name)``. A secret passed here passes\n"
        "through this conversation; prefer the web UI for one you would not\n"
        "paste into a chat."
    ),
    "consolidate_artifacts": (
        "Apply scope TTLs, supersession retention, reinforcement and compaction."
    ),
    "create_knowledge_base": (
        "Create a knowledge base.\n"
        "\n"
        "``placement: pool`` (default outside a fleet) makes one on this\n"
        "region's resources at once; pass its id as ``knowledge_base`` to any\n"
        "tool. ``ttl_days`` archives it after that many days (0 never);\n"
        "``visibility: owner`` hides it; ``template: copy`` + ``copy_from``\n"
        "copies another's sources; ``sources``: paths or URLs to add;\n"
        "``workspace`` (operator admin) names the company workspace it joins.\n"
        "``placement: slot`` claims a fleet slot (Admin, with ``admins``);\n"
        "FLEET_NO_CAPACITY: call request_capacity."
    ),
    "create_pilot_board": "Create a private board.",
    "create_pilot_task": "Freeze an authorized composition for a short task.",
    "create_visual": (
        "Draw a visual grounded in the knowledge base, in any shape, or show its images.\n"
        "\n"
        'request says what to draw and from what viewpoint ("the release\n'
        'process for a new engineer", "compare the three rollout options").\n'
        "node_ids (up to 12 chunk or file ids, from a search_context hit or an\n"
        "answer's citations) draws from exactly those passages, or redraws them\n"
        "in another shape; without them the region searches for the request.\n"
        "\n"
        'kind picks the shape: "flow", "sequence", "hierarchy" (tree / org\n'
        'chart), "mindmap", "concept" (network), "cycle", "timeline",\n'
        '"swimlane", "layers" (stack), "groups" (categories), "table"\n'
        '(comparison), "quadrant" (2x2), "chart" (bar or line, from numbers the\n'
        'passages state), "canvas" (free layout), the UML diagrams "class",\n'
        '"activity", "state" and "usecase", or "image" to show the images those\n'
        'passages hold. Common names work too ("venn", "2x2", "bar chart").\n'
        "Unset, the request decides.\n"
        "\n"
        "Every node, edge, lane and table cell in visual.diagram lists the\n"
        'passage numbers ("cites") that support it; an element nothing supports\n'
        'is marked "inferred", a chart value no passage states is marked\n'
        "unverified, and a mostly inferred visual is declined with a reason.\n"
        "visual.mermaid (visual.markdown for a table) is the same visual as\n"
        "text; visual.redraw carries the node_ids to redraw it as another kind.\n"
        "With no model connected it is built from the graph edges between those\n"
        "passages."
    ),
    "delete_artifact": "Retire an artifact from search; immutable published versions remain.",
    "delete_artifacts": (
        "Delete many artifacts at once: by ids, or by owner / session / kind / before.\n"
        "\n"
        "dry_run defaults to true and lists what would go; call again with\n"
        "dry_run=false, and with that answer's versions as seen: then only the\n"
        "listed items go, and any that changed since come back in changed. At\n"
        "most 5,000 ids per call. A selection naming\n"
        "nothing is refused. This removes active content; published versions remain in "
        "history."
    ),
    "delete_evaluation_run": (
        "Delete a terminal evaluation job and its replay/metric history; outputs survive."
    ),
    "delete_sync_pipeline": (
        "Delete a pipeline's schedule, or the pipeline itself.\n"
        "\n"
        '``what="schedule"``: the source syncs only when asked (sync_source).\n'
        '``what="pipeline"``: nothing syncs it, not even when asked; its\n'
        "indexed documents stay searchable until the source is removed\n"
        "(remove_source). configure_sync_pipeline with ``pipeline: true``\n"
        "brings a deleted pipeline back."
    ),
    "delete_tuning_experiment": (
        "Delete terminal tuning history and cold trials; promoted configurations survive."
    ),
    "describe_document": (
        "Describe one indexed document: its row, outline, symbols and links.\n"
        "\n"
        'path is a relative path, "<source>/<path>", or a unique tail of one\n'
        '("deploy.md"), matched without regard to case. When it names several\n'
        'documents, "document" is null and "candidates" lists them. Returns the\n'
        "chunk count, the section headings, the symbols it defines, the\n"
        'documents it links to ("links_to") and that link to it\n'
        '("linked_from"), each with edge types and whether it crosses sources,\n'
        "and references that resolve to nothing this region holds.\n"
        "document.quality is the file's state (ok, warning, error) and its\n"
        "flags, each with a reason. For the text itself use get_file_summary."
    ),
    "describe_gap": "One gap: demand, cause and evidence, its questions, history, actions.",
    "describe_knowledge_base": (
        "Describe what this knowledge base holds, without searching it.\n"
        "\n"
        "Returns its name and description, every source with its type, status,\n"
        "last-indexed time and document count, totals, and the file types in\n"
        'play. Use it for "which sources are there" or "how many documents",\n'
        "which search_context cannot answer: a search returns the passages that\n"
        "best match the words, not a list. Memory records and internal sources\n"
        "are not counted. With security.acl_enforced on, only documents the\n"
        "principal may read are counted."
    ),
    "describe_retrieval": (
        "Report how this knowledge base retrieves, and what you can override.\n"
        "\n"
        "Returns the standing configuration (default mode, result count,\n"
        "retrieval rounds and depth), which search modes actually work here\n"
        "(semantic search is only offered when a vector index exists), the\n"
        "sources present, and the criteria each retrieval tool accepts per\n"
        "call. Call this before guessing at parameters for an unfamiliar\n"
        "region."
    ),
    "describe_source": (
        "Describe one source in detail, without searching it.\n"
        "\n"
        "Returns its type, location, status and last-indexed time; its document\n"
        "count and size; its documents by file type and by top-level directory;\n"
        "the five most recently indexed; and link counts per other source and\n"
        "edge type, outgoing (its documents link to) and incoming (linked from).\n"
        "Links are graph edges between two indexed documents: resolved imports,\n"
        "references, embeds and the like. With security.acl_enforced on, only\n"
        "documents the principal may read are counted."
    ),
    "describe_sync_pipeline": (
        "Describe one source's sync pipeline in depth.\n"
        "\n"
        "Everything list_sync_pipelines gives, plus ``stages`` (seconds per\n"
        "stage of the latest run: listing, fetching, preparing, committing,\n"
        "embedding, ...), ``runs`` (the last ten, each with its ``trace_id``:\n"
        "its OpenTelemetry spans are in the region's logs under that id),\n"
        "``failures`` (the latest run's unreadable documents grouped by cause,\n"
        'e.g. "HTTP 404"), ``next_due`` (the web pages checked next, with when)\n'
        "and ``settings`` (every value configure_sync_pipeline can change)."
    ),
    "disable_source": "Disable a source without deleting its state.",
    "disconnect_organization": (
        "Disconnect an organization (Admin only): its people can no longer\n"
        "sign in and every grant made to them is removed."
    ),
    "edit_source_urls": (
        "Add pages to a web collection (or API source) or take them out, or\n"
        "links to a SharePoint/OneDrive source (sites, libraries, folders, lists,\n"
        "pages: each read with everything beneath it).\n"
        "\n"
        "``add`` joins URLs on after the ones already listed, each once;\n"
        "``remove`` takes URLs off. Every other page stays as indexed. Returns\n"
        "``urls`` (the list afterwards), ``added``, ``removed``,\n"
        "``already_listed`` and ``not_listed``. With ``sync_now`` the source\n"
        "syncs, which fetches an added page and removes a removed one from the\n"
        "index. Use this rather than ``register_source`` to change one page:\n"
        "``register_source`` replaces the whole list. Only public addresses are\n"
        "accepted unless ``security.allow_agent_private_urls`` is set; a\n"
        "SharePoint source takes OneDrive and SharePoint links only."
    ),
    "end_pilot_task": "End a task and close all task-bound reads.",
    "explain_composition": "Resolve a private composition against current permissions.",
    "explain_node": "Explain what an indexed graph node represents.",
    "explain_retrieval_measures": (
        "What every tuning measure means, and the misreading each one invites.\n"
        "\n"
        "Call this before acting on a number from a tuning report or health\n"
        "payload — several of them look alarming and are normal."
    ),
    "export_artifact": (
        'The artifact as a file to save: format "markdown", "html" or "zip".\n'
        "\n"
        "markdown and html come back as {filename, media_type, content}; zip\n"
        "(every file at its path, a README and the HTML report) as {filename,\n"
        "media_type, base64}. With file, that one file exactly as written."
    ),
    "export_knowledge_base_pack": (
        "Export a knowledge base as one signed file. preview=true (default) only says what would\n"
        "leave and what stays; preview=false starts a job (wait_for_job), then GET\n"
        "result.download. recipients (pack addresses) encrypts it. It cannot be recalled.\n"
        "meaning_behind lists passages without embeddings; wait_for_meaning waits for them."
    ),
    "export_source": (
        "Export every document of one source as a single file to keep.\n"
        "\n"
        "path_prefix narrows it to one folder or file, as browse_source names them.\n"
        "\n"
        'format is "zip" (each document under files/, its original bytes or,\n'
        "if they changed, the indexed text; plus manifest.jsonl and a README),\n"
        '"jsonl" (one object per document:\n'
        'metadata, text, outline) or "parquet" (the same rows as one table).\n'
        "include_chunks adds each chunk's lines and heading path.\n"
        "Returns filename, media_type, encoding (base64 or utf-8) and content. While\n"
        "has_more is true, call again with offset=next_offset. Holds only documents you may read."
    ),
    "export_usage": (
        "The Admin page's usage measures as one file (Admin only).\n"
        "\n"
        '``format`` "csv" is a ZIP (``encoding: base64``) holding one CSV per\n'
        "section of get_usage (totals, by_day, by_model, by_organization,\n"
        "by_channel, people, latency), ``spend.csv`` (this month's model spend\n"
        "against its limit and whether access is suspended, from\n"
        'get_region_controls) and ``report.json``; "json" is the same as one\n'
        "document (``encoding: utf-8``). Returns ``filename``, ``media_type``,\n"
        "``encoding``, ``content`` and ``bytes``: decode ``content`` and write it\n"
        "to ``filename``. Cost and spend amounts are null unless you operate the\n"
        "region."
    ),
    "export_usage_traces": (
        "The interaction ledger's rows behind the usage totals, as JSON lines (Admin "
        "only).\n"
        "\n"
        "Filter as list_usage_sessions does (``person``, ``organization``,\n"
        "``model``, ``calls``, ``match``, ``modality``, ``operation``,\n"
        "``client``, ``token``, ``kind``, ``job``) or name one ``session``. Returns\n"
        "``filename``, ``content`` (one JSON object per line, oldest first,\n"
        "attributes included: models, route, steps, tokens), ``rows`` and\n"
        "``has_more``: while it is true call again with ``offset=next_offset``\n"
        "(2,000 rows a page)."
    ),
    "extend_pilot_task": "Extend a live task and advance its generation.",
    "find_composition_evidence": (
        "Find your authorized receipts referring to an indexed document."
    ),
    "get_artifact": (
        "One kept artifact with its contents, shown in pheasant's artifact view.\n"
        "\n"
        "Returns its listing entry plus payload: {question, summary, files:\n"
        "[{name, language, content}], not_covered, citations, answer (a\n"
        "report's text)}. A host that renders MCP Apps draws it.\n"
        "Write the files out yourself from payload.files.\n"
        "validity (served quotes only): no_longer_provable lists citations\n"
        "whose source changed. recheck=true checks now."
    ),
    "get_artifact_settings": (
        "How this region keeps artifacts: auto_save, indexing schedule, retention.\n"
        "\n"
        "settings is what is in force, defaults what the config says, changed\n"
        "the keys somebody changed (and updated_by, updated_at)."
    ),
    "get_composition_evidence": (
        "Read your own receipt only while its evidence remains authorized."
    ),
    "get_composition_history": "Read retained indexed passages, subject to current access.",
    "get_entity": (
        "One entity's card, by entity_id (an entity or mention node) or name.\n"
        "\n"
        "The spellings it goes by, its sources, and the documents mentioning it,\n"
        "counted only from documents the caller may read; none readable is an\n"
        "UNKNOWN_ENTITY refusal."
    ),
    "get_evaluation_report": (
        "Return the latest knowledge-effectiveness report, with its gates and limits."
    ),
    "get_evaluation_status": (
        "How far an evaluation batch has got: phase, units done, attempts, status."
    ),
    "get_file_summary": "Return summary and provenance for one indexed file.",
    "get_graph_neighbors": (
        "Return graph neighbors around a node, breadth-first along outgoing edges.\n"
        "\n"
        "node_id is any graph node id: a search hit's node_id or chunk_id, or a\n"
        "neighbour returned by search_context's expand. Structural (contains)\n"
        "edges are walked first. edge_types keeps only those edges;\n"
        "exclude_edge_types and exclude_node_types prune the walk itself, so a\n"
        "hub's indexes fan-out does not spend the budget. max_nodes bounds the\n"
        "walk (unbounded by default; set it when starting from a directory or\n"
        "source node). Each neighbour carries its depth, the edge types it was\n"
        "reached by, its path from node_id, and its attributes."
    ),
    "get_graph_slice": (
        "Return the connected sub-graph around a node: nodes plus every link among them.\n"
        "\n"
        "Where get_graph_neighbors returns a list of nodes reached, this returns\n"
        "the induced sub-graph (nodes, links between any two of them, and each\n"
        "node's hop distance under depths), which is what you want to reason\n"
        "about how a set of results relate to each other. truncated is true\n"
        "when the slice filled limit before running out of graph."
    ),
    "get_image": (
        "Return an indexed image as image content, with its caption and path.\n"
        "\n"
        "node_id is an image's id — from an answer's \"figures\", a search hit\n"
        'whose type is "image", or create_visual with kind "image". Images a\n'
        "document references (![...](img.png)) are linked to it at index time,\n"
        "so a figure is always something this region holds and may show you.\n"
        "Raster formats only (png, jpeg, webp, gif). For a page, slide or video moment,\n"
        "node_id is the document and still the name in its place's preview address."
    ),
    "get_index_queue": (
        "Outstanding index tasks and whether an indexer has claimed each one.\n"
        "\n"
        "On a fleet, ``sync_source`` answers ``status: queued``: the sync was\n"
        "published, not run. Each task here is ``awaiting_claim`` (no indexer\n"
        "has taken it yet; watch ``waiting_seconds``), ``retry_scheduled``,\n"
        "``claimed``, ``claim_lapsed`` (its indexer stopped heartbeating) or\n"
        '``dead``. On NATS ``listing`` is ``"ledger"``: the waiting syncs come\n'
        "from the region's request ledger (cancel_sync reaches them), and\n"
        '``depth`` counts the broker\'s messages. ``listing: "unavailable"``\n'
        "means they cannot be listed, so an empty ``tasks`` there is not\n"
        '"nothing waiting". With the queue off, syncs run where they are asked\n'
        "and this reports ``enabled: false``."
    ),
    "get_indexing_timings": (
        "Per-stage p50/p95/p99 ms from change to sync end, per source.\n"
        "\n"
        "Stages: queue_ms, lane_wait_ms, prepare_ms, commit_ms, visible_ms,\n"
        "total_ms; null where a stage does not apply. ``recent`` lists the\n"
        "latest documents' own timings."
    ),
    "get_ingest_monitor": (
        "Per source: its lane (index partition, owning indexer), freshness\n"
        "(when its last write became searchable), whether its cross-source\n"
        "links are catching up, and what did not read with the fixes that apply\n"
        "(recheck_documents; configure_sync_pipeline ``fetch: rendered``)."
    ),
    "get_ingest_status": "Return receipts: accepted, indexed, rejected or failed, per item.",
    "get_job": "Inspect phase, counts, messages, and outcome of a background job.",
    "get_model_prices": (
        "What each catalog model costs per million tokens (operator admin only).\n"
        "\n"
        "For each model (``kind`` chat, decision or embedding): ``catalog`` (the\n"
        "deployment's price), ``override`` (one set at runtime, if any) and\n"
        "``effective`` (the one charged now; null is unpriced), plus\n"
        "``history``, newest first: who changed which price, when, from what to\n"
        "what. Same operation as GET /models/prices."
    ),
    "get_model_routing": (
        "Get automatic model routing settings, defaults and whether you can save them."
    ),
    "get_pilot_board": "Read the current authorized board revision.",
    "get_pilot_entity": "Read cited mentions, related entities and visible change history.",
    "get_pilot_task": "Read a live task after reauthorizing its frozen snapshot.",
    "get_pilot_task_evidence": "Read task evidence only while the task and snapshot remain live.",
    "get_pilot_task_history": (
        "Read or replay retained evidence while its task generation remains live."
    ),
    "get_readiness_contract": (
        "Report what this build supports, with a digest a harness can pin.\n"
        "\n"
        "Read this before assuming a tool name or a capability. Every row names\n"
        "the readiness gap it closes and reports `proven`, `supported`,\n"
        "`declared_untested` or `unsupported` — and an unsupported row carries\n"
        'its reason, because "this region cannot" and "this region did not\n'
        'mention it" call for different responses.\n'
        "\n"
        "The `refusal_codes` table is how an MCP client maps a refusal's text\n"
        "onto a machine-readable code: this transport carries a string and\n"
        "nothing else, so the mapping is published rather than inlined."
    ),
    "get_region_controls": (
        "The operator's controls over this knowledge base (Admin only).\n"
        "\n"
        "``access.suspended`` is the kill switch: while it is on, every request\n"
        "is refused with ACCESS_SUSPENDED except an operator admin's.\n"
        "``spend`` is this calendar month's (UTC) chat, judgement and embedding\n"
        "spend at the catalog's stated prices against ``limit`` (default 500 a\n"
        "month); at the limit (``reached``) model calls are refused with\n"
        "SPEND_LIMIT_REACHED until ``resets_on`` or until the limit is raised,\n"
        "while text search, browsing and reading keep working. The amounts are\n"
        "shown to an operator admin only; others see ``percent_used``.\n"
        "``deep_research`` is what one deep-research answer (@detailed / @deep)\n"
        "may spend (``answer_spend_limit``, default 5; research wraps up at\n"
        "``wrap_up_percent``) and how many run at once per api process\n"
        "(``max_concurrent``, default 2).\n"
        "``answers`` is how many answers of any kind one api process runs at once\n"
        "(``max_concurrent``) and how long the next one waits for a slot before\n"
        "ASSISTANT_BUSY (``wait_seconds``).\n"
        "``can_change`` says whether the caller may call set_region_controls."
    ),
    "get_region_status": (
        "Say whether the region is fully awake, and if not, what is still starting.\n"
        "\n"
        "A region that scales to zero wakes on its first request, and its parts\n"
        "come up at different speeds. ``status`` is ``ready`` (nothing to wait\n"
        "for), ``waking`` (a part is still starting; calls that need it may\n"
        "fail, so wait and retry), ``warming`` (everything answers, but the\n"
        "database is still reloading its cache, so the first answers may be\n"
        "slower) or ``unavailable``. ``components`` gives each part's state and\n"
        "a sentence; ``elapsed_seconds`` is how long this wake has taken so far\n"
        "and ``typical_seconds`` how long one usually takes. ``health`` is\n"
        "healthy, tidying or needs_you, with memory, disk, storage by kind and\n"
        "stuck work. Call it when a tool times out or reports something unreachable."
    ),
    "region_upkeep": (
        "Preview a tidy, list held items, or restore one. action is preview, held\n"
        "or restore (with item_id). Only a person can apply a tidy or remove a held\n"
        "item early: give them ``approve_at``."
    ),
    "get_relevant_files": (
        "Return files likely needed for a coding or research task.\n"
        "\n"
        "session identifies the conversation this call belongs to. It is\n"
        "recorded, never enforced -- pass a stable opaque string and the\n"
        "region can keep one refined memory per session; omit it and nothing\n"
        "changes. Like principal, it is asserted by you and verified by\n"
        "nobody."
    ),
    "get_repo_map": "Return a compact repository map for one source.",
    "get_retrieval_diagnosis": (
        "Where retrieval loses documents, by pipeline stage, and what a parameter can reach."
    ),
    "get_retrieval_health": (
        "How retrieval is behaving on live traffic: empty rate by stage, arm "
        "contribution.\n"
        "\n"
        "Needs no cohort and no proof, so it works between tuning batches — but\n"
        "it says what the pipeline did, never whether an answer was correct."
    ),
    "get_retrieval_lineage": (
        "Every retrieval configuration this region has served: what changed, when, and why."
    ),
    "get_retrieval_parameters": (
        "What this region ranks with, whether a tuning bundle is in force, and what is tunable."
    ),
    "get_retrieval_tuning_status": (
        "How far a tuning batch has got: phase, units done, attempts, status."
    ),
    "get_snapshot": "Return a snapshot's manifest and whether the region still stands there.",
    "get_sync_history": "Return runtime source lifecycle history.",
    "get_sync_status": "Return source freshness and last sync status.",
    "get_telemetry_status": (
        "Where this region's telemetry goes and what it records (Admin only).\n"
        "\n"
        "``destinations``: Prometheus (/metrics), span lines on stdout, the OpenTelemetry\n"
        "collector (OTLP) and Application Insights (through it, or Container Apps' managed\n"
        "agent: ``via``), each with ``configured`` and why. ``recording`` is what is\n"
        "captured; ``signals`` every span, logger and metric prefix; ``queries`` KQL to\n"
        "find them. ``extensions``: each one's summary, Admin tab and model ``cost`` over\n"
        "the window, priced as get_usage does. ``answered_by`` names the process: every\n"
        "tier has its own settings. Addresses are an operator admin's (``addresses_shown``)."
    ),
    "get_tuning_objective": (
        'What "better" means here, and what optimizing it accepts getting worse.'
    ),
    "get_usage": (
        "What the region was used for over the last ``days`` days (Admin only).\n"
        "\n"
        "``totals`` and ``by_day`` count questions, searches, model calls and\n"
        "tokens; ``by_model`` splits tokens by model, ``people`` and\n"
        "``by_organization`` by who asked, ``by_channel`` by surface.\n"
        "``latency`` gives answer and search p50 / p95 in milliseconds (bucket\n"
        "upper bounds, not exact). ``size`` is documents, chunks and indexed\n"
        "bytes against the region's ceiling. ``cost`` is at the prices the\n"
        "operator stated in the model catalog and is null unless you operate\n"
        "the region; ``unpriced_models`` names models whose tokens are counted\n"
        "with no price. USAGE_NOT_ENABLED means the region keeps no totals."
    ),
    "get_usage_session": (
        "One session's calls in order (Admin only): each question and answer,\n"
        "the models that ran, the steps the answer took with their tokens and\n"
        "timings, and ``kql``, a Log Analytics query for the session's spans\n"
        "(paste it into the workspace's Logs). The JSON-lines export is HTTP\n"
        "only: GET /usage/sessions/{session}/export. Filters as in\n"
        "list_usage_sessions; with ``match``, only the calls it finds. Each call\n"
        "has ``depth`` and ``parent_span_id`` (a job's or a stream's own row is\n"
        "a child of the call that started it), ``kind`` and, where recorded,\n"
        "``route``, ``client``, ``job_id``, ``action``, ``models`` and ``cost``.\n"
        "With ``job`` and no session: every row of that job, wherever made.\n"
        "While ``truncated`` is true, pass ``next_cursor`` as ``after``."
    ),
    "grant_access": (
        "Give a person access by their sign-in name, or change their role.\n"
        "\n"
        "``role`` is Reader, Contributor or Admin. An Admin grants any of them;\n"
        "a Contributor grants Contributor or Reader, in their own organization;\n"
        "a Reader cannot grant (ACCESS_ROLE_NOT_GRANTABLE). ``organization`` is a\n"
        "connected organization's tenant id or domain, default your own. Returns\n"
        "``sign_in_url``: give it to the person. Nobody can change their own\n"
        "access."
    ),
    "knowledge_builder_canvas": (
        "Read a kb or built canvas. Supply layout and expected revision together to save."
    ),
    "list_access": (
        "Who has access to this knowledge base and what you may grant.\n"
        "\n"
        "``people`` are the grants (``pending`` until that person first signs\n"
        "in), ``grantable_roles`` the roles you may hand out, ``organizations``\n"
        "the connected customer directories with their sign-in links. A\n"
        "Contributor sees their own organization; a Reader is refused."
    ),
    "list_activity": (
        "Every action in the region as one item, from requested to done: the\n"
        "same list the UI's Activity view shows (GET /activity).\n"
        "\n"
        "Each item's state is waiting (published, no indexer has claimed it yet;\n"
        "retry or lapsed say why it is waiting again), claimed, running, stalled\n"
        "or done (outcome: succeeded, failed, cancelled, dead or published).\n"
        "Unlike list_jobs it includes syncs that are published but not yet\n"
        "claimed, so an agent can tell a busy indexer from a missing one; the\n"
        "item keeps one id from waiting to done (its job_id once claimed, for\n"
        "get_job and wait_for_job). origin says which surface started it (ui,\n"
        "api, mcp, cli). queue.unlisted_waiting counts waiting syncs the queue\n"
        "cannot list. Cancel with cancel_sync."
    ),
    "list_archived_documents": (
        "List the documents removed from the index and held out of syncs.\n"
        "\n"
        "Optionally of one source, and of one folder of it (path_prefix). Each\n"
        "carries when and by whom it was archived and whether it is reinstatable\n"
        "(an upload awaiting deletion is not). Paged with limit (at most 500)\n"
        "and offset."
    ),
    "list_artifact_candidates": (
        "Review unadmitted artifact proposals and their observation evidence."
    ),
    "list_artifact_records": (
        "List typed artifacts visible to this principal, optionally including history."
    ),
    "list_artifacts": (
        "List kept artifacts: newest day first, then person, then time.\n"
        "\n"
        "owner, conversation_id and kind narrow it; archived=true lists what\n"
        "retention archived instead. q searches title, kind, channel, owner, file\n"
        "paths and summary, case-insensitively (* any run, ? one character; no\n"
        "wildcard means contains, at most 200 characters). wiki lists the wiki's\n"
        "pages that match, when there are any and nothing else narrows the list\n"
        '(kind="wiki" lists only them): read one with read_wiki_page and its\n'
        "slug. Kept artifacts are\n"
        "knowledge: each lands in\n"
        'the "artifacts" source at <yyyy>/<mm>/<dd>/<owner>/<session>/<title>--<id>/\n'
        "(its files, a README.md whose Sources link the documents it cites, and\n"
        "report.html for a report with a diagram), indexed on a schedule rather\n"
        'than at save time -- index_status is "pending" until it is, then\n'
        '"indexed". Each entry is {id, kind ("files", "report" or "thread"),\n'
        "title, created_at, owner, conversation_id, channel, folder, files,\n"
        "has_visual, index_status, trace: {intent, keywords, accepted,\n"
        "degraded, trace_id}}, without contents: get_artifact has those."
    ),
    "list_audit_events": (
        "Who did what in the region, newest first (Admins): source changes,\n"
        "access grants, team members, verifications, controls and prices, each\n"
        "with actor, sign-in method and surface (via: ui, api, mcp ...).\n"
        'action_prefix selects a family ("source.", "gtm."). since/until are ISO\n'
        'times. before is the previous page\'s next. format "csv" or "jsonl"\n'
        "returns every match as one file in content instead of a page."
    ),
    "list_composition_history": "List retained runs still authorized for the current person.",
    "list_compositions": "List compositions for the current personal or shared workspace.",
    "list_connections": (
        "List connected accounts and what can be connected.\n"
        "\n"
        "``connections`` names each one's provider, the account its service\n"
        "reported, a four-character hint and which sources read with it -- never\n"
        "the secret. ``providers`` is the catalog: each provider's ``methods``\n"
        "and the ``fields`` each method takes, which is what ``connect_service``\n"
        "expects. ``vault.available`` false means this region holds no key to\n"
        "store accounts with (its ``reason`` says what to set)."
    ),
    "list_document_links": (
        "List links between indexed documents: how sources and files relate.\n"
        "\n"
        "A link is a graph edge whose two ends are both documents (resolved\n"
        "imports, references, embeds, links_to ...; never containment).\n"
        "source_name keeps links with an end in that source; with other_source\n"
        "too, links between the two in either direction. document (a path\n"
        "describe_document accepts, naming one document) keeps the links\n"
        'touching it, with direction "in" (links to it) or "out" (from it);\n'
        "this pages a document's backlinks. edge_types and cross_source_only\n"
        "narrow it. Returns a summary per (from_source,\n"
        "to_source, edge_type) and one row per linked document pair, paged with\n"
        "limit (at most 500) and offset."
    ),
    "list_documents": (
        "List the indexed documents, not search them.\n"
        "\n"
        'Filters: source_name (one source), extensions (["pdf", ".md"]),\n'
        "path_contains (a case-insensitive substring of the relative path),\n"
        "path_prefix (one folder or file of source_name, exact, as\n"
        "browse_source lists it) and exclude_documents (names, paths or ids to\n"
        "leave out; a name matching nothing in scope is refused). as_of lists\n"
        "what was held on that date.\n"
        'order is "path" (by source, then path) or "recent" (last indexed\n'
        "first). Pages with limit (at most 500) and offset, and returns the\n"
        "total with has_more. Each document's id is its graph node id, so\n"
        "get_graph_neighbors, explain_node and get_file_summary (with its path)\n"
        "follow on. Artifact records are not listed (use list_artifact_records). With\n"
        "security.acl_enforced on, only documents the principal may read."
    ),
    "list_fleet": (
        "List the knowledge bases you administer in this fleet and its capacity.\n"
        "\n"
        "``capacity.free`` is how many more knowledge bases can be created now\n"
        "without the operator provisioning anything. ``knowledge_bases`` gives\n"
        "each one's name, address, admins and size against its ceiling; the\n"
        "region's operator also sees unclaimed slots and each knowledge base's\n"
        "last thirty days of usage. ``requests`` are capacity requests and\n"
        "their answers. FLEET_NOT_ENABLED means this region stands alone."
    ),
    "list_gaps": (
        "List questions this knowledge base could not answer, one gap per\n"
        "question however it was worded, with demand, cause, status and owner.\n"
        "status filters (default: open, assigned, fix_applied); sort is demand,\n"
        "recent or oldest. enabled is false, with a reason, when it is off."
    ),
    "list_jobs": "List recent background jobs, with active jobs first.",
    "list_knowledge_bases": (
        "This region's knowledge bases: size, freshness, kind, expiry.\n"
        "\n"
        "``overview`` (Admin): totals, activity; ``access``: who can open each;\n"
        "``composition_v1``: include saved compositions and active task KBs."
    ),
    "list_models": (
        "List the models this region offers, by kind, and the default of each.\n"
        "\n"
        "``chat`` are the answering models and ``decisions`` the judgement\n"
        "models: pass an ``id`` as ``model`` / ``decision_model`` to\n"
        "ask_knowledge_base to answer with it (``selectable`` false means the\n"
        "region answers with its defaults only). ``embeddings`` are the models\n"
        "the region can index with; ``embedding.active`` is the one in force\n"
        "and ``embedding.state`` whether the index is in its space (``ready``)\n"
        "or still being re-embedded (``reindex_pending``). ``available`` false\n"
        "means the operator listed a model this process holds no credential\n"
        "for."
    ),
    "list_pilot_boards": "List private authorized boards.",
    "list_pilot_task_history": "List retained runs in a live task generation.",
    "list_pipeline_documents": (
        "List a pipeline's documents with when each was read, changed and is next "
        "checked.\n"
        "\n"
        "Each document has ``last_read_at``, ``last_changed_at``,\n"
        '``next_check_at`` (web pages; ``next_check`` says "on change" or "next\n'
        'beat" for files), ``interval_seconds``, ``server_said`` (200, 304, or the\n'
        "HTTP error), ``validator`` and its quality: ``status`` and ``flags``\n"
        "with reasons. ``state`` filters: all, due_soon (next hour), changed_week,\n"
        "attention, unreadable, stale, little_text; ``totals`` counts each.\n"
        "``path`` (a path, URL or id) returns one document instead, with the\n"
        "recent runs that could not read it."
    ),
    "list_quality_issues": (
        "List the files that need cleaning up, each with its state and the reason.\n"
        "\n"
        'Every file is ok, warning or error. Each issue carries "flags", one per\n'
        'problem, with "code", "severity" and "reason": unreadable (the last\n'
        "sync could not read it and the index holds nothing for it: error),\n"
        "stale (its last read failed, so the text served is older: warning),\n"
        "script_shell (its server sent only a JavaScript shell), no_text and\n"
        "little_text (it extracted no text, or almost none), sensitive (the\n"
        "content guard masked or held values). Errors come first.\n"
        'Filter by source_name, severity ("warning" or "error") or one code;\n'
        '"totals" counts every file by state and by code. A URL removed with\n'
        "edit_source_urls or a document archived is no longer listed. One\n"
        "file's own flags are in describe_document's document.quality."
    ),
    "list_sensitive_findings": (
        "Documents the guard flagged: detectors, lines, outcome (masked, held,\n"
        "blocked, kept under the GTM exception), never the values. status: open,\n"
        "released, dismissed, erased or all."
    ),
    "list_snapshots": "Return every snapshot this region holds, saying which are sealed.",
    "list_sources": "List sources with optional filters and pagination.",
    "list_sync_pipelines": (
        "List every source's sync pipeline: how and when it syncs, and how it went.\n"
        "\n"
        "One pipeline per source, made when the source was added. Each row has\n"
        "``state`` (scheduled, paused, manual or deleted), ``schedule`` in words,\n"
        "``last_run`` (status, times, counts, ``trace_id``), ``running`` and\n"
        "``queued``, ``next_run``, ``due_next_hour`` (web pages), ``health``\n"
        "(percent readable), ``quality`` (files ok / warning / error) and\n"
        "``pacing`` (a site's crawl delay from robots.txt, or how many pages are\n"
        "fetched at once). Change one with configure_sync_pipeline."
    ),
    "list_tuning_bundles": (
        "Configuration bundles this region has produced, and which one is live."
    ),
    "list_tuning_trials": (
        "Every trial in an experiment: the point, its score, its stage, and its rationale."
    ),
    "list_usage_sessions": (
        "The sessions behind the usage totals (Admin only), newest first.\n"
        "\n"
        "Filter by ``person`` (as get_usage's people name them), ``organization``\n"
        "(a tenant id from get_usage's by_organization; \"\" for the region's own\n"
        "indexing and shared credentials) or ``model``. ``days`` is the window;\n"
        "``retention`` says how many days the interaction ledger keeps. A\n"
        "session is a conversation, or ``trace:<id>`` for a call outside one;\n"
        "get_usage_session lists its calls.\n"
        "``calls`` is ``questions`` (default: what the totals count), ``actions``\n"
        "(writes: sources, syncs, settings, a job a tool started), ``jobs``\n"
        "(every row a job touched) or ``all`` (polls and admin reads included).\n"
        "``modality`` is a surface (ui, api, mcp, cli, a2a, internal, harness,\n"
        "gtm, indexing); ``operation`` a wildcard over the route or tool;\n"
        "``client`` a client id or API key name; ``token`` a token id; ``kind``\n"
        "what a call counted as (question, search, action, read, poll,\n"
        "admin_read, internal); ``job`` a job id. While ``truncated`` is true,\n"
        "pass ``next_cursor`` as ``before`` for the next page.\n"
        "``match`` is a wildcard search over each call's question, answer,\n"
        "operation and session (``*`` any characters, ``?`` one, case ignored).\n"
        "TRACES_NOT_KEPT means the region keeps no interaction ledger."
    ),
    "list_verifications": (
        "Verified answers, the ones needing a re-check first: the question, who\n"
        "verified it, until when, and its state (verified, needs_recheck, expired).\n"
        "state filters on one of those."
    ),
    "list_watch_changes": (
        "A watched question's answer versions, newest first: the answer before\n"
        "and after, the documents added, removed and modified that triggered it,\n"
        "and whether the caller has seen it."
    ),
    "list_watch_notices": (
        "What was removed or paused under the caller's watches, newest first:\n"
        "the question and its last answer, the reason (deleted, archived,\n"
        "superseded, folder removed, access lost, restored ...), who did it,\n"
        "and whether it can be restored."
    ),
    "list_watches": (
        "The caller's watches, unread changes first: version, unread count,\n"
        "state (active or paused, with why), watchers, and when it was last\n"
        "checked and changed. state filters on active or paused."
    ),
    "agents": (
        "Agent to agent (A2A): publish this knowledge base as an agent, and the\n"
        "remote agents it may ask. action: status | publish | unpublish | tasks |\n"
        "add | remove | review | ask | reply. publish: optional name and options\n"
        "(description, tags, examples); a private one is refused. add: name, address\n"
        "(the agent's URL or card URL), options (mode live|keep_cited|sync_selected,\n"
        "key, connection). A card that fails its checks is held: review shows why,\n"
        "decision approve | reject | recheck. ask: name, question. When the agent\n"
        "needs more, agent_question holds its question: reply with question_id and\n"
        "answer. Its @key in a question asks it inside an answer."
    ),
    "live_sources": (
        "Live sources: systems (an MCP server, a search API) asked at question\n"
        "time. action: list | describe | add | test | keep | forget | settings |\n"
        "on | off. add: name, endpoint, optional key (the @key) and options\n"
        "(mode live|keep_cited|sync_selected, search_tool). test: with query,\n"
        "searches once. keep/forget: item_id from a hit. on/off: every live\n"
        "source. Search one with a leading @key on search_context or\n"
        'ask_knowledge_base; live="exclude" skips them.'
    ),
    "manage_knowledge_base": (
        "Describe or change a knowledge base made on this region.\n"
        "\n"
        "``action``: describe; removal_impact; archive (read-only); restore; remove "
        "(after a\n"
        "grace period; cancel_removal undoes it; a virtual one goes at once);\n"
        "remove_now (admin, no grace,\n"
        "``confirm`` its id); update (the other fields;\n"
        "``visibility`` everyone, owner or members); members, add_member, remove_member\n"
        "(``member``: name or email); attach_source (a packed ``source`` to ``place``: folder "
        "or addresses), confirm_source;\n"
        "access; set_access (visibility, owner, add_/remove_members at once).\n"
        "Removal requires ``acknowledge_dependents`` when compositions depend on it.\n"
        "Packs, with ``pack`` as an object: versions; check, update_pack {pack, accept_worse},\n"
        "rollback {version}, keep_note {item}, follow {updates, feed, questions} on a mounted or\n"
        "subscribed; publish {recipients, ends_at, at_end, confirm} the next version; redact\n"
        "{documents} of ``source`` from every version, everywhere.\n"
        "Serving (others may ask it), also in ``pack``: serve {sources, mode passages|answers,\n"
        "per_minute, share, ends_at, person, preview}, confirmed by a person;\n"
        "grants; change_grant and end_grant {grant}; grant_requests; served_settings\n"
        "{in_workspace_search, keep_words}, leave_served on one served to you."
    ),
    "mark_unanswered": (
        "Mark that an answer did not answer its question (give the question or\n"
        "the call's interaction_id); opens or joins its gap and returns it. undo takes\n"
        "a mark back, by the interaction_id or feedback_id it was made with."
    ),
    "mark_watch_notices_read": (
        "Mark the caller's notices read: ids, or every unread one when omitted."
    ),
    "inspect_pack": (
        "Read a pack (its digest, or content_base64) without opening it: signer, contents, cost,\n"
        "status and next step. Only a signed-in Admin can trust a signer. Also reads a serving\n"
        "invitation."
    ),
    "open_pack": (
        "Open an inspected pack, by digest, as a new knowledge base. Returns a job; meaning\n"
        "search may catch up. ``mode``: copy (yours to edit), mount (read-only) or subscribe\n"
        "(read-only, kept current from ``feed``, ``updates`` auto or manual). ``index`` pack\n"
        "keeps the pack's own model. A signed-in Admin accepts an invitation."
    ),
    "offboarding": (
        "Withdraw or restore a person's access, and limit sessions (Admin).\n"
        "\n"
        "``list``: disabled people (by an Admin or the identity provider).\n"
        "``disable`` (revokes every session, key and token) or ``enable`` a\n"
        "``person`` (sign-in address or object id).\n"
        "``sessions``: the session limits; with ``session_hours`` or\n"
        "``session_idle_minutes`` it shortens them (0 resets one)."
    ),
    "operate_pilot_board": "Apply or replay an actor-owned board operation.",
    "workspaces": (
        "The company workspace this call is served in, and (operator admin)\n"
        "the region's workspaces.\n"
        "\n"
        "``current``: the caller's workspace and its knowledge bases.\n"
        "``list`` / ``describe`` a ``workspace_id``: what each holds; a caller\n"
        "outside the pool sees only its own. ``create`` a ``workspace_id``\n"
        "(``name``, ``tenant_id`` binds one Entra tenant to it, ``home_kb``) or\n"
        "``update`` one (``status``: active or suspended); OPERATOR_REQUIRED\n"
        "otherwise. ``place`` a ``workspace_id`` (``tenant_id``) picks the\n"
        "fleet region it belongs in, filling one before the next\n"
        "(fleet.unit_capacity). Every row a workspace holds is invisible to the\n"
        "others."
    ),
    "pin_retrieval_parameters": (
        "Settle ranking parameters so no tuning batch proposes them again."
    ),
    "plan_composition": "Plan and preview an explicit composition change.",
    "plan_pilot_entity_change": (
        "Review an actor-bound, per-KB merge or split without changing the graph."
    ),
    "preview_pilot_task_promotion": "Review a private composition promotion of a live task.",
    "preview_retrieval": (
        "Try retrieval criteria and see how they differ from the configuration.\n"
        "\n"
        "Runs the given criteria and the region's configured retrieval over the\n"
        "same query, then reports both result sets and the delta (added,\n"
        "dropped, kept). Use it to test a setting against real content before\n"
        "anyone writes it into pheasant.yaml. Read-only — nothing is persisted."
    ),
    "preview_sync_run": (
        "Preview one source sync, or check addresses not added yet (``targets``).\n"
        "Each address is readable, or has a reason and a fix; nothing starts."
    ),
    "promote_artifact_candidate": (
        "Admit a reviewed proposal through the typed artifact write path."
    ),
    "promote_runtime_source_to_config": (
        "Return a deterministic YAML patch or write a source into durable config."
    ),
    "propose_canvas_changes": (
        "Submit proposed cards, assertions or edges to a board's proposal tray."
    ),
    "read_document": (
        "Read one indexed document's whole content, as the index holds it.\n"
        "\n"
        "path is spelled as describe_document takes it, and must name exactly\n"
        "one document. Returns the text (the original file when it is still\n"
        "the one indexed, otherwise the chunks reassembled in order; PDFs and\n"
        "office documents as their extracted text), how to render it (viewer,\n"
        "language), its section outline with line numbers, and, given a cited\n"
        "passage's chunk_id, the lines that passage spans (focus). as_of reads\n"
        "it as it was then (dates: list_document_versions). page, or start and end in\n"
        "seconds, reads one part, with its preview."
    ),
    "recheck_documents": (
        'Read pages that did not read again. ``when``: "now" (a sync starts)\n'
        'or "tonight" (web pages only: due at 02:00 UTC, read by the next\n'
        "scheduled sync). ``paths``: paths or URLs from get_ingest_monitor."
    ),
    "recheck_gap": (
        "Ask a gap's question again now; it closes only on a document it had\n"
        "not seen before, which is named."
    ),
    "reconcile_ingest": (
        "Reconcile submissions against what the region holds.\n"
        "\n"
        "``silent_loss`` is the number worth reading: receipts claiming an\n"
        "artifact this region does not have."
    ),
    "record_artifact": (
        "Persist a typed artifact with scope, validity and replacement history.\n"
        "\n"
        "Facts are searchable knowledge. Alias, preference and exclusion artifacts\n"
        "steer retrieval. Repeated content reinforces an existing artifact; a\n"
        "correction names supersedes. An org artifact is a proposal until a person\n"
        "confirms it; evidence is [{source, path}]. Uses ordinary deterministic indexing."
    ),
    "record_evidence": (
        "Record what came of a result: cited, selected, accepted, rejected, validated.\n"
        "\n"
        "Being served is not evidence of usefulness and not selecting something\n"
        "is not evidence against it, so reporting nothing lowers the\n"
        "evaluation's coverage rather than corrupting it. See\n"
        "`pheasant://evaluation/taxonomy` for the event types."
    ),
    "refresh_source_permissions": (
        "Re-read who may open each file of a Google Drive or SharePoint source,\n"
        "as a job (follow it with get_job or wait_for_sync). Unchanged files are\n"
        "not read again; only their sharing is rewritten. Any other source type\n"
        "is refused, since it carries no sharing."
    ),
    "register_source": (
        "Register a source: a folder/file path, or web pages by URL.\n"
        "\n"
        "Filesystem types (`document_folder`, `repository`, …) need `path`,\n"
        "which is validated against the workspace allow-list. For web pages use\n"
        '`source_type="web_collection"` with `urls=[...]` and no path; each\n'
        "URL is fetched, HTML is indexed as text, and pages are re-checked on\n"
        "their own schedule. Only public http(s) URLs are accepted here unless\n"
        "the operator enabled `security.allow_agent_private_urls`.\n"
        "Set `crawl=true` on a public web collection to discover linked pages\n"
        "and sitemaps on the seed domains and their subdomains on each sync.\n"
        "\n"
        "Set ``taxonomy`` for structured documentation (books, procedures,\n"
        "legal documents): each artifact's outline — Chapter / Article /\n"
        "Section / § / 1.2.3 / (a) — is then extracted on every sync, chunks\n"
        "are cut and labelled per section, and `heading` graph nodes are\n"
        "emitted. Off by default.\n"
        "\n"
        "``connection`` names a connected account (``list_connections``) the\n"
        "source reads with, such as an API token for an ``api`` source. To add a\n"
        "repository or Drive by URL, ``add_source`` is simpler."
    ),
    "reinstate_documents": (
        "Let archived documents back into the index.\n"
        "\n"
        "documents names archived documents as list_archived_documents lists\n"
        'them (id, "<source>/<path>", path or a unique tail). Each one\'s source\n'
        "then runs an incremental sync, which reads the file again and rebuilds\n"
        'its chunks, embeddings and graph nodes; "sources" reports the sync (a\n'
        "job id, or the queued task where an indexer does the work). An upload\n"
        "that was removed is refused: its bytes were deleted. folders lets back\n"
        'everything archived beneath each "<source>/<path>" (removed uploads\n'
        "are skipped)."
    ),
    "reject_artifact_candidate": (
        "Reject an artifact proposal permanently; formation will not suggest it again."
    ),
    "remove_connection": (
        "Remove a connection. Refused while a source reads with it, unless\n"
        "``force`` (those sources then stop syncing until it is reconnected)."
    ),
    "remove_source": "Remove a source and its indexed state.",
    "replay_composition_history": (
        "Reconstruct retained output without executing a historical search."
    ),
    "request_capacity": (
        "Ask the region's operator for more capacity (Admin only).\n"
        "\n"
        '``kind`` is "slots" (``quantity`` more knowledge bases) or "storage"\n'
        "(``quantity`` more gigabytes for this one). This files a request the\n"
        "operator answers; nothing is provisioned by calling it. Say why in\n"
        "``reason``. Follow it in list_fleet."
    ),
    "research_knowledge_base": (
        "Deep research: a thorough, sectioned answer the region researches first.\n"
        "\n"
        'The same answer as ask_knowledge_base(depth="long") or a question\n'
        "starting with @detailed / @deep: the region searches each aspect a\n"
        "complete answer must cover, follows up on what the evidence names, and\n"
        "writes section by section with [n] citations. It stops when the evidence\n"
        "is sufficient or a follow-up finds nothing new, and says which.\n"
        "\n"
        "Each deep answer has a spend limit an operator sets (default 5 in the\n"
        "catalog's currency; get_region_controls shows it): research wraps up at\n"
        "95% of it. A server runs a few at once (default 2); past that this call\n"
        "is refused with DEEP_RESEARCH_BUSY, which is retryable.\n"
        "\n"
        "By default it returns a job at once: call wait_for_job(job_id) (or\n"
        'get_job) until status is "succeeded" or "failed" (a few minutes). The\n'
        "result is {answer, answer_mode, citations [{index, source, path,\n"
        "section}], steps (the research trail), research {mode, spend {limit,\n"
        "spent, enforced}}, route, models, error}. wait=true blocks and returns\n"
        "that result, for clients without a short tool timeout. source_names\n"
        "keeps every search inside those sources; history and session are as for\n"
        "ask_knowledge_base."
    ),
    "resolve_capacity_request": (
        "Record the operator's answer to a capacity request: ``status`` is\n"
        "approved, declined or fulfilled. Only the region's operator may; it\n"
        "records a decision and provisions nothing."
    ),
    "resolve_finding": (
        "Decide a flagged document: release (index a held one, masked),\n"
        "dismiss, or erase (remove it and keep it out of every sync). Audited."
    ),
    "revoke_access": (
        "Remove a person's access. Their sessions, personal keys and connected\n"
        "clients stop working within seconds. You can remove only grants of a\n"
        "role you could have granted."
    ),
    "rollback_tuning_bundle": (
        "Roll the retrieval overlay back to the configured base, or to an earlier bundle."
    ),
    "run_previewed_sync": (
        "Start a previewed sync; follow list_activity and stop with cancel_sync."
    ),
    "run_readiness_check": (
        "Probe this region and return the go/no-go verdict per gate set.\n"
        "\n"
        "Performs real work: submits documents to a scratch source it owns,\n"
        "indexes them, seals snapshots and runs searches. It never writes to a\n"
        "configured source and never writes memory."
    ),
    "save_artifact": (
        "Keep a report, a set of files or a whole conversation as an artifact.\n"
        "\n"
        "markdown is the report's text (raw HTML in it is not rendered); files\n"
        "are [{name, language, content}] -- an .html file is shown running, in\n"
        'a sandbox that cannot reach the network. kind is "report", "files" or\n'
        '"thread"; for a thread pass turns: [{question, answer: <the\n'
        "ask_knowledge_base result>}], oldest first, and every turn keeps its\n"
        "trace and citations. session files it under that conversation.\n"
        "Composed answers are kept only if you save them, or ask with\n"
        "save=true, unless the region auto-saves (get_artifact_settings).\n"
        "visual keeps a diagram create_visual returned (pass its citations too),\n"
        "drawn in the artifact's report.html; the artifact view's \"Save\" does this."
    ),
    "save_retrieval_baseline": (
        "Keep the complete configured base as a named, immutable tuning bundle.\n"
        "\n"
        "Re-enable it later with apply_tuning_bundle even after the mounted\n"
        "configuration changes or the originating job history is deleted."
    ),
    "scan_for_sensitive_content": (
        "Record findings in documents indexed before the guard was on. Changes\n"
        "nothing; a full sync masks them. Pages by next_offset."
    ),
    "scan_source": "Estimate what a source would index, without indexing anything.",
    "seal_snapshot": (
        "Seal the current state as a run's reference snapshot.\n"
        "\n"
        "Idempotent over an unchanged region: the id is a digest of the state.\n"
        "Pin a search to the returned `snapshot_id` and this region will answer\n"
        "from that state or refuse — it does not hold older corpus versions, so\n"
        "the guarantee is that two runs naming one snapshot cannot silently have\n"
        "seen different corpora."
    ),
    "search_builder_concepts": "Find authorized files by metadata or indexed full text.",
    "search_composition": (
        "Search an authorized composition or draft expression using indexed retrieval."
    ),
    "search_context": (
        "Search indexed context and return compact results with provenance.\n"
        "\n"
        "Fuses text, vector and graph results without generating an answer.\n"
        "For answers use ask_knowledge_base. Use describe_retrieval for defaults\n"
        "and preview_retrieval to compare overrides.\n"
        "\n"
        "expand accepts true (1 hop, 8 neighbours), depth 1-3 or a graph\n"
        'spec {"depth":2,"max_neighbors":12,"edge_types":["imports","calls"]}.\n'
        "Up to 25 hits get a graph with neighbour IDs, labels and connecting\n"
        "edges. Structural and ordering edges are skipped unless requested.\n"
        "include_chunks and include_graph_neighbors are legacy no-ops.\n"
        "place says where a hit is (get_image still=).\n"
        "include_sponsors keeps adverts.\n"
        "\n"
        "principal/principal_groups apply when ACLs are enforced. session is\n"
        "a caller-supplied memory key, never an authentication credential.\n"
        "section matches taxonomy breadcrumbs including nested sections.\n"
        "path_prefix selects a file or folder within source_name. source_names\n"
        "adds to source_name. source_types/exclude_source_types filter by kind\n"
        "(see provenance.source_type). exclude_sources, node_types and min_score\n"
        "further restrict retrieval.\n"
        "\n"
        "artifact_policy controls how this region's typed records take part: one of\n"
        '"auto" (default), "off", "only", "prefer", or an object such as\n'
        '{"scopes": ["user"], "subject": "deploy", "as_of": "2026-01-01T00:00:00Z"}.\n'
        "Records a later record corrected are excluded by default; pass an\n"
        "as_of instant to ask what was believed at that time. Results that came\n"
        'from a record carry a "memory" block naming the record and its scope.\n'
        'artifacts does the same for saved artifacts, "include" (default),\n'
        '"exclude" or "only" (true/false: include/exclude), and live for live\n'
        "sources (a leading @<key> asks one). web also asks the web: true, or\n"
        '"low"/"medium"/"high"; the "web" block says what was read or why not.\n'
        "\n"
        "snapshot_id pins this search to a sealed snapshot: answered from that\n"
        "state or refused with SNAPSHOT_DRIFTED naming the sections that moved,\n"
        "so two runs naming one snapshot cannot silently see different corpora.\n"
        "\n"
        "as_of (a date, or an ISO time) searches the past: documents, records\n"
        "and, with Exa, the web as they stood then, never later text. Leave it\n"
        'out for the latest. The "as_of" block says from when history is\n'
        "complete; graph and live sources have no past and are left out."
    ),
    "search_context_batch": (
        "Search for many queries in one call and return one merged context.\n"
        "\n"
        "Use this instead of calling search_context repeatedly when you need\n"
        "context for several sub-questions, facets or identifiers at once. Up\n"
        "to 25 queries, and at most 1000 hits in total (queries x max_results).\n"
        "Every other argument means what it means on search_context and applies\n"
        "to every query.\n"
        "\n"
        "results is the merged context: each passage once, ordered by rank\n"
        "across queries -- every query's best hit, then every query's second --\n"
        'so truncating it keeps coverage of every query. Each hit\'s "batch"\n'
        "block lists the query indexes that found it. searches holds each\n"
        "query's own result set unless per_query is false; counts.overlap is\n"
        "how many hits a query shared with an earlier one.\n"
        "\n"
        "expand means what it means on search_context and is applied once, to\n"
        "the merged results; the per-query result sets under searches are not\n"
        "expanded."
    ),
    "search_pilot_task": "Search the task's frozen eligible document revisions.",
    "select_embedding_model": (
        "Switch the embedding model the whole region indexes and searches with\n"
        "(application Admin only).\n"
        "\n"
        "``embedding`` is an id from list_models. Every chunk already indexed is\n"
        "re-embedded with the new model (no source is re-read), which on a large\n"
        "knowledge base takes a while and costs one embedding call per chunk;\n"
        "until ``embedding.state`` reads ``ready`` in list_models, semantic\n"
        "search is partial and answers lean on the text and graph arms."
    ),
    "set_default_models": (
        "Choose the region's default answering (``chat``) and judgement\n"
        "(``decision``) models by list_models id (Admin only). Pass\n"
        '``"deployment"`` to return a kind to the deployment\'s own default; omit\n'
        "a kind to leave it. Every replica answers with the new default from its\n"
        "next question. Returns list_models."
    ),
    "set_guard_policy": (
        "Read (no changes) or set the sensitive content guard (Admin). changes:\n"
        "enabled, actions ({secrets|identifiers|contact|personal|custom:\n"
        "mask|hold|block|allow}; secrets and identifiers never allow),\n"
        "custom_patterns ([regex]), disabled (detector names),\n"
        "business_contact_exception (GTM, workspace only), scope. Audited."
    ),
    "set_model_prices": (
        "Set or clear model prices at runtime (operator admin only).\n"
        "\n"
        '``prices`` maps a catalog id (from get_model_prices) to ``{"input": ...,\n'
        '"output": ..., "cached_input": ...}`` per million tokens in the\n'
        "catalog's currency (the fields you omit keep the catalog's), or to\n"
        "null to go back to the catalog's price. A price applies to calls made\n"
        "after it is set: what was already spent keeps the price it was charged\n"
        "at, in the spend limit and every report. Returns get_model_prices."
    ),
    "set_region_controls": (
        "Suspend or restore access, or set the spend limits (operator admin only).\n"
        "\n"
        "``suspended`` true cuts access for everyone but an operator admin at\n"
        "once (within seconds on every replica); false restores it. ``reason``\n"
        "is shown to everyone refused. ``monthly_spend_limit`` is the month's\n"
        'limit in the catalog\'s currency (0 or more), or "default" for the\n'
        "deployment's. ``deep_answer_spend_limit`` is what one deep-research\n"
        'answer may spend (0 or more, or "default"); research wraps up at 95% of\n'
        "it. ``max_concurrent_deep_answers`` is how many deep answers one api\n"
        'process runs at once (0 for no separate cap, or "default"); past it a\n'
        "caller gets DEEP_RESEARCH_BUSY, retryable. ``max_concurrent_answers`` is\n"
        "how many answers of any kind one api process runs at once (1 to 256, or\n"
        '"default"); past it a question waits briefly for a slot, then gets\n'
        "ASSISTANT_BUSY, retryable. Only an operator admin (an\n"
        "Admin the deployment pinned, or the shared token) may call it:\n"
        "OPERATOR_REQUIRED otherwise. Returns get_region_controls."
    ),
    "set_source_owner": (
        "Hand a source to someone by sign-in name or email (owner null clears\n"
        "it). The person who adds a source owns it; the current owner or an Admin\n"
        "may hand it on. describe_source shows the owner."
    ),
    "start_evaluation": (
        "Start a knowledge-effectiveness batch; returns a job id, not a report.\n"
        "\n"
        "Minutes of work, so it runs in the background. Poll\n"
        "`get_evaluation_status` — progress lives in `/state`, so it survives a\n"
        "restart and is readable from any process."
    ),
    "start_retrieval_tuning": (
        "Find which step of retrieval is failing; returns a job id, not a report.\n"
        "\n"
        "`diagnose_only=true` attributes every miss to the stage that lost it\n"
        "and proposes nothing — the right first call, because it can tell you\n"
        "the failures are somewhere no retrieval parameter reaches. `apply` lets\n"
        "a gated winner change the fleet's ranking; off by default."
    ),
    "start_service_sign_in": (
        "Begin a browser sign-in to a service (Google Drive).\n"
        "\n"
        "Returns ``authorize_url``: give it to the person to open. After they\n"
        "allow access, the connection named ``name`` appears in\n"
        "``list_connections``. ``client_id``/``client_secret`` are a Google OAuth\n"
        "client, needed only when the region has none configured."
    ),
    "start_source_export": (
        "Export a source (or one folder of it, path_prefix) as ONE file, in the\n"
        "background, and return its job at once.\n"
        "\n"
        "Idempotent: asking again for the same export over unchanged content\n"
        "returns the job already running, or the finished job and its file\n"
        '(reused: "running" or "ready"). Follow it with wait_for_job; when it has\n'
        "succeeded, result.files lists the file(s) and result.download is the\n"
        "HTTP path that serves them (GET {download}?part=0). The job shows in the\n"
        "UI's jobs tray too. To read the documents inline instead, use\n"
        "export_source, which pages by size."
    ),
    "start_sync_source": "Start a source sync and return immediately with a progress job id.",
    "stewardship": (
        'Who added, keeps and answers for documents. action "document"\n'
        "(source_name, path): who added it and how, who last synced it, its owner\n"
        "and link where it came from (Drive, SharePoint, a web page), and its\n"
        'contributions. "source": the same for a whole source, with its stewards.\n'
        '"suggestions": stewards suggested from origin owners (status suggested,\n'
        'confirmed or dismissed). "confirm" / "dismiss" (suggestion_id): the\n'
        "source's owner or an Admin decides. A steward grants no access."
    ),
    "submit_documents": (
        "Persist documents with an idempotency key and one receipt per item.\n"
        "\n"
        'Each entry is ``{"relative_path", "text", "idempotency_key"?,\n'
        '"metadata"?}``. Re-submitting under a key this region has already seen\n'
        "folds onto the receipt it wrote rather than making a second copy.\n"
        "\n"
        'Set content_encoding="base64" to submit original PDF or other binary file bytes\n'
        'in each entry\'s text field. The default "utf-8" retains text submissions.\n'
        "HTTP MCP requests default to a 64 MiB whole-body limit, configurable with\n"
        "server.mcp.max_request_body_size_mb. Account for base64 and JSON overhead;\n"
        "clients and proxies may impose smaller limits. Multipart /sources/upload\n"
        "does not preserve this tool's receipts or idempotency keys.\n"
        "\n"
        "Acceptance is not searchability: sync the source, then call\n"
        "`acknowledge_ingest`."
    ),
    "summarize_builder_file": "Summarize one currently authorized indexed document.",
    "sync_all": "Sync all enabled configured sources.",
    "sync_source": (
        "Sync one configured source.\n"
        "\n"
        "A source that would exceed its configured size limits returns\n"
        '``status: "limit_exceeded"`` and indexes nothing — call\n'
        "``scan_source`` first to see the shape, then either narrow it with\n"
        "``max_depth`` or re-run with ``full_scan=True``."
    ),
    "synthesize_artifacts": "Explicitly synthesize a redundant artifact cluster when configured.",
    "test_connection": "Ask a connection's service again whether it still accepts it.",
    "test_telemetry_destination": (
        "Send one test span to a telemetry destination and say what happened\n"
        "(operator admin only: OPERATOR_REQUIRED otherwise).\n"
        "\n"
        "``destination`` is ``prometheus``, ``stdout``, ``otlp`` or\n"
        "``azure_monitor``. ``outcome`` is ``sent``, ``not_configured``,\n"
        "``refused``, ``unreachable`` or ``unavailable``, with ``message``;\n"
        "``trace_id`` names the span, and for a collector ``query`` is the KQL\n"
        "that finds it in Application Insights a few minutes later."
    ),
    "undo_composition": "Restore an actor-owned operation's prior expressions.",
    "undo_pilot_entity_change": (
        "Undo your latest per-KB overlay change, preserving native mention IDs."
    ),
    "unwatch": (
        "Stop watching. watch_id is the watch's (= the artifact's) id, or \"all\"\n"
        "for every watch of the caller's. Only the caller's watch ends: the\n"
        "artifact, its versions and everyone else's watches stay. A second call\n"
        'answers status "not watching", never an error.'
    ),
    "update_gap": (
        "Work a gap. action: assign (owner), add_source (target), write_record\n"
        "(text), accept_alias (candidate_id), fix_applied (note), reject (reason)\n"
        "or reopen. No action closes a gap; a re-ask that finds a new document\n"
        "does."
    ),
    "update_watch": (
        'Pause (state "paused") or resume (state "active") one of the caller\'s\n'
        "watches, or mark its changes seen (seen true). A watch paused because\n"
        "its artifact was archived resumes when the artifact is restored."
    ),
    "verify_answer": (
        "Vouch for a watched question's current answer for days (30, 90 or\n"
        "180, or null: until its evidence changes). When a document it rests on\n"
        'changes it becomes "needs re-check" and the verifier is told; past its\n'
        'days it reads "expired". remove true withdraws it. A verification never\n'
        "decides who may read the answer. ask_knowledge_base returns it as\n"
        "verification when the same question is asked."
    ),
    "view_artifact": (
        "The artifact (or one file) as a self-contained, pheasant-styled HTML page.\n"
        "\n"
        "Without file: the whole artifact as one report. With file: that file,\n"
        'mode "code" (its source, highlighted) or "preview" (an .html file\n'
        'running, .md rendered, .svg as a picture). theme is "light" or "dark",\n'
        "or omitted to follow the reader's system. Returns {html, filename}.\n"
        "The page fetches nothing and may run only its own inline scripts."
    ),
    "wait_for_job": (
        "Wait for a background job (an export, upload, sync or composition) to\n"
        "finish, for at most timeout_seconds (55 at most per call).\n"
        "\n"
        "Returns the job when it is done, or as it stands with timed_out true:\n"
        "call again with the same job_id to keep waiting. progress has its\n"
        "phase, current and total; result holds what it produced."
    ),
    "wait_for_sync": (
        "Wait (up to 55 s) for a source's sync to finish, then say how it went.\n"
        "``until``: words (does not wait for embeddings), meaning or links.\n"
        "\n"
        "Call after register_source, edit_source_urls, submit_documents +\n"
        "sync_source, or sync_source: on a fleet those only publish the sync,\n"
        "and a job can read ``succeeded`` before anything is indexed. Pass\n"
        "``since`` -- the source's ``last_indexed_at`` from describe_source\n"
        "before the write, or the time you made it -- so a sync that finished\n"
        "earlier does not count.\n"
        "\n"
        "``state`` is ``finished``, ``running`` or ``queued`` (call again while\n"
        "``timed_out`` is true), or ``not_started`` (start one with\n"
        "sync_source). When finished, compare ``documents`` with what you added:\n"
        "``health.percent`` is the share of the source that reads (status\n"
        "``degraded`` only when at most half does), and ``last_sync.unreadable``\n"
        "names what could not be read, with the error."
    ),
    "wait_for_visible": (
        "Wait (up to 55 s) until one write is searchable.\n"
        "``until`` waits for its words, meaning or links.\n"
        "\n"
        "Pass the complete ``visibility.token`` from the write. Retry while\n"
        "``timed_out``. Only a searchable token can be used as search_context's\n"
        "``visible_after``. Removal ends with ``state=removed`` and ``visible=false``.\n"
        "Check for failed or superseded operations before continuing."
    ),
    "watch_question": (
        "Watch a question, so its answer is checked again after each sync.\n"
        "\n"
        "Give question to watch a question: it is answered once and kept as a\n"
        '"question" artifact, and anyone who watches the same words (case and\n'
        "spacing aside) joins that artifact rather than making another. After a\n"
        "sync of the sources its answer drew on, its evidence is looked up again;\n"
        "only when a document it rests on changed is it asked again, and a new\n"
        "answer becomes a new version (list_watch_changes). Or give artifact_id\n"
        "to watch any saved artifact: it is not re-checked unless it is a\n"
        "question, but you are told (list_watch_notices) before it is deleted,\n"
        "archived or retired. sources limits the re-check; empty means the\n"
        "sources its answer cited. Returns the watch, with created_question and\n"
        "already_watching."
    ),
}
TOOLS.update(PRIVATE_TOOLS)

RESOURCES: dict[str, str] = {
    "artifact_records_resource": (
        "The region's current typed artifact knowledge, visible to this caller."
    ),
    "evaluation_taxonomy_resource": (
        "Return the evidence taxonomy as JSON: what each event type licenses."
    ),
    "graph_resource": "Return the current graph snapshot as JSON.",
    "graph_slice_resource": "Return a small graph slice rooted at one node as JSON.",
    "knowledge_bases_resource": "Return registered knowledge bases as JSON.",
    "media_resource": "An indexed image's bytes (the same read `get_image` performs).",
    "node_resource": "Return an explanation for one graph node as JSON.",
    "source_history_resource": "Return lifecycle history for one source as JSON.",
    "source_manifest_resource": "Return the manifest for one source as JSON.",
    "source_repo_map_resource": "Return a repository map resource for one source as JSON.",
    "sources_resource": "Return configured source status for a knowledge base as JSON.",
    "sync_history_resource": "Return lifecycle history for a knowledge base as JSON.",
}

PROMPTS: dict[str, str] = {
    "use_pheasant_for_coding_task": "Guide an agent through a pheasant-backed coding workflow.",
    "use_pheasant_for_document_research": (
        "Guide an agent through provenance-first document research."
    ),
    "use_pheasant_for_raw_retrieval": (
        "Guide an agent that judges retrieved evidence itself, with no region answerer."
    ),
}

FACADE_SUMMARIES: dict[str, str] = {
    "acknowledge_ingest": "Cross the index barrier for receipts whose artifacts now exist.",
    "add_source": "",
    "apply_tuning_bundle": "Make a bundle the fleet's live retrieval overlay.",
    "archive_documents": "",
    "artifact_settings": "",
    "artifacts_lifecycle": (
        "``delete`` / ``archive`` / ``restore`` the artifacts a selection names."
    ),
    "ask_knowledge_base": (
        "Answer a question from the knowledge base, with citations and graph facts."
    ),
    "assess_evidence": (
        "Judge your own evidence for a question (`services.assistant.assess_evidence`)."
    ),
    "browse_source": "",
    "cancel_retrieval_tuning": (
        "Ask the running tuning batch to stand down at its next checkpoint."
    ),
    "cancel_sync": "",
    "compose_artifact": "",
    "configure_answer_reuse": "",
    "configure_model_routing": "",
    "configure_sync_defaults": "",
    "configure_sync_pipeline": "",
    "configure_web_research": "",
    "configure_web_search": "",
    "get_exa_spend": "",
    "list_exa_calls": "",
    "add_past_pages": "",
    "list_document_versions": "",
    "link_exa_webset": "",
    "preview_exa_webset": "",
    "connect_organization": "",
    "connect_service": "",
    "create_knowledge_base": "",
    "create_visual": (
        "A grounded diagram of named passages or of a request (`services.assistant.visualize`)."
    ),
    "delete_artifact": "",
    "delete_sync_pipeline": "",
    "describe_document": "",
    "describe_gap": "",
    "describe_knowledge_base": "",
    "describe_retrieval": (
        "What this region's retrieval is configured to do, and what is tunable."
    ),
    "describe_source": "",
    "describe_sync_pipeline": "",
    "disable_source": "",
    "disconnect_organization": "",
    "edit_source_urls": "",
    "explain_node": "What a node is. Adapter for `services.graph.explain_node`.",
    "explain_retrieval_measures": (
        "What every tuning measure means, and — more usefully — what it does not."
    ),
    "export_artifact": "",
    "export_knowledge_base_pack": "",
    "export_source": "",
    "export_usage": "",
    "export_usage_traces": "",
    "get_artifact": "",
    "get_entity": "",
    "get_evaluation_report": (
        "The most recent evidence-bearing effectiveness report, or a named one."
    ),
    "get_evaluation_status": "How far a batch has got, and whether anything is running at all.",
    "get_evaluation_taxonomy": (
        "Every evidence event type, its polarity and strength, and what it licenses."
    ),
    "get_file_summary": "One indexed file: its artifact row, ordered summary, and content.",
    "get_graph_neighbors": "Neighbouring nodes, breadth-first.",
    "get_graph_slice": "A bounded sub-graph around a node.",
    "get_guard_policy": "",
    "get_image": "An indexed image: its metadata, and its bytes base64-encoded as ``data``.",
    "get_index_queue": "Outstanding index tasks, each with its pre-claim state.",
    "get_indexing_timings": "Time from change detection to sync end: p50/p95/p99 per stage.",
    "get_ingest_monitor": "",
    "get_ingest_status": "Receipts: accepted, indexed, rejected or failed, per submitted item.",
    "get_job": "Return current progress and the terminal result for one tool job.",
    "get_model_prices": "",
    "get_model_routing": "",
    "get_readiness_contract": "What this build supports, with a digest a harness can pin.",
    "get_region_controls": "",
    "get_region_status": "",
    "region_upkeep": "",
    "get_relevant_files": "Files most relevant to a described task.",
    "get_repo_map": "Every indexed path in one source. Adapter for `services.graph.repo_map`.",
    "get_retrieval_diagnosis": "Where retrieval is losing documents, by pipeline stage.",
    "get_retrieval_health": "How the pipeline is behaving on live traffic, between batches.",
    "get_retrieval_lineage": "Every configuration this region has served, newest first.",
    "get_retrieval_parameters": (
        "What this region ranks with, where it came from, and what is tunable."
    ),
    "get_retrieval_tuning_status": (
        "How far a tuning batch has got: phase, units done, attempts, status."
    ),
    "get_snapshot": "One snapshot's manifest, and whether the region still stands there.",
    "get_source_manifest": "",
    "get_sync_history": "",
    "get_sync_status": "",
    "get_telemetry_status": "",
    "get_tuning_objective": (
        'What "better" means here, and what optimizing it accepts getting worse.'
    ),
    "get_usage": "",
    "get_usage_session": "",
    "grant_access": "",
    "list_access": "",
    "list_activity": "",
    "list_archived_documents": "",
    "list_artifacts": "",
    "list_audit_events": "",
    "list_conflicts": "",
    "list_connections": "",
    "list_document_links": "",
    "list_documents": "",
    "list_fleet": "",
    "list_gaps": "",
    "list_jobs": "List recent tool jobs, with active indexing jobs first.",
    "list_knowledge_bases": "",
    "list_memory_candidates": (
        "List memory the region has *proposed* but nothing has admitted yet."
    ),
    "list_models": "",
    "list_pipeline_documents": "",
    "list_quality_issues": "",
    "list_sensitive_findings": "",
    "list_snapshots": "Every snapshot this region holds, saying which are sealed.",
    "list_sources": "",
    "list_sync_pipelines": "",
    "list_tuning_bundles": "Configuration bundles this region has produced, and which is live.",
    "list_tuning_trials": (
        "Every trial in an experiment: point, score, stage, and why it was tried."
    ),
    "list_usage_sessions": "",
    "list_verifications": "",
    "list_watch_changes": "",
    "list_watch_notices": "",
    "list_watches": "",
    "agents": "",
    "live_sources": "",
    "manage_knowledge_base": "",
    "mark_unanswered": "",
    "mark_watch_notices_read": "",
    "memory_consolidate": "Run one memory-consolidation pass now (Step 33.2).",
    "memory_list": "This region's memory records, newest last.",
    "memory_synthesize": "Run one LLM-merge pass now (Phase 4). Off by default and never",
    "memory_write": "Append one memory record and (by default) index it immediately.",
    "inspect_pack": "",
    "open_pack": "",
    "offboarding": "",
    "workspaces": "",
    "pin_retrieval_parameters": "Settle parameters so no tuning batch proposes them again.",
    "preview_retrieval": "Run retrieval criteria and report how they differ from the config.",
    "promote_memory_candidate": "Admit one proposal, making it an ordinary memory record.",
    "promote_runtime_source_to_config": "",
    "read_document": "",
    "recheck_documents": "",
    "recheck_gap": "",
    "reconcile_ingest": "Submitted against held, with the silent-loss count named.",
    "record_evidence": "Record what actually came of a result this region returned.",
    "refresh_source_permissions": "",
    "register_source": "",
    "reinstate_documents": "",
    "reject_memory_candidate": "Decline one proposal, permanently.",
    "remove_connection": "",
    "remove_source": "",
    "request_capacity": "",
    "research_knowledge_base": "",
    "resolve_capacity_request": "",
    "resolve_conflict": "",
    "resolve_finding": "",
    "revoke_access": "",
    "rollback_tuning_bundle": "Stand the active overlay down, to the base or an earlier bundle.",
    "run_readiness_check": "Probe this region and return the go/no-go verdict.",
    "save_artifact": "",
    "scan_for_sensitive_content": "",
    "scan_source": "Estimate what a source would index, without indexing anything.",
    "seal_snapshot": "Seal the current state as the reference snapshot for a run.",
    "search_context": "Retrieve passages for a query.",
    "search_context_batch": "Retrieve passages for many queries in one call.",
    "select_embedding_model": "",
    "set_default_models": "",
    "set_guard_policy": "",
    "set_model_prices": "",
    "set_region_controls": "",
    "set_source_owner": "",
    "default_knowledge_base": "",
    "set_visibility": "",
    "start_evaluation": "Start an effectiveness batch and return immediately with its run id.",
    "start_retrieval_tuning": (
        "Start a retrieval tuning batch and return immediately with its id."
    ),
    "start_service_sign_in": "",
    "start_source_export": "",
    "start_sync_source": "Start indexing and immediately return a followable job record.",
    "stewardship": "",
    "submit_documents": "Persist documents with an idempotency key and a receipt per item.",
    "sync_all": "",
    "sync_source": "",
    "test_connection": "",
    "test_telemetry_destination": "",
    "unwatch": "",
    "update_gap": "",
    "update_watch": "",
    "verify_answer": "",
    "view_artifact": "",
    "wait_for_job": "",
    "wait_for_sync": "",
    "wait_for_visible": "",
    "watch_question": "",
}
