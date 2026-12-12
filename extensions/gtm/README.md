# Pheasant GTM extension

GTM researches companies from public evidence and publishes curated profiles through the normal Pheasant sync pipeline. This directory contains the Python distribution, browser contribution, parser image and storage migrations.

From the repository root:

```sh
docker compose -f compose.yaml -f deploy/compose/docker-compose.gtm.yml up -d --build
```

Add `-f deploy/compose/docker-compose.gtm-render.yml` to read script-built pages through the optional renderer (`Dockerfile.renderer`, `pheasant_gtm.renderer`).

For a Python checkout, install with `python -m pip install -e ./extensions/gtm`. Use `PHEASANT_BUILD_EXTENSIONS=gtm` when building the UI. See the [host protocol](../../docs/extensions.md) and the [GTM runbook](../../docs/how-to/gtm-research.md).

## Crawl coverage

GTM inventories robots and sitemap declarations on discovered company hosts.
Sitemap requests have a separate bound and do not spend the research page budget.
The planner prioritizes undersampled hosts and page types. A page type or URL
template can spend roughly 15% of the run budget on attempts that produce no new
evidence. Productive groups can continue within the run budget. Explicit page
seeds keep precedence.

The `crawl_coverage` report distinguishes job URLs discovered in sitemaps from
attributed postings read by the engine. Job details can contribute
structured evidence before a page is rendered. Deep runs default to 160 page
attempts and up to three renders. Each collection render consumes three attempts.
The default posting limit follows the page budget. Set `job_limit` to specify a
separate posting limit.
Publisher HTTP 429 ends collection on that host for the run.

## Telemetry: the Admin page's GTM tab

`telemetry.py`; `GET /gtm/telemetry` and MCP `gtm_telemetry` (`security.manage`:
it spans every caller's runs and every catalog).

* **The overview** is computed from the GTM tables over a window, so every
  replica shows the same thing: research runs by phase, paused and working
  runs, issues by stage, page requests, documents kept and quarantined, model
  and judgement calls with their tokens and models, each catalog's companies
  (published, failed last refresh, in progress, requested, due), single-company
  sources, recent runs and the raw `pheasant_gtm_*` series. The latest 200 runs'
  checkpoints are read; `runs.read` says how many of `runs.total` that was. The
  person who started a run is never shown.
* **Cost per catalog company** (`company_costs`, operator only): every research
  (`refresh`) and description (`describe`) pass adds what its model calls cost,
  priced by the region's meter, to `gtm_catalog_costs` by company and UTC day.
  A catalog sync runs in the indexer's sync child, whose GTM spans reach no
  collector, so this table is where the per-company figure lives. Embeddings of
  the indexed pages are the sync's own (`indexing` channel) and are not in it.
* **Companies that need attention**: `describe_gtm_collection` lists each
  catalog company's status, a failed one with its reason and last errors. A
  company with little to read (fewer than 6 pages and under 64,000
  characters) is described from it and published with low confidence,
  saying how little was read; only one with no page of text is published
  without a description. The catalog page lists these with a Retry button. A failed company can take
  manual values there (**Enter values**); they publish with it.
* **Manual values that meet new research**: a manual short fact is kept until a
  refresh finds a different value with high confidence (`keep:
  until_confident`), or until cleared (`keep: always`, and every description or
  list field). A replaced value stays stored as `superseded`, the company is
  listed under attention, and **Restore manual value** (HTTP `.../revert`, MCP
  `{"revert": true}`) publishes it again. A manual NAICS code sets the
  industry it names.
* **Spans**: `pheasant.gtm.step` around each run step (run id, phase before and
  after, and the pages, issues, tokens and judgements it added), and
  `pheasant.gtm.refresh` / `pheasant.gtm.describe` around a connector's company
  research and its model description inside a sync. They are SDK spans, so they
  sit under the HTTP request or `pheasant.sync` that ran them, with the model
  calls beneath, and reach Application Insights through the region's collector.
* **Prometheus**: `pheasant_gtm_steps_total{phase,outcome}`,
  `_step_seconds{phase}`, `_runs_started_total`, `_runs_completed_total`,
  `_page_requests_total`, `_errors_total{stage}`,
  `_refreshes_total{kind,outcome}`, `_refresh_seconds{kind}`, `_renders_total{outcome}`, and gauges
  `_runs{phase}` and `_catalog_companies{state}` (set when the overview is read).
* **Usage**: every model call inside a step, refresh or description counts
  under the `gtm` usage channel, so Admin → Usage → By surface separates GTM's
  tokens and cost.
* **Cost**, priced by the region's meter exactly as Admin → Usage prices it:
  the tab's *What it cost* is `services.usage.channel_cost` over the `gtm`
  channel (research runs, catalog refreshes and descriptions), and each run's
  own figure is `telemetry.usage.tally()` around its steps, kept on its
  checkpoint as `cost` (`telemetry.add_cost`) where no owner-facing view reads
  it. Refresh and step spans carry `pheasant.gtm.cost`. Money is shown to an
  operator admin only (`cost_visible`).
* **The region's Telemetry tab** carries GTM's summary row (`Extension.telemetry`)
  with its span and metric names and KQL for them.

