---
name: gtm-research
description: Query and read Pheasant's GTM company research over MCP, and register or refresh companies when the URL serves those tools. Use when an agent needs company profiles built from public web evidence (industry, technology stack, firmographics, what a company does), wants to filter a company catalog, or must add a company and wait until its profile is indexed.
---

# Research companies with GTM

GTM builds a company profile from public web evidence and publishes it as an
ordinary Pheasant source: a catalog source holds one folder per company, and
each company has a curated `company-context.md` with typed fields, their
definitions and graph evidence ids. Profiles are searchable like any other
document once indexed.

## Read what is indexed

- `query_gtm_catalog(knowledge_base, source_name, criteria)` lists indexed
  companies. Filter by industry, by normalized technology (named products,
  common aliases, or categories such as ERP and WMS) or by an exact field:
  `{"field": "technology_stack", "status": "observed", "value": "Kubernetes"}`.
  Results are in company id order and page with `limit` and `offset`.
- `get_gtm_company(knowledge_base, source_name, company_id, field)` reads one
  company: its indexed revision, Markdown, field definitions, typed values,
  statuses and graph evidence ids. Pass `field` to read just one.
- `search_context` with `source_name` set to the catalog searches the
  profiles' text like any other source.

A missing or withheld value is `null` with its status and a separate
`withheld` flag. Report it as unknown, not as "none".

## Read a research run's result

`get_gtm_report(knowledge_base, run_id)` reads an individual research run's
summary without advancing it. Runs are started and stepped with
`start_gtm_run`, `step_gtm_run`, `control_gtm_run` and `get_gtm_run`, which
are served on `/mcp/gtm` and `/mcp`, not `/mcp/agent`.

Use the same research inputs in `start_gtm_run.request` or
`register_gtm_collection.request.target`:

- `fields` accepts definitions with `key` and `definition`. Optional keys
  include `type`, `keywords`, `labels`, `sources`, `multiple`, and
  `min_origins`. For an enum, supply `type: "enum"` and `options`.
- `playbook` accepts `name`, `version`, `fields`, and `slots`. A slot has a
  name such as `activity` or `markets`, evidence `terms`, and optional
  `sources`.
- `seller_profile` contains `name`, `offering`, and `criteria`. Each
  criterion has `name`, `terms`, and a discovery `question`. Use
  `purpose` to select `need`, `fit`, or `disqualifier`.
- `watch_list` accepts technology entries with `name` and optional
  `aliases`, positive `context`, `negative_context`, and `catalog_id`.

## Add or refresh a company (on /mcp/gtm or /mcp)

Put every company in **one catalog source**, not a source per company: one
catalog is what `query_gtm_catalog` compares and filters, and its companies'
descriptions share cached searches, so each one after the first is cheaper.

1. `register_gtm_collection(knowledge_base, request)` with `target`
   (`company`, `website`, `urls`, `naics_code`, `search`). Leave `name` unset
   to use the general `gtm-research` catalog (the folder is derived from the
   company name), or set `name` to one catalog and a `company_id` per company.
   Set `dns_signals: true` and `acquisition: {"registries": true}` unless
   told otherwise (public DNS records; SEC EDGAR, Wikidata, GLEIF).
   Registering the same company id again updates it. For a bulk list,
   register each company into the same catalog, then wait once.
2. Refresh one company with `sync_gtm_company`, or a whole catalog with
   `sync_gtm_collection`.

An industry playbook is chosen from the company's NAICS code or industry;
`list_gtm_playbooks` lists them (one per NAICS sector) and
`target.industry_pack` pins one.
3. Adding content is not instant. Before relying on it, call `wait_for_sync`
   with `since` set to the source's `last_indexed_at` from `describe_source`
   taken before the write, and call it again while `timed_out` is true
   (the pheasant-ingest skill has the full rule). `describe_gtm_collection`
   reports the crawler's phase and page attempts meanwhile.

A failed refresh keeps the previous indexed profile: an unchanged revision
after a refresh is not a success, so compare revisions.

## Read statuses, estimates and manual values

A field's `status` says where its value came from. `observed`, `derived` and
`inferred` values come from research. `estimated` is a figure the company
states only approximately; its `estimate.stated` holds the company's words,
so report it as an estimate, never as an exact count. `manual` is an
operator's value; `research` holds what research found. To set or clear a
manual value, call `sync_gtm_company` with `overrides`
(`{"employees": {"value": 900, "note": "..."}}`, or `null` to clear). This
republishes from the saved pages without collecting anything. Wait for the
sync as above. Identity, NAICS and derived fields cannot be set manually.
