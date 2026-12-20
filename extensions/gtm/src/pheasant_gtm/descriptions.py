from __future__ import annotations

TOOLS: dict[str, str] = {
    "control_gtm_run": (
        "Pause or resume a run and change its acquisition or pending URLs during collection."
    ),
    "describe_gtm_collection": (
        "Read progress, coverage, revisions, and each catalog company's status or failure."
    ),
    "get_gtm_catalog_activity": (
        "Whether a catalog's research is running, its progress and each company's stage."
    ),
    "get_gtm_company": (
        "Read indexed Markdown, typed fields, classification confidence and evidence IDs."
    ),
    "get_gtm_report": "Read the structured report with opaque evidence references.",
    "get_gtm_run": "Read progress for an individual research run.",
    "get_gtm_technology_taxonomy": (
        "List stable category IDs, aliases and broader concepts, or export SKOS JSON-LD."
    ),
    "gtm_telemetry": (
        "GTM telemetry for an operator (Admin only): runs, issues, page requests, model\n"
        "calls, catalogs and ``cost`` (money only when ``cost_visible``). Same as GET\n"
        "/gtm/telemetry."
    ),
    "inspect_gtm_persistence": (
        "Inspect checkpoint size, record counts, acquisition methods and model token usage."
    ),
    "list_gtm_playbooks": (
        "List NAICS playbooks. Set target.industry_pack or let industry select it."
    ),
    "list_gtm_technologies": (
        "List family counts or page through a family. Use IDs in technologies."
    ),
    "query_gtm_catalog": (
        "Search and sort companies by name, domain, industry, technology or field."
    ),
    "register_gtm_collection": (
        "Upsert a company. Reuse the catalog (default gtm-research) for more companies."
    ),
    "remove_gtm_company": (
        "Remove a company from its catalog and queue removal of its indexed documents."
    ),
    "start_gtm_run": "Create a checkpoint for an individual company research run.",
    "step_gtm_run": (
        "Advance one checkpoint. Honor next_step_at (Unix seconds) when a retry is delayed."
    ),
    "stop_gtm_catalog_research": (
        "Stop a catalog's research; stopped companies resume on a later refresh."
    ),
    "sync_gtm_collection": (
        "Start an incremental sync of a GTM source; for a catalog, every company due."
    ),
    "sync_gtm_company": (
        "Refresh a company; page and excerpt limits go up to 250 (excerpts alone reuse "
        "pages).\n"
        "\n"
        "enrichment alone reprocesses descriptions.\n"
        "overrides: {field: value | {value, note, keep} | {revert: true} | null}; "
        "keep=always pins."
    ),
}
