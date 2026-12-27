# GTM company research

Pheasant builds a company profile from public web evidence and prepares a HubSpot company-property preview. A run takes a company name, an official website, or a name and several URLs. The IDE or HTTP client can drive a checkpointed workflow. A tool-free model can optionally review selected passages.

GTM is an installable Pheasant extension. Its source, API, UI, PostgreSQL migrations and parser live in [`extensions/gtm`](../../extensions/gtm). The [extension protocol](../extensions.md) describes installation and discovery.

## Managed GTM collections

A managed collection is a regular Pheasant source with type `gtm_research`. Each sync rechecks the source's public URLs and writes a searchable `company-context.md` at a stable document ID. Incremental sync reuses the sandbox output for unchanged page bytes and skips indexing when the curated Markdown has the same content hash. A full sync re-parses the upstream material. The standard sync job, scheduler, source filters, and graph index apply.

Enable the optional sidecar with the root Compose stack. Use your usual deployment overrides alongside this file.

```sh
docker compose -f compose.yaml -f deploy/compose/docker-compose.gtm.yml up -d --build
```

The overlay builds the Pheasant image with the GTM extension and runs `gtm-parser` without a network, credentials, region state, or exposed ports. The API and indexer reach it through a shared Unix socket. Each request still executes in a seccomp-confined parser. The indexer fetches public URLs and controls publication. Standalone regions use the local parser sandbox described below. GTM searches the web through the region's own web research search service (SearXNG at `PHEASANT_WEB_SEARCH_URL` or `assistant.web.search_url`) when web research is not `off` for the knowledge base the research belongs to; see [Web search](#web-search).

Open **GTM** in Pheasant's main navigation to browse company catalogs. Use **Add company** to register a company and its seed URLs. In **Sources**, choose **Taxonomy** on a catalog row to browse its company folders in the workspace. The Activity page shows how many page attempts the indexer has checkpointed.

Register programmatically with `POST /gtm/collections` or `register_gtm_collection` over Pheasant's existing streamable HTTP MCP endpoint at `/mcp/`. Pass the same object as the MCP tool's `request`, plus its `knowledge_base` argument.

```json
{
  "name": "acme-context",
  "target": {"company": "Acme Systems", "website": "https://acme.example", "search": false},
  "input_source": "acme-web",
  "sync_now": true,
  "refresh_interval_seconds": 86400
}
```

`input_source` is optional and points to an existing, enabled web collection. GTM gives inline `target.urls` first priority and supplements them with configured URLs from the web collection, up to 250 explicit URLs in total. When the web collection has crawling enabled, GTM also takes prioritized leads from its latest sync checkpoint. It verifies company identity before considering those leads, and applies its normal publisher, attribution, and research limits. Run the web collection sync before refreshing GTM to use newly discovered leads.

Managed sources sync **on demand** by default. Register with `sync_now`, use `sync_gtm_collection` or `sync_gtm_company`, or run a full sync. Set `refresh_interval_seconds` (900 to 604800, or **Refresh: Automatically** in the form) to schedule refreshes. A catalog then checks every 15 minutes for companies whose own interval has passed. Sources registered before this default keep their schedule, which you can change in Activity’s History view.

To remove a company, use **Remove company** on its brief, call `remove_gtm_company`, or send `DELETE /gtm/catalogs/{source_name}/companies/{company_id}`. The company immediately leaves the catalog and its indexed documents are removed on the next sync. Repeating removal is safe. Register the same company ID to restore it with its saved manual values.

| Operation | HTTP | MCP |
| --- | --- | --- |
| Register or update a collection | `POST /gtm/collections` | `register_gtm_collection` |
| Remove a catalog company | `DELETE /gtm/catalogs/{source_name}/companies/{company_id}` | `remove_gtm_company` |
| Inspect collection coverage and revisions | `GET /gtm/collections/{source_name}` | `describe_gtm_collection` |
| Trigger an incremental refresh | `POST /gtm/collections/{source_name}/sync` | `sync_gtm_collection` |
| Download full evidence for an analyst | `GET /gtm/collections/{source_name}/evidence` | |
| See what a catalog's research is doing now | `GET /gtm/catalogs/{source_name}/activity` | `get_gtm_catalog_activity` |
| Stop a catalog's research | `POST /gtm/catalogs/{source_name}/stop` | `stop_gtm_catalog_research` |

### Watch and stop a catalog's research

The **GTM** page shows a panel above the catalog while research runs: how many companies are done out of how many, the elapsed time, each running company's stage and step, its pages read and web searches made, and the last thing any company did. The panel reads `get_gtm_catalog_activity` (or `GET /gtm/catalogs/{source_name}/activity`), which every running company updates at each research step, whether a catalog sync or the research service runs it. `state` is `running`, `stopping`, `waiting` (companies are due and nothing runs yet) or `idle`; `counts` has the pass's total, done, running and waiting, and each outcome (`published`, `unchanged`, `failed`, `stopped`, `interrupted`). A company whose process died stops showing as running after 15 minutes without a step, unless it announced a longer wait for a publisher.

**Stop research** (`stop_gtm_catalog_research`, Contributor) skips every company still waiting and ends each running one at its next step. A stopped company keeps its checkpoint and its last published profile, shows `stopped` in `describe_gtm_collection`, and resumes where it left off the next time it is refreshed. A refresh or a scheduled check after the stop starts a new pass.

When a refresh is queued, follow `wait_for_sync` or `GET /sources/{source_name}/wait` using the previous `last_indexed_at`. Then verify the new indexed revision and query `search_context` with `source_name` set to the collection name. During a refresh, `describe_gtm_collection` reports the crawler phase and page attempts. Interrupted refreshes retain their private checkpoint. An unresolved identity leaves the previous indexed revision available, and so does an exhausted transient fetch failure (a timeout or 5xx that outlasted its retries) unless the company was verified and such pages are no more than a fifth of the pages attempted. A large site seen from a datacentre network always has a few; the refresh then publishes, keeps any earlier copy of those pages, and lists their errors in the report's exceptions. A transient retry waits 5 seconds per attempt made unless `retry_delay_seconds` or the publisher's `Retry-After` names a delay, and other pages are read meanwhile.

### Point-in-time evidence

Every admitted page version is kept in `gtm_observations`, keyed by URL and content sha256, with when it was first and last seen. A recheck that reads the same bytes only moves `last_seen`, so rechecking is cheap and never duplicates evidence. A version leaves `live` for one stated reason:

| Status | Meaning |
| --- | --- |
| `live` | Read on the latest refresh with this content. |
| `superseded` | Read again and the content changed. The old version keeps its dates. |
| `gone` | Requested and answered 404 or 410, such as a deleted job posting. |
| `unconfirmed` | Not requested on the latest refresh, for example because a sitemap stopped listing it or the page budget ran out. It is not assumed deleted. |

A version that is not its company's current page is indexed under `<company>/history/` (or `history/` for a single-company source) with its source URL, sha256, dates and status, so a removed posting stays searchable as evidence of what the company published at that time. The curated `company-context.md` describes the current state only.

When a catalog company cannot be refreshed, its row keeps `failure` with the reason (`identity_unresolved`, `identity_ambiguous`, `unresolved_transient_reads` or `invalid_target`), the failed reads, the page attempts and the last errors. The sync's `gtm_catalog.failures` names each failed company's reason.

The curated company document contains code-defined technology, business activity, and capability terms, operator-configured enum values, selected firmographics reported by official sources, corroborated numeric or Boolean facts, with no evidence digests in its text. Where each statement comes from is in `company-sources.md` beside it (`<company>/company-sources.md`, or `company-sources.md` for a single-company source): one entry per cited statement, linking the saved page files under `pages/` and naming a filing or registry reference that has no page. Browse or search publisher text separately under the source's `pages/` directory. Exact field extracts and model proposals are available in the analyst evidence workflow.

## Group companies under a single source

Research many companies in **one catalog source**, not a source per company. The catalog is one source, and each stable company ID gets its own directory. One catalog is what lets `query_gtm_catalog` compare and filter the companies, and descriptions answered from the index share their cached searches, so each company after the first costs fewer embedding calls. The **Companies** action in Sources opens the catalog in **GTM**, and **Taxonomy** opens its company folders.

A registration that names no source files the company in the general catalog, `gtm-research`, under a folder named after the company (or its website's host). Set `name` to use another catalog, and `company_id` to choose the folder. A request that sets `name` but no `company_id` still registers a single-company source, as before.

```json
{
  "company_id": "acme",
  "target": {
    "company": "Acme",
    "website": "https://acme.example",
    "naics_code": "513210",
    "dns_signals": true,
    "acquisition": {"registries": true},
    "search": false
  },
  "sync_now": true
}
```

The registration form defaults to the `gtm-research` catalog and turns on **Check public company registries** (SEC EDGAR, Wikidata, GLEIF) and **Check public DNS records** for a new company; the catalog name can be changed to any existing catalog (offered as you type) or a new one. Over HTTP and MCP both stay off unless the target sets them, so set them as above.

The source publishes `acme/company-context.md`. Use the same source name and a different company ID to add another directory. Register the same company ID to update its target or field definitions. Single-company sources keep their existing names and paths. A catalog's company targets and checkpoints live in the region's PostgreSQL backup.

GTM shows the NAICS sector as **Industry** and the selected more specific classification as **Sub-industry**. The code and titles come from the offline 2022 U.S. Census structure. Set `target.naics_code` when registering an account. Otherwise Pheasant uses a valid code explicitly reported by an attributable source. Without either, a company the SEC files for is classified by the **SIC code** on its EDGAR record, mapped to the NAICS industry the SIC's activity mostly falls in (`classification.source` `registry`, `method` `sec_sic`, the SIC and its title in `basis`, status `derived`, confidence 0.95 at the sector and 0.85 below). A SIC that names only a kind of filer ("Services-Business Services, NEC", 7389) maps to nothing; one without its own mapping falls back to its major group's sector where that group sits in one sector. Next come Wikidata's description of the company and the first two lines of its Wikipedia article: when the activity rules match there (method `reference`), that is the classification, at 0.8 when both agree and 0.68 when one says it, because a reference summary states what the whole company does where its own pages each describe one part of it (a pharmaceutical company's university partnerships once made it a college). The same lines lead the evidence the judge reads. Without any of those, the sector and industry are **inferred** from what the company says it does on its own home, about, product and service pages and filings. Customer-story and industry pages are excluded because they name the customers' industries. A confident Decisions proposal is used when review is enabled, or in a catalog sync, which asks the describer's judge (ms-decision-1) that one question. Otherwise deterministic activity rules apply ("ERP implementation" points to 541512, "supply chain advisory" to 541614, and an independent system operator or regional transmission organization to 221121, transmission control, rather than 221122, distribution). The `classification` object carries `source` (`operator`, `reported`, `proposed` or `inferred`), a `confidence` from 0 to 1 for the sector, industry group and industry, a `confidence_label`, the matched phrases and their pages in `basis`, and the other codes that fit in `alternatives`. The Industry, Industry group and NAICS fields of an inferred classification have the status `inferred` and carry the confidence of their own level. A rule-based classification is published only as deep as its confidence reaches 0.55 (the "medium" band): the 6-digit industry, else its 4-digit group, else the sector alone, with the code it narrowed from in `narrowed_from`. Below 0.55 at the sector the sector alone is published with `confidence_label` `low` and a `low_confidence` reason when an activity phrase matched, because such a guess can be wrong (a pharmaceutical company as a college) and a reader should see how weak it is; a guess from title-word overlap alone, with no activity phrase behind it, is not published (a bank as transportation). A manual value kept `until_confident` is never replaced by one.

**Once the company's pages are indexed, the industry is answered from them.** Everything above runs during research, before anything is indexed, and is published first. After the pages are indexed (the follow-up pass below), the region's own answer service is asked what the company's main line of business is, scoped to its folder (its own pages, the Wikipedia article and the registry records alike) and with the research planner described under weak fields. The judge then walks the NAICS tree with that answer and the passages it cited: first the 20 sectors, then the chosen sector's subsectors, its industry groups, and the group's six-digit industries, one question a level (a level with a single code is taken without asking). Each level offers every code beneath the last choice, so the right code is always among the options, and each option is described by the opening of its 2022 Census definition and illustrative examples (`naics_2022_descriptions.tsv`, built by `extensions/gtm/scripts/build_naics_descriptions.py` from the Census Bureau's public-domain [descriptions workbook](https://www.census.gov/naics/2022NAICS/2022_NAICS_Descriptions.xlsx)), not by its title alone: Software Publishers "may publish and distribute software through subscriptions", while Computing Infrastructure Providers excludes software publishing. A group the Census leaves undefined is described by its industries. The sector must be chosen at 0.9 or more and 0.15 clear of the next option, the bar for replacing research's code at all; below it the choice is among the children of a settled parent, and 0.7 (0.3 clear) goes a level deeper. The walk stops at the first level the judge is not that sure of: a company whose activity spans two industries of one group (beef and chicken processing) is published at the group. The classification is published with `method` `answer`, each level's probability in `confidence`, the answer's statement and the pages it cited in `basis`, the codes the judge weighed where it stopped in `alternatives`, and the code it replaced in `replaced`. A walk that stops above research's more specific code (3331 above 333120) confirms that code rather than replacing it, and research's classification stands; so does one where the judge is unsure of the sector. This replaces a SIC mapping or a reference reading only when the judge is that sure, because Wikidata and the SEC's SIC are evidence the answer weighs, not the answer. An operator's code, a reported code and a manual value are never asked about. The answer is kept until the company's indexed pages, the models or research's code change.

A failed answer workflow leaves the last answered industry in place, and GTM can retry the question on a later refresh. The first refresh after upgrading from a version that could cache these failures also retries an older unsettled industry, even if its indexed pages are unchanged.

The judge chooses among codes whose titles share at least two words with the company's activity wording (word forms match: "manufactures medicines" finds Pharmaceutical and Medicine Manufacturing); when no observed field states the activity, it reads the company's own activity pages. When the judge cannot be reached the review records why in `naics_review.error`. An operator can set the code instead (see Manual values). An account also stays unclassified when it describes no activity at all. An operator-assigned code represents a sales classification. Multi-industry companies can be classified at sector level until the account scope warrants more precision. Existing API clients can still query their legacy `segment` labels. [U.S. Census Bureau NAICS reference](https://www.census.gov/naics/)

### Regulatory evidence by NAICS

GTM maps a supported U.S. NAICS industry to agency publications. A more specific
code opens narrower sources, such as bank records for commercial banking or
carrier filings for air transportation. If the company has no confirmed code,
a Decisions proposal or a common industry from first-party operating
descriptions can guide discovery. The report records that basis, and the
published company classification still follows the evidence rules above.

| Industry | Public sources | Record scope |
| --- | --- | --- |
| Electric power, natural gas distribution and pipelines | [FERC](https://data.ferc.gov/) and [EIA](https://www.eia.gov/electricity/data/eia861/) | Dockets, market operators and reporting utilities |
| Airlines and motor carriers | [DOT aviation licensing](https://www.transportation.gov/policy/aviation-policy/licensing/US-carriers), [BTS](https://www.bts.gov/airline-data-downloads) and [FMCSA](https://www.fmcsa.dot.gov/registration/fmcsa-data-dissemination-program) | Licensed or reporting carriers |
| Banks and credit unions | [FDIC BankFind](https://banks.data.fdic.gov/bankfind-suite/banksearch) and [NCUA](https://ncua.gov/analysis/credit-union-corporate-call-report-data) | Named institutions and charters |
| Manufacturing, mining, health care and education | [EPA ECHO](https://echo.epa.gov/tools/data-downloads), [MSHA](https://arlweb.msha.gov/OpenGovernmentData/OGIMSHA.asp), [FDA](https://open.fda.gov/apis/), [CMS](https://data.cms.gov/provider-data/about) and [NCES](https://nces.ed.gov/ipeds/help/look-up-an-institution) | Facilities, products, providers and campuses |
| Computer and electronics manufacturing | [EPA Sustainable Materials Management](https://www.epa.gov/electronics-batteries-management/sustainable-materials-management-smm-electronics-challenge-2) | Named organizations in program announcements, distinct from facility and permit records |
| Telecom and selected food or agricultural operations | [FCC ULS](https://wireless.fcc.gov/uls/documentation/pa_intro24.pdf), [USDA FSIS](https://ask.fsis.usda.gov/article/Where-can-I-find-information-about-a-USDA-inspected-establishment) and [USDA AMS](https://www.ams.usda.gov/services/organic-certification/farms-operations) | Licensees, inspected plants and certified operations |

Set `target.search` and connect the region's web search to look for company records
on the selected agency sites. The planner reads up to two results per agency
within the existing page budget and follows publisher robots rules. It retains
exact cited passages when a record identifies the target in its title or links
to its verified website. A passage that explicitly describes the named
company's operating activity can fill a missing profile description. The
`regulatory` section in the run report and the
authorized catalog evidence response shows the selected sources, attempts,
record scope and citations. Dataset guides also appear with search disabled.
These routes read public HTML. Agency bulk data, PDFs and specialized API
feeds remain available through their source guides.

The catalog sync checks up to 20 due companies per pass and lists every prepared document for the normal indexer. A company is due when it is new, its settings changed, its last refresh failed 15 minutes ago or more, a refresh was requested, or (only if it was registered with `refresh_interval_seconds`) its interval has passed. A company registered without an interval is never refreshed by the clock, so syncing a catalog to add one company does not re-research the others. A per-company refresh requests an earlier check, and a failed refresh retains the prior indexed profile and graph evidence.

| Operation | HTTP | MCP |
| --- | --- | --- |
| Add or update a company | `POST /gtm/collections` with `company_id` | `register_gtm_collection` |
| Query indexed companies | `POST /gtm/catalogs/{source_name}/query` | `query_gtm_catalog` |
| List NAICS codes and labels | `GET /gtm/naics` | |
| List industry playbooks | `GET /gtm/playbooks` | `list_gtm_playbooks` |
| Discover technology categories | `GET /gtm/technology-taxonomy` | `get_gtm_technology_taxonomy` |
| Browse catalogued technologies by family | `GET /gtm/technologies` | `list_gtm_technologies` |
| Read a company or a named field | `GET /gtm/catalogs/{source_name}/companies/{company_id}` with optional `field` | `get_gtm_company` |
| Refresh one company | `POST /gtm/catalogs/{source_name}/companies/{company_id}/sync` | `sync_gtm_company` |
| Set or clear a field's manual value | `PUT` or `DELETE /gtm/catalogs/{source_name}/companies/{company_id}/fields/{field}` | `sync_gtm_company` with `overrides` |
| List the fields a value can be set for, published or not | `GET /gtm/catalogs/{source_name}/companies/{company_id}/fields` | `sync_gtm_company` names a field it cannot set |
| Restore a manual value a refresh replaced | `POST /gtm/catalogs/{source_name}/companies/{company_id}/fields/{field}/revert[?keep=always]` | `sync_gtm_company` with `overrides: {field: {"revert": true}}` |
| Download publisher URLs or inspect one field's research evidence | `GET /gtm/catalogs/{source_name}/companies/{company_id}/evidence` with optional `field` and `revision` | |

Query with `{ "field": "technology_stack", "status": "observed", "value": "Kubernetes" }` for an exact, typed match. Scalars compare exactly and a value can match an element of a multi-value field. Query results use company ID order with `limit` and `offset`. A company response includes its indexed revision, Markdown, field definitions, typed values, statuses, and graph evidence IDs. Missing and withheld values return `null` with their status and a separate `withheld` flag.

The company's own identity and contact facts are published when its website or a filing states them: legal name, parent company, headquarters address, city, region, postal code and country, phone, ticker, revenue currency, and the LinkedIn, Facebook and X profiles. Each value must have the expected format. For example, a LinkedIn value must be a `linkedin.com/company/...` address and a postal code a short code, so a sentence of website text cannot fill one of these fields. A value that fails these checks stays withheld. Any other free-text field stays withheld as well.

A profile link is published in one spelling (`https://www.linkedin.com/company/<name>`, `https://www.facebook.com/<name>`), so links that differ only by a trailing slash, the host or a subpage agree rather than conflict. Pages under another language's path (`/de/`, `/de-de/`, `/mx-es/`) are not read for the company's services and segments. The site's own language and English are kept; a careers page in any language is still read for hiring.

**Estimates.** A company sometimes states its headcount or revenue only approximately, for example "approximately 814,000 people" or "revenues of approximately $74 billion in fiscal year 2026". Such a figure is published with the status `estimated` and an `estimate` object (`qualifier`, and `stated`, the company's own words). It also appears as an estimate in the Markdown, the company brief and the HubSpot review, which marks it for verification before import. The employee range derived from an estimate is also `estimated`. An estimate is replaced when a later refresh finds an exact figure, or when an operator sets a manual value. An estimated field also triggers a search for supplementary pages that might state the exact figure. A bare `$` is read as US dollars only for an estimate.

**Manual values.** When research cannot find a value, or finds the wrong one, an operator with `sources.manage` can enter it: in the field panel (**Set a value manually**), over HTTP, or with MCP `sync_gtm_company` and `overrides: {"employees": {"value": 900, "note": "...", "keep": "until_confident"}}`. A `null` value clears it. The field is then published with the status `manual`. It keeps the note, the date it was set and its `keep` policy, and shows what research found in `research`. The change is republished from the saved pages by the next incremental sync, which this call starts, so nothing is collected again. Fields derived from a manual value follow it, and a manual NAICS code (a 2022 code such as `541512`) sets the industry and industry group it names. Identity fields (name, domain, website), the industry fields and derived fields cannot be set; a company whose identity failed is fixed by registering its official website.

**When a refresh finds something else.** `keep` decides what a later refresh does with a manual value. With `until_confident`, the default for short facts (counts, amounts, years, codes, places, identifiers, yes/no and option fields), the manual value stays unless research finds a *different* value that it is confident of: observed or derived with citations, or inferred at confidence 0.8 or above. A value research already held when the manual value was set never displaces it, and neither does an estimate. When research does displace it, the field publishes research's value and its evidence, the Markdown says it "replaces a manual value", and the field's `manual` object keeps the operator's value with `outcome: "superseded"` (or `"confirmed"` when research found the same value). The collection's company list (`GET /gtm/collections/{source_name}`, MCP `describe_gtm_collection`) names each company's `superseded_fields`, and the catalog page lists them under **Companies that need attention**. **Restore manual value** (HTTP `.../revert`, MCP `{"revert": true}`) publishes the stored value again over that research, which then no longer displaces it; adding `keep=always` also pins it against any later research. **Accept research** clears the manual value. With `always`, and for every description or list field (research rewords those on every pass, which is not a contradiction), a manual value stays until it is cleared. A value stored before `keep` existed reads as `always`.

**Values for a company that has not published.** A company that failed (an unresolved identity, unreadable pages) or has not been researched yet takes manual values too: `GET .../fields` lists the fields that can be set, and the attention list offers **Enter values** for a failed company. They are stored with the company and published with it the first time research succeeds.

Query manual or estimated values with `{"field": "employees", "status": "manual"}`.

Open **About us and field evidence** in the company brief to see how a field was populated. The panel shows the indexed value and status, field definition, and graph evidence. Users with `sources.manage` can see the extraction method, publisher wording, source links and excerpts, alternatives, and the reason a field is missing or blocked. That evidence belongs to the indexed revision. Refresh a company published before field-level evidence was added. Publisher wording stays in the authorized evidence response and is displayed as plain text.

**What they do** combines supported first-party statements about a company's operations, products, or purpose. Each part of the explanation cites the archived pages that support it. Field responses expose this as `detail.summary` and `detail.statements` alongside the typed value used for filters. Where a field resolves multiple items, `detail.items` can explain the evidence for each value, including whether a technology appeared in hiring, implementation, internal use, or a product integration. Unresolved fields retain their status and reason. Matching passages are available in the authorized evidence panel for review. The report refresh can rebuild these details from the last completed archive before the next crawl.

### Product and service research

The **Products and services** section builds an inventory from attributed first-party archives. It distinguishes company offerings from implementation partner services and attaches citations to each supported capability, buyer segment, delivery model, and support term. Product and support values also appear in the corresponding typed fields. An authorized analyst can read the literal supporting passages through the field evidence endpoint. A publisher's product mention, a recruiting page, or a keyword in an article title cannot establish that the company sells an offering.

Choose **Research offerings** on an existing company to start from its verified archive and reserve 48 additional fetch attempts for offering pages. The crawler prioritizes product and service catalogs, offering descriptions, documentation, pricing, and support pages that it has discovered on the verified site. Marketplace listings remain archived when the wider crawl finds them. They can establish a company offering when they explicitly identify its provider or manufacturer. The crawl uses the same parser isolation, fetch rules, and checkpoints as the rest of GTM. The report records the starting and ending offering counts, attempted pages, and whether the frontier or budget ran out.

### Small and thinly documented companies

A company with little public coverage is described mostly by its own site, so GTM reads that site as a page builder lays it out:

- **Text in any block.** Headings `h1`-`h6`, list items, and `div` or `span` elements that hold text are read in order. Buttons, cookie banners and menus are not.
- **Logo banners.** A strip of partner or platform logos states the technologies a company works with, often with no text at all. GTM reads each logo image's alt text, title and file name (`MicrosoftDynamics365_Logo_White.png` reads "Microsoft Dynamics 365") and records a catalog technology when the whole name is one of its spellings. The relation is `featured_platform`, shown as **Featured on website**. The site's own logo in the header is skipped.
- **Listed services.** A heading such as "Our Services:" or "What can we help with?" followed by a short list gives the company's offerings. When the list mixes title-case names with their scope, the names are the services.
- **Customer segments from one vocabulary.** Industries and company sizes ("Manufacturing", "Food & beverage", "Mid-market companies") come from statements about who the company serves, an industries list, and the headings of an industries page. A phrase that names no vocabulary segment is kept only when it ends with an organization noun ("business and residential package shippers"), so a clause such as "helps align people" is never a segment.
- **A functional description.** The description starts with a statement composed from the resolved fields: what the company offers, the customers it names and the platforms its website features. First-person leads are rewritten in the third person and marketing asides ("and we're just getting started") are dropped.

### Grounded company descriptions

GTM first extracts the company's structured facts and then enriches its human-readable descriptions by default. Auto prefers an available GPT-6 Luna deployment in Pheasant's shared model catalog, then tries the region's default and other selectable chat models. An explicit catalog ID uses that model. If the selected model is unavailable, or a claim fails validation, the extracted profile is still published. Verified descriptions and their references appear in the company brief, field details, HTTP and MCP output, and archived company-context Markdown.

Set `target.enrichment` at registration through HTTP or MCP. In the UI, use **Enrich descriptions with a model**. For an existing catalog company, open **Description settings** and choose **Update descriptions**. The corresponding HTTP operation is `POST /gtm/catalogs/{source_name}/companies/{company_id}/sync?enrichment_enabled=true&enrichment_model=auto`. With MCP, call `sync_gtm_company` with `enrichment: {"enabled": true, "model": "auto"}`. A description-only update reuses the existing archive when available. Disable it with `enabled: false` or `enrichment_enabled=false`.

#### Descriptions answered from the knowledge base

Once a company's pages are indexed, each long-text field is answered the way a person asking the knowledge base would get it answered: Pheasant's own answering workflow is asked the field's question, scoped to that company's `pages/` folder. It searches, reads whole documents, judges whether the evidence is sufficient and whether the answer is grounded, and writes with citations. Defaults, set under `target.enrichment`:

| Key | Default | Meaning |
|---|---|---|
| `native` | `true` | Answer long-text fields this way. `false` keeps the passage-packet writer below. |
| `native_fields` | all | Restrict it to some fields. |
| `model` | `auto` | The writer. Auto prefers a catalog entry serving `gpt-6-luna`. |
| `decision_model` | `auto` | The judge. Auto prefers `ms-decision-1-1`, then `ms-decision-1`, whatever the region's default judge is. |
| `escalation_model` | `auto` | Asked once more when the judge rejects an answer. Auto prefers `gpt-6.1-terra`; `off` never escalates. |
| `escalate_fields` | `["description"]` | Fields that may escalate. |
| `max_escalations` | `3` | Escalations per sync pass, across every company it describes. |

When the judge rejects every model's answer to a field, the answer it accepted last stands, as long as every page that answer cites is still one of the company's. Otherwise the field keeps the earlier method's text. A rejection does not replace a good description with a weaker one.

A field that holds several values (products and services, customer segments, business activities, and any custom free-text field with `multiple: true`) is asked for a list: one cited line per item, a name then what it is. The lines are the field's statements. When the pages yielded no values of their own (no headings or list entries naming them), the items' names become the field's value, so the field is `observed` rather than `missing`. Values extracted from the pages are kept when there are some. A line saying what the sources do not name ("Other industries: the sources do not identify any") is neither an item nor a statement.

GTM picks these models itself; the catalog's `selectable` switch governs only what people pick per question. Model calls are counted under the `gtm` usage channel and stop at the region's spend limit.

The first search for a field names no company (the folder scope already does), so its embedding is computed once per embedding model and reused for every company, across processes (`gtm_query_vectors`). An answer is asked again only when the company's indexed pages, the models or the field definition change, or when a release changes how fields are asked. A question the region does not answer -- refused (busy, the spend limit) or written by a workflow that failed and fell back to one search -- is not an answer: nothing is cached for it, it is asked again on a later pass, and until then the last answered field, and the last answered industry, stand. Each publication is stamped with the report and describer versions it was written by. A publication stamped with an older version is republished by the catalog's next incremental sync from the pages it already holds, so a new describer reaches every company without collecting anything. A change to the NAICS rules reaches a company at its next collection, because the code is chosen from the pages read then.

A page is indexed by the same sync that admits it, after the company has been researched. So a company researched for the first time, or whose pages changed, is published with its previous answers (or the packet writer's text), and the sync runs one follow-up pass that collects nothing and answers from the index. The sync result reports it under `details.follow_up`. A region with no chat model publishes the extracted profile as before and runs no follow-up pass.

A company whose admitted pages are fewer than 6 and hold under 64,000 characters is still described, from what was read, and published with low confidence: `enrichment.confidence` is `low` and `enrichment.confidence_reason` says how many pages and characters were read. The company page says so at the top. A bot wall or a maintenance page often leaves just two or three short pages. An answer the acceptance judge accepted although the sufficiency judge found the evidence short of everything the question asks (a Wikipedia article that never says who a company sells to) is published too, and that field carries `confidence_label` `low` with a `confidence_reason`, shown beside it on the company page and in its context. The company's whole description is labelled `low` only when the thin field says what the company is (`description` or `about`); a thin technology stack beside a full description is that field's label alone. In a listed field, an item that notes what its sources lack ("Fuels: sells fuels; their uses are not stated") keeps its name and what it does say, while a line that says only what is missing ("Other segments: the sources do not identify any") names no item. A field whose answer was thin, rejected or read as nothing is asked once more with the answer service's research planner: six planned queries, three follow-up queries over up to three rounds, and up to 24 passages, where an ordinary field answer runs one search worded like the field. The researched answer is kept when it stands better (an accepted answer over a thin one, a thin one over a rejected one, then more items), and the field's trace says it was researched. At most four fields a company are researched per pass; a weak field beyond those keeps its first answer until the company's pages change, rather than being asked on every pass. A rejected field that escalates to the stronger model is researched by that model instead. An answer that was accepted and read as no items under an earlier release's reading is asked once more, once; one rejected under an earlier rule for what is publishable is asked once more too. An answer from a failed search, or one the judge rejected, is still discarded. Only a company with no page of text at all is not described: neither writer runs, and the extracted profile is published with enrichment status `too_little_evidence` and a `reason`.

**Failed and undescribed companies.** `describe_gtm_collection` (and `GET /gtm/collections/{source_name}`) lists every catalog company with its `status`: `published`, `waiting`, `collecting` or `failed`. A failed company carries its `failure`: the reason, the identity outcome, how many reads failed, and the last errors. A company published without a description carries `description.status` and its reason, and one described from little evidence carries `description.confidence` (`low`) and `description.confidence_reason`. An inferred industry's band is `industry_confidence`. The catalog page lists all of these under **companies need attention**, each with **Retry**. A failed company that was published before keeps its last profile.

#### The passage-packet writer

Built-in long text covers the company overview, mission and activities, offerings, customers, support, technology, initiatives, and qualified service hypotheses. Declare `rich_text: true` on a custom text field to include it. A field the knowledge base did not answer, or an answer the judge rejected, falls back to this writer. The model receives bounded passages per field and exact supporting quotes are checked before a separate claim verification pass. Validated prose keeps a citation per statement. Typed facts, filters, field eligibility, and CRM promotion continue to use deterministic evidence rules. The profile reports the model and provider-reported token counts. Pheasant reuses verified results for matching evidence and model selection.

**Sales briefing** shows documented customer segments, dated changes, and questions for a first call. The company brief can recover explicit offerings and buyer facts from pages already in the archive. The briefing cites the announcement date and labels discovery questions as questions. Use a planned change as a reason to qualify the account and verify its current status during discovery.

Set `target.product_page_limit` from 0 through 250 to reserve a separate budget on future company syncs. It defaults to 0. Use `target.product_urls` to seed official offering pages explicitly. For a catalog company with a saved archive, open **Research limits** and run an offering scan, use `POST /gtm/catalogs/{source_name}/companies/{company_id}/sync?product_page_limit=48`, or call `sync_gtm_company` with `product_page_limit`. The selected budget is saved for future refreshes of that company. A new company first needs the usual identity and broad collection.

In **Sources → Taxonomy**, open a company directory, then `pages/`, to browse the verified publisher documents alongside the curated `company-context.md`. Pheasant indexes the crawler's screened text in its normal search, document and chunk pipeline. For a captured HTML response, the **Web page** view displays the saved HTML beside its indexed text in a sandboxed frame. Documents obtained from feeds or job-board data can have indexed text without an HTML snapshot. If an attributed publisher URL has no saved text, it appears in the searchable `research-links.md` file in the same company directory. An incremental catalog sync also builds this file from older saved research. The **Research documents** panel and `GET /gtm/catalogs/{source_name}/companies/{company_id}/research-documents` also show titles and publisher links from the last completed private research snapshot and require `sources.manage`.

Combine `{ "industry_code": "51", "naics_code": "513210", "technology": "K8s" }` to find companies by sector, exact sub-industry code, and normalized technology name. The account brief separates internal use, changes in progress, hiring, product and integration signals, mentions, and detections in the public site's markup. Each technology relationship shows the sources that support it. Undated first-party technical pages are labeled undated and can establish product or technology coverage. Sales hypotheses retain their separate evidence requirements.

The GTM page, HTTP API and MCP catalog query also accept technology categories such as `ERP`, `WMS`, `WES`, `TMS`, `OMS`, `MES`, `QMS`, `SCADA`, `PLM`, `EHR`, `POS` and `EAM`. For example, `{ "industry_code": "48-49", "technology": "WMS" }` filters transportation and warehousing companies with evidence of at least one named warehouse management platform. Open the company to see whether the source describes its own use, a hiring requirement, or an offering. HubSpot's Web Technologies preview uses evidence from public website markup.

Use **Browse technology categories** in GTM to discover categories, including artificial intelligence, machine learning, generative AI, MLOps, optimization and operations research, and business process automation. Filters accept stable IDs, display labels and aliases. A broader filter also matches products in its narrower categories. Named technologies require evidence and retain their relationship to the company. Published Markdown includes the applicable category names for normal Pheasant search and embedding. Retrieve the versioned vocabulary as JSON-LD with `GET /gtm/technology-taxonomy?format=skos` or `get_gtm_technology_taxonomy` with `format: skos`. The vocabulary uses [W3C SKOS](https://www.w3.org/TR/skos-reference/).

The **HubSpot property review** groups suggested Company properties. Industry and Industry group require a match to the portal's options. Store the exact NAICS code in a custom property. Web Technologies uses public-site detections and needs a match to HubSpot's fixed choices. Hiring evidence, integrations, and internal platform mentions belong in account research. The review makes no HubSpot writes. [HubSpot default company properties](https://knowledge.hubspot.com/properties/hubspot-crm-default-company-properties)

The graph links the curated document to indexed pages with `derived_from` edges. Each edge indicates whether a field cites the page and carries the relevant field keys. Follow `has_chunk` from the page to its searchable passages. The page ID is stable across content updates, while superseded chunk IDs are removed. Evidence summary nodes also remain available with the publisher domain, source kind, date where known, and field keys.

### Try a 20-company catalog

The [demo manifest](../../examples/gtm-research/demo-companies.json) spans AI, ERP, technology, logistics, manufacturing, and consulting and includes operator-assigned NAICS codes. Its 12-page and six-posting budgets expand the technical and hiring coverage. Set `PHEASANT_API_TOKEN` for your local region and run the seeder from the repository root.

```sh
python examples/gtm-research/register_demo.py --base-url http://127.0.0.1:8765 --export indexed-context.json
```

Use `--manifest` for your own company list. The command registers companies, advances due batches, waits for the normal indexing pipeline, and verifies the revision against the curated Markdown before exporting. The bundle contains the taxonomy, indexed company documents, typed fields and definitions, and graph evidence IDs. Re-run the same command after an interruption to reuse registered targets and checkpoints. Use `--register-only` to stage the targets, or `--no-wait` to queue a single incremental sync and return immediately. The region's normal indexing settings govern embeddings.

Open **GTM** and select `gtm-20-company-demo`. Use **View syncs** to follow the job and select a company to inspect fields and graph evidence. The demo uses bounded public collection and permits partial coverage after identity verification. Set `target.enrichment.enabled` to `false` for a model-free run.

Six demo targets include verified alternatives such as an investor site, newsroom, developer portal, or careers site. GTM keeps the primary website first and shows when a fallback established the identity. When the verified publisher is on a different host, the brief displays that publisher and withholds the primary domain and website fields from HubSpot review.

### Catalog throughput

A catalog sync researches up to four due companies at once. Each company's run reads its own sites and saves its own checkpoint, so the order they finish in changes nothing that is published. Three settings on the api and indexer tune it:

| Variable | Default | What it controls |
| --- | --- | --- |
| `PHEASANT_GTM_CATALOG_WORKERS` | `4` | Companies researched at once (1–16). `1` restores one-at-a-time research. |
| `PHEASANT_GTM_HOST_INTERVAL` | `0.25` | Minimum seconds between requests to one host across all companies, so companies that share a job board or registry do not arrive together. Each run still backs off a host that rate-limits it. |
| `PHEASANT_GTM_PARSER_SLOTS` | `4` | Isolated parser processes at once. A run waits up to two minutes for a free parser instead of failing the step. |
| `PHEASANT_GTM_ANSWER_SLOTS` | `4` | Field and industry answers GTM asks at once in one process. They share the region's answer limit with people's questions, so this keeps a catalog's descriptions from taking every slot. |

Nothing is indexed until every due company in the batch is researched, so a 20-company batch publishes together.

#### Research outside the sync

By default a catalog's research runs inside its sync, and in a fleet the sync is the indexer's one writer: while seventeen companies are crawled, read and described, no other source in the knowledge base is committed. Set `PHEASANT_GTM_RESEARCH=service` on the api and indexer to move the research beside it:

- The process that writes state (`--role all` or `--role indexer`) runs a research service. One process per knowledge base holds its `__gtm_research__` lease, so a second indexer stands by.
- The service researches each catalog's due companies, `PHEASANT_GTM_CATALOG_WORKERS` at a time, and republishes a description written by an older release once the company's pages are indexed. A company that was requested or never collected is researched whatever the source's schedule. A scheduled re-check waits for a pipeline that runs automatically.
- When companies finish, it publishes one incremental sync of the catalog a few seconds later. That sync only lists what is ready, so the indexer holds its writer for the commit and nothing else.
- That sync gives way to other sources: while another source is syncing or queued to, the catalog's sync is held, for up to 15 minutes, then asked for and queued in line like any other. A person's sync of their own documents never waits behind a catalog's commits.
- A per-company refresh answers `sync.status: "researching"` rather than publishing a sync.
- A `full` or `repair` sync asks the service to research every company again and re-indexes what is published now, so it returns the writer at once too.

The research's model calls are counted under the `gtm` usage channel either way.

## Start and monitor a run

Use an installed checkout and its existing PostgreSQL region. Install GTM with `python -m pip install -e ./extensions/gtm`. The operator CLI resolves the usual Pheasant config and database.

A Linux process uses the built-in seccomp parser sandbox. Pheasant's Debian-based image includes `libseccomp.so.2`. For a non-Linux CLI or API process, build the local worker image with Linux containers enabled in Docker.

```sh
docker build -f extensions/gtm/Dockerfile.parser -t pheasant-gtm-sandbox:local .
```

`PHEASANT_GTM_SANDBOX_IMAGE` optionally selects a trusted locally built worker image. The CLI uses the same sandbox for every company. If confinement cannot start, the step fails and preserves its checkpoint for retry.

```sh
pheasant gtm start "Acme Systems" --website acme.example
pheasant gtm start https://acme.example --no-search --run
pheasant gtm start "Acme Systems" --website acme.example --url https://acme.example/careers --url https://acme.example/news --fields examples/gtm-research/fields.yaml
pheasant gtm status RUN_ID
pheasant gtm resume RUN_ID
pheasant gtm report RUN_ID --evidence --output profile.json
```

`--config` goes immediately after `gtm` when using a nondefault config. `start` saves the run ID before fetching any pages. `resume` prints progress to stderr and the final structured summary to stdout. `step` advances one operation and `report` reads the summary without advancing it. If the process exits, resume with the same ID. A hard crash can leave a lease for up to 150 seconds. A worker that has lost its lease cannot overwrite a later checkpoint. Checkpoints created before isolation are held with status `security_upgrade_required`. Start a new run to re-collect those sources.

### Web search

GTM's unattended searches (name discovery, external news, careers, company fact, SEC filing and regulator searches, and deep-mode gap searches) use the search service the region's web research already uses: a SearXNG instance at `PHEASANT_WEB_SEARCH_URL` or `assistant.web.search_url`. The knowledge base's web research setting decides (`GET /research/settings`, Admin → Web research, MCP `configure_web_research`): while its `mode` is `off`, GTM sends no query anywhere and the run says so; any other mode lets GTM send its queries (a company name, a `site:` restriction and field terms, never anything read from the knowledge base). A news search asks only for results inside the signal window. A search result is a lead: GTM reads the page and keeps it only when it is attributed to the company, so only pages that helped become sources. Each run counts its searches under `acquisition.web_search` in its status and report, the metric `pheasant_gtm_web_searches_total{provider,outcome}` counts them per region, and each step span carries `pheasant.gtm.added.web_searches`. There is no other search path: the Brave key fallback was removed, so with no search service connected the run says its searches are inactive and why. An explicit domain works with direct site discovery. When a name is ambiguous, an analyst can inspect the candidate domains in the evidence export and start a new run with the intended domain.

#### Which web pages a description can cite

A page off the company's own site is kept, indexed and cited only when its host is one GTM trusts for company facts (`pheasant_gtm/credibility.py`), and only when it names the company the way any independent page must:

- **Primary:** the company's own site.
- **Known:** a registry or reference that identifies companies (Wikipedia, Wikidata, SEC EDGAR, GLEIF, OpenCorporates, Companies House), a page the operator supplied (`target.urls` or the input web collection), or a page under a profile the company's own home page names as itself (its schema.org `sameAs` links, such as its LinkedIn page).
- **Credible:** a government, military, education or intergovernmental host (`.gov`, `.gov.uk`, `.gouv.fr`, `.edu`, `.ac.uk`, `europa.eu` and the like), or an established news, business, trade or science publication or press wire (Reuters, AP, Bloomberg, the Financial Times, Business Wire, TechCrunch and others on the list).

Anything else a search returns stays a lead: GTM may follow it to the company's site, but never keeps, indexes or cites it. Credible pages are also secondary: each description field is first answered from the company's own pages and its known references, with the credible pages left out of what it reads, and the credible pages are read only when that answer is rejected, thin or empty (the research re-ask and the escalation). A kept page carries its `standing` in the catalog's page record.

### Write a company's briefing as a draft

**Write as draft** on a company record starts a
[grounded draft](grounded-drafts.md) of its account briefing: who they are, what
they do, who they serve, what changed and what to ask them. It reads only that
company's own research, and the drafting pane shows how many of its sentences
that research backs. Over HTTP it is
`POST /gtm/catalogs/{source}/companies/{company}/draft`.

## Isolation and evidence handling

- **Parser.** The fetcher checks public destinations and robots rules. As [RFC 9309](https://www.rfc-editor.org/rfc/rfc9309#section-2.3.1.3) says, a robots.txt answering a 4xx (a bot wall's 401 or 403 included) means no rules, and 429 or a 5xx means no page is read. A robots.txt `Crawl-delay` for `PheasantResearch` (else for `*`) spaces every request to that host, up to 120 seconds. Every request identifies itself as `Mozilla/5.0 (compatible; PheasantResearch/1.0)`.
- **Refusals.** A page robots.txt admits that answers 403 makes its host *careful* for the rest of the run, read the way a person reads a site: one page at a time, 8 to 20 seconds apart, each sent with the page that linked it as `Referer` (the home page for a page found in a sitemap) and ordinary `Accept` and `Accept-Language` headers. The refused page is asked once more after a minute. A host that refuses two careful requests in a row is left alone: its pages are given up as `publisher refused`, and the report lists it under `crawl_coverage.refused_hosts` (careful ones under `careful_hosts`). An error page served with HTTP 200 is read as the status it reports, because a page that says it is missing is not the company's page: a short page (under 1,500 characters of text) worded as an error is a missing page (404) and skipped, while one worded as a block ("access denied", "you have been blocked"), one served as the site's home page, or the same one the home page was (reference numbers and addresses aside) is a refusal (403). A site that serves one error page for every address is therefore left alone like any refusing host, and its identity settled from its registries. Nothing about the request pretends to be a browser, and nothing works around a challenge page. A separate process reads HTML, XML, search responses and job board payloads through bounded pipes. It gets an empty environment on Linux and seccomp denies filesystem opens, sockets and process creation. The runtime limits CPU, memory and elapsed time. The non-Linux launcher also runs the worker in a network-disabled, read-only container with no host mounts or supplied credentials. [Linux seccomp](https://docs.kernel.org/userspace-api/seccomp_filter.html).
- **Renderer (optional).** Some pages build their content with script, so the fetched HTML is a shell. When the region runs GTM's renderer, a run reads such an https page in headless Chromium and hands the serialized DOM to the same parser, quarantine and robots rules as any page. The renderer is the one GTM component that runs publisher code, so it is a separate container holding only its own bearer token, and its browser reaches the internet only through a proxy that admits TLS tunnels to public addresses, connecting to the address it checked (so DNS rebinding cannot redirect it inward). Images, media, fonts, service workers and downloads are refused. A rendered page that lands on another host, or on a path robots.txt excludes, is discarded and the shell stands. See [Rendering script-built pages](#rendering-script-built-pages).
- **Publisher data.** The parser removes hidden markup and quarantines documents with recognizable prompt-injection patterns in visible or structured data. Quarantine keeps only metadata and blocks extraction, link discovery, indexing and model review from that document. Treat admitted publisher text as untrusted when retrieving it. Identical document hashes and substantial copied quotations count as one origin for corroboration.
- **Tool use and trust.** Standalone model and IDE observations stay proposals. Managed description enrichment uses tool-free calls over selected public passages and publishes only source-checked prose with references. Model descriptions cannot satisfy dependencies, schedule work, or promote values into CRM properties. Single-origin company facts beyond the core identity fields go to the HubSpot review section.
- **Human review.** Full evidence is an explicit export containing publisher-controlled text and URLs. Keep it out of tool-enabled agent context. These controls constrain the effects of an injection or poisoned source. A publisher can still make a plausible false claim, so high-impact fields require corroboration and human review. [OWASP prompt-injection guidance](https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html).

### Rendering script-built pages

Run the renderer beside the GTM overlay:

```sh
docker compose -f compose.yaml -f deploy/compose/docker-compose.gtm.yml   -f deploy/compose/docker-compose.gtm-render.yml up -d --build
```

The overlay builds `extensions/gtm/Dockerfile.renderer`, generates a token the api and indexer sign with (`PHEASANT_GTM_RENDERER_TOKEN`, kept in the secrets volume; an `.env` value replaces it), and puts the renderer on a network of its own. Elsewhere, run the image with `PHEASANT_GTM_RENDERER_TOKEN` (or `_FILE`) and give the api and indexer `PHEASANT_GTM_RENDERER_URL` and the same token. Without `PHEASANT_GTM_RENDERER_URL` nothing is rendered and runs behave as before.

The renderer reads one page at a time per replica. It applies the verified
origin's robots rules to every HTTPS request, including scripts and data
requests. It reads same-origin GET and HEAD requests and stops the render if
the publisher returns 429. Redirects and WebSockets are refused. Install the
app and renderer updates together to use this policy. The shell stands when
rendering is refused, and the report records the gap.
`pheasant_gtm_renders_total{outcome}` counts `rendered`, `failed` and `refused`.

## Research and evidence policy

### Deep company research

Choose **Deep research** when registering a source or **Enable deep research and refresh** on an existing company brief. Deep mode defaults to 160 general page attempts. Set `page_limit` from 4 through 250 and optionally set `excerpt_limit` from 1 through 250. General attempts include failed page reads, retries, and weighted rendering. Sitemap inventory, identity checks, and targeted offering attempts have their own limits.

Set these limits in registration, in **Research limits** on a company brief, in a catalog refresh with `?deep=true&page_limit=250&excerpt_limit=250`, or through `sync_gtm_company`. An excerpt-only change can reuse the company's saved pages. For an individual run, set the two values on the HTTP or MCP request, or use `pheasant gtm start --depth deep --page-limit 250 --excerpt-limit 250`.

Deep mode gathers a bounded primary corpus, indexes normalized passages in a company-scoped lexical index, and runs field-specific searches. It applies each field's source, recency, and dependency rules. It reserves up to 16 page attempts to follow up on evidence gaps, including corporate facts, customer support, investor disclosures, and technology investment. When web search is available for the knowledge base, it can add up to three first-party searches during this follow-up. Otherwise it prioritizes URLs already discovered on the company site. The job checkpoints the fetched documents and reports document, passage, field coverage, and search-attempt counts.

The 20-company demo uses deep mode with 64 collection page attempts, up to 24 job postings, and 24 additional targeted offering-page attempts per company. These are limits. A company's crawl can finish earlier when it runs out of relevant pages, and a page attempt can end without indexable content.

Deep research can collect literal company overviews and mission statements from first-party corporate pages. The field evidence panel shows additional matching source passages even when the available evidence does not resolve a value. Source managers can read those excerpts and quotations. Pheasant search and MCP continue to return the curated facts, counts, and graph references.

Deep research with an explicit excerpt limit retains up to that many unique, field-ranked excerpts across the company. The research total counts the retained excerpts, and the analyst evidence panel shows them under the corresponding fields. Without an explicit limit, retrieval uses the existing per-field limits. Luna still receives a bounded evidence packet of up to 16 excerpts per Description, About us, or Technology field. It aims for four to seven distinct, cited claims per field when the evidence supports them. Sparse evidence can yield a shorter result or a deterministic fallback.

For an individual run, add `--review` or `review: true` to use Pheasant's configured chat model on selected evidence. Deep mode requests low reasoning where supported by the shared provider and restricts review to eight tool-free batches of at most five fields. Model observations remain proposals. Managed profiles use the separate description enrichment policy.

| Stage | Method |
| --- | --- |
| Resolve identity | Compare the supplied website and search candidates with organization markup and exact title segments. If the homepage cannot establish identity, try a supplied website path and then operator-supplied official fallback URLs. Stop on equally ranked search candidates. |
| Find primary sources | Follow relevant first-party links, RSS or Atom links, and sitemaps. Prioritize company information, investor pages, jobs, news and support. Search results supply URLs to verify. |
| Read hiring evidence | Parse `JobPosting` structured data and use Greenhouse, Lever, and Ashby public feeds linked from the employer site. For an oversized Greenhouse feed, read board metadata and fetch selected postings within budget. Preserve posting dates and expiry where available. Undated live board entries use the observation date for recency checks, with publication left empty. |
| Read company updates | Use structured article dates, newsrooms, blogs and independent reporting. Require entity clues before using third-party evidence. Keep undated items labeled. |
| Resolve fields | Apply source, age, type, corroboration and dependency rules. Preserve conflicting candidates and their citations. Use quotations and access dates in the report. |
| Interpret signals | Keep the hiring or published context with technologies and initiatives. Report potential services needs as hypotheses with triggering evidence. |
| Prepare CRM preview | Suggest supported company properties. HubSpot enum values, currency-bearing figures, and agent proposals need mapping or review before use. Account-specific lifecycle, owner, deal and activity data comes from HubSpot. |

Standard runs budget 72 collection page attempts and deep runs budget 160, plus identity checks and grouped searches. The default job limit follows the page budget. Productive page types and URL templates can keep using the remaining attempts. A page type or template stops after spending roughly 15% of the budget on attempts with no new evidence. Adjust `--page-limit`, `--job-limit` and `--signal-days` for scope.

Sources for the research method and adapters. [Organization markup](https://developers.google.com/search/docs/appearance/structured-data/organization), [job posting markup](https://developers.google.com/search/docs/appearance/structured-data/job-posting), [Greenhouse](https://docs.greenhouse.io/job-board.html), [Lever](https://github.com/lever/postings-api), [Ashby](https://developers.ashbyhq.com/docs/public-job-posting-api), [Brave Search](https://api-dashboard.search.brave.com/documentation/services/web-search).

## Adjust collection while a run is active

The crawl reads public HTML, follows relevant same-site links, and checks sitemaps and feeds. The sandbox also reads structured job records from inert JSON embedded in a page and from publisher-linked JSON endpoints. Once a job verifies a supported static data layout, the crawl can use it directly for other sitemap-listed jobs on that careers origin. A missing data file leaves the detail page available. The crawl follows same-site pagination and public frames associated with careers pages. Recognized ATS adapters use publisher-linked public boards and can step from a large board summary to selected job details. A JavaScript shell without usable data is recorded as a coverage gap, unless the region runs the renderer (below), which reads it in a browser first. The parser never executes publisher scripts.

The `acquisition` object accepts the following settings on an individual run or the `target` of a managed source.

| Setting | Default | Effect |
| --- | --- | --- |
| `follow_links` | `true` | Expand related pages, feeds, and sitemaps. Set to `false` for a seed-driven crawl. |
| `embedded_data` | `true` | Parse inert application JSON and follow supported data links. |
| `site_adapters` | `true` | Use the recognized ATS board adapters. |
| `registries` | `false` | Look up the verified company's registry identity before the broad crawl. |
| `registry_ids` | `{}` | Supply known identifiers under `wikidata`, `lei`, `cik`, `ein`, or `companies_house`. Conflicting identifiers are reported and withheld from follow-up lookups. |
| `job_board_urls` | `[]` | Prioritize public Greenhouse, Lever, or Ashby boards whose employer attribution the operator has confirmed. The run verifies the company's own website before querying these boards and records the operator-supplied provenance. |
| `identity_fallback_urls` | `[]` | Try up to five operator-confirmed official URLs in order after the primary site cannot establish identity. Requires the company name and primary website. Each alternative follows the same public URL, robots, redirect and parser checks, and the first verified source establishes the profile's domain. Add these in the GTM registration form or send them under `acquisition`. |
| `max_attempts` | `2` | Bound attempts per transiently failing URL to one through four. |
| `retry_delay_seconds` | `0` | Delay between transient retries. `0` waits 5 seconds per attempt made. Publisher `Retry-After` takes precedence if it is longer. |
| `rendered_pages` | `12` standard, `3` deep | Bound script-built HTTPS pages read through the optional renderer. Set `0` to disable rendering. A collection render consumes three page attempts. |
| `allow_partial` | `false` | Let a managed sync publish partial coverage after any number of transient failures if it verified the company. By default it publishes when those failures are at most a fifth of the pages attempted, and otherwise retains the last published revision. Individual runs always expose their partial results. |

Post to `/gtm/runs/{run_id}/control`, call `control_gtm_run`, or run `pheasant gtm control RUN_ID update.yaml`. A control update can set `paused`, patch `acquisition`, adjust `page_limit`, `job_limit`, or the deep run's `excerpt_limit`, add `add_urls`, or requeue `retry_urls` with transient failures and attempts remaining. Apply acquisition changes before collection finishes. A pause takes effect between checkpoints. When `next_step_at` is present, use that Unix timestamp to schedule the next step. An HTTP 429 from a publisher ends collection on that host for the run.

## Registry evidence

Set `acquisition.registries` to `true` for a run or managed target. GTM requires a
Wikidata official-website claim to match the verified company host before using
its identifiers. Multiple items can be joined through shared registry
identifiers. A website is often the official website of more than one item:
microsoft.com is also Windows Mail's, chevron.com also each national
subsidiary's. The crosswalk asks for the items with the most Wikipedia articles
first and keeps the one whose label or alias is the company's name (an alias
counts, so "Novo Nordisk" finds the item labelled "Novo"). A lone item named
as the company plus a qualifier, Wikidata's form for a national subsidiary
("Tyson Foods (United Kingdom)"), is not the company. Known identifiers from
the company or operator can also start source-specific lookups. The evidence report shows the sources tried, record
status and former names, and disagreements in the field alternatives.

- **Wikipedia.** When the Wikidata item (one, or several joined by shared identifiers, with one English article between them) links an English Wikipedia article, its plain text up to the reference sections (at most 24,000 characters) is published under the company's `pages/` as a third-party page, cited with source `external`. The descriptions read it like any other page. It comes from the [MediaWiki API](https://www.mediawiki.org/wiki/API:Main_page), under the registry agent below.
- **A site that will not be read.** When the supplied website refuses every request (HTTP 403 after the careful retry, a robots.txt that disallows `PheasantResearch`, or no answer), registries settle the identity instead: the Wikidata items whose official website is that domain, and the one of them whose label is the company's name when there are several. The identity is then `matched` with evidence `official website on Wikidata`, nothing more is asked of the site, and the profile is built from the registry records and the Wikipedia article. With no such item the company stays `unresolved`, as before.
- **What the Wikidata item states.** The company's item is published as a reference document (cited with source `filing`) holding its description, what it offers (P1056, product or material produced or service provided), its industry (P452), each named by its English label (one more Wikidata request), and the official websites it lists (P856).
- **Other official sites.** Once registries settle, the home page of each official website the item lists on another host of the company's own domain (mortgageadvisors.53.com beside 53.com) is read like a page of the site, ahead of ordinary pages. A listed site on another domain is never read, because the domain is what verifies a site as the company's, and a host's name is never taken as evidence of what the company does: only its pages are.
- Set `PHEASANT_GTM_REGISTRIES=on` on the api and indexer to turn `registries` on for every target that does not set it. Each company is researched once more after the change, because its target changed.
- Registry requests other than EDGAR identify themselves as `PheasantResearch/1.0 (public registry lookup for company research)`, because Wikidata answers a bare product name with HTTP 429. Set `PHEASANT_GTM_REGISTRY_CONTACT` to add the operator's contact (a URL or an email) to that agent, as the [Wikimedia User-Agent policy](https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy) asks.
- A registry that answers HTTP 429, a server error, or nothing in time is asked again, up to twice, after its `Retry-After` (else 20 s, then 60 s; at most 110 s), as a wait in the checkpointed run rather than a sleep; only then is the lookup recorded as unavailable and, for a 429, its host left alone for the rest of the run. A missing record (HTTP 404, no item) is settled at once. Wikidata's query service runs one SPARQL query per lookup and limits how many one client runs together, so at most two run at once from a process, however many companies a catalog researches in parallel.
- Set `PHEASANT_GTM_SEC_USER_AGENT` to the operator's organization and contact email on the process performing EDGAR requests. [SEC developer guidance](https://www.sec.gov/about/developer-resources). A web source whose pages are on sec.gov sends the same contact (or `PHEASANT_SEC_USER_AGENT`, which wins) and no other host ever receives it; without one, SEC answers HTTP 403.
- GLEIF resolves exact LEIs and reports registration status, including lapsed records. [GLEIF API](https://www.gleif.org/en/lei-data/gleif-api/).
- Set `PHEASANT_GTM_COMPANIES_HOUSE_API_KEY` on the process performing Companies House lookups. [Companies House API](https://developer-specs.company-information.service.gov.uk/companies-house-public-data-api/reference/company-profile/company-profile).
- Set `PHEASANT_GTM_IRS_EO_BMF` to a local IRS CSV extract and `PHEASANT_GTM_IRS_990_DIRECTORY` to a directory of public full Form 990 XML files named by their nine-digit EIN, such as `123456789.xml`. GTM verifies the return's EIN and fiscal period before using its figures. [IRS EO BMF extracts](https://www.irs.gov/charities-non-profits/exempt-organizations-business-master-file-extract-eo-bmf) and [Form 990 series downloads](https://www.irs.gov/charities-non-profits/form-990-series-downloads).
- The IRS master file supplies the filing address and can supply the dated Form 990 or 990-EZ revenue amount. A full return takes precedence. [IRS master file field definitions](https://www.irs.gov/pub/foia/ig/tege/eo-info.pdf#page=6).

The evidence report can also include a shortlist of broad 2022 NAICS codes.
With review and decisions enabled, the region's selected Decisions model can
propose one of those codes or abstain. A catalog sync asks the describer's
judge (ms-decision-1) this question even though it asks no other review
question. A proposal at 0.9 or above becomes the
company's classification with `source: proposed` and that probability as its
confidence. Reported and operator-supplied codes retain precedence.

## Research playbooks, seller profiles, and technology watch lists

Set these keys on the research target in HTTP or MCP, or provide them as YAML
or JSON through `pheasant gtm start --research-inputs`. The registration form
also accepts these inputs as JSON.

| Key | What it controls |
| --- | --- |
| `industry_pack` | Select an industry playbook by id (`GET /gtm/playbooks`, MCP `list_gtm_playbooks`). There is one per NAICS sector (`agriculture`, `energy_and_mining`, `construction`, `manufacturing`, `wholesale_distribution`, `retail`, `transportation_logistics`, `technology_media`, `financial_services`, `real_estate`, `professional_services`, `business_services`, `education`, `healthcare`, `arts_entertainment`, `hospitality_food`, `other_services`, `public_sector`) and three narrower ones (`utilities`, `aviation` with its technology watch list, `public_company`). When the key is omitted, GTM picks the playbook whose NAICS prefix matches the company's code most specifically, else the first whose keywords the industry names, else `public_company` for a listed company. A playbook's slot terms add to the default evidence terms rather than replacing them, so a playbook never finds less than none. |
| `playbook` | Supply a name, version, optional field definitions, and slot-specific search terms and source requirements. |
| `seller_profile` | Supply a name, offering, and criteria for needs, ICP fit, or disqualification. Each criterion supplies evidence terms and a discovery question. A buyer role is a hypothesis supplied by the seller profile. |
| `watch_list` | Supply technology names, aliases, positive and negative context, a category, and optional external catalog IDs. Unresolved aliases can be sent to the region's configured Decisions model when review and decisions are enabled. |
| `dns_signals` | Check public TXT and SSO CNAME records on the verified domain. DNS routing and verification remain separate from company usage evidence. [DNS resolver API](https://developers.google.com/speed/public-dns/docs/doh). |

Operator-installed catalog snapshots are optional. Set
`PHEASANT_GTM_ONET_TECHNOLOGIES` to the O*NET Technology Skills or Software Skills
tab-delimited file, or set `PHEASANT_GTM_WIKIDATA_SOFTWARE` to a Wikidata
`wbgetentities` JSON snapshot containing software items. Keep the snapshot's
version and provenance with generated reports. The O*NET data is provided by
the U.S. Department of Labor under its database license. Wikidata structured
data is available under CC0. [O*NET database license](https://www.onetcenter.org/license_db.html)
and [Wikidata licensing](https://www.wikidata.org/wiki/Wikidata:Licensing).

### Technology coverage

Named technologies come from a built-in catalog of about 6,600 technologies in 58 families, in two tiers:

- **Core** (about 1,050 products and 190 practices) is curated. Each spelling has its own case and context rules.
- **Extended** (about 5,350 products) is built from the [O*NET 31.0](https://www.onetcenter.org/database.html) software catalog. It keeps named products and drops generic descriptions such as "contract tracking software" or "3D printing software". Every extended spelling is matched as written. A one-word extended name, such as "Clarizen", counts only next to software context such as "software", "platform" or "experience with".

The product families include:

- languages, data and analytics, databases, scientific and statistical computing, optimization, simulation;
- ERP, accounting, finance and planning, supply chain planning and design, WMS, TMS, warehouse automation, MES, SCADA, PLM, CAD, CRM, HR, recruiting;
- integration platforms (Boomi, MuleSoft, Workato, SnapLogic, webMethods, SAP Integration Suite and others);
- office, collaboration, design and media, project management, document management, learning, legal and compliance, IT operations, geospatial and aviation software;
- cloud services (AWS, Azure, Google Cloud and others), delivery, security;
- AI and machine learning libraries, AI models and providers (GPT, Claude, Gemini, Llama, Mistral, Cohere, DeepSeek, Qwen and more), agent frameworks and LLM tooling, and AI evaluation, observability and guardrail tools.

The extended tier includes information from the O*NET 31.0 Database by the U.S. Department of Labor, Employment and Training Administration (USDOL/ETA). It is used under the [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) license. O*NET® is a trademark of USDOL/ETA. Pheasant has modified all or some of this information: it kept named products, derived display names and spellings, and mapped O*NET categories to Pheasant families. USDOL/ETA has not approved, endorsed, or tested these modifications. The attribution and the list of changes are also in `technology_catalog_extended.json` and in every catalog listing.

Practices are methods and architectures, marked `kind: practice`. They cover:

- **Data architecture and management:** data mesh, lakehouse, medallion architecture, lake database, semantic layer, ontology and knowledge graph, data governance, master data management, lineage and data contracts.
- **Software architecture and engineering:** domain-driven design, event sourcing, CQRS, GitOps, SRE and platform engineering.
- **Statistical and machine learning methods:** gradient boosting, neural networks, LSTM, regression, clustering, Bayesian methods and forecasting.
- **Optimization methods.**
- **Generative AI techniques and agent patterns:** RAG, fine-tuning, LoRA, ReAct, multi-agent orchestration and human-in-the-loop.
- **AI evaluation, safety and governance:** LLM-as-a-judge, red teaming, benchmarks, explainability and the NIST AI RMF.
- **ML and LLM operations.**

Practices show how mature a company's data, software and AI work is, with the same cited evidence as products. A practice category is related to, never narrower than, the product categories it describes. So a data mesh alone does not make a company a named user of a data product.

Spellings that are also ordinary words, initials or another trade's acronym count only with corroborating context next to them. Examples include R, C, SAS, Swift, pandas, Greenhouse, Packer, Helm, Python, Rust, Airflow, Angular, CNN, DOE, MDM, RAG, SLM, ETL and fine-tuning. None of these is technology: R&D, John R. Smith, "(NYSE: R)", Appendix C, SAS the airline, a garden greenhouse, the Packer Pantry, rust-resistant steel, a DOE grant, RAG status reporting, selective laser melting (SLM) and fine-tuning a process.

Three more channels add named technology. Website markup is scanned for about 70 platforms, including inline tag-manager and pixel snippets. The job board serving a verified posting is recorded as a hiring platform the employer runs: Workday, iCIMS, Greenhouse, Lever, SmartRecruiters, Oracle Recruiting, SuccessFactors and others. Watch lists and operator-supplied O*NET or Wikidata snapshots add names outside the catalog.

#### Select families and technologies

By default a run looks for every technology in both tiers. To narrow it, set `technologies` on the request. The fields apply in this order:

1. `tiers` (`core`, `extended`) and `kinds` (`product`, `practice`) set the starting set.
2. `families` keeps only those families, including their narrower families. Leave it empty to keep every family. `exclude_families` then removes families.
3. `include` adds named technologies, whatever their family or tier.
4. `exclude` removes named technologies.

A family is a category ID, label or alias from the taxonomy, such as `wms`, `ERP` or `Data & analytics`. A technology is any catalogued name or spelling, such as `Dell Boomi`. Unknown families and names are refused, and so is a selection that leaves nothing to look for. Watch lists are never filtered.

```json
"technologies": {
  "tiers": ["core"],
  "families": ["wms", "ipaas", "erp"],
  "include": ["Alteryx"],
  "exclude": ["SAP Business One"]
}
```

A technology that is not selected is not matched, and it does not hide a shorter selected spelling. For example, excluding Azure Machine Learning still finds Azure in "Azure Machine Learning". The run records the selection's digest and what it named under `research_inputs.technology_selection`. Coverage marks a category with nothing selected as `not_selected`.

Browse the catalog with `GET /gtm/technologies` or `list_gtm_technologies`. With no arguments, it lists each family with its core and extended counts and some examples. With `family`, it lists that family's technologies, core first, with their spellings, tier and kind. Filter with `tier`, `kind` and `query` (a substring of a name or spelling), and page with `limit` (up to 500) and `offset`. In GTM, **Technologies to look for** offers the same choices.

Matching cost grows with the words on a page, not with the size of the catalog. Each word is looked up in an index of spellings keyed by their first word, and only the spellings that start with that word are tried. On one core, the full catalog reads a 128,000-passage crawl in 13–20 seconds, against 7–12 seconds for the core tier alone, which has a fifth as many names.

Every company profile carries `technology_coverage`, and the published Markdown has a **Technology coverage** section. Each category answers one of five ways:

| Status | Meaning |
| --- | --- |
| `named` | A catalogued product is linked to the company. Each one lists its pages with their content sha256 and relation. |
| `category_only` | The company's own pages or postings name the category, such as "our ERP system" or "optimization models", but no product. The matched term and page digest are kept. |
| `searched_not_found` | Pages that could have answered were read and none did. `searched` gives how many. |
| `not_scanned` | Nothing that could answer was read. This is a crawl gap, not a finding. |
| `not_selected` | The request's technology selection left out every technology in the category, so the run did not look. |

`basis` counts what was read by kind: official pages, job postings, filings, news, other pages and pages scanned for website markup. A third party writing about another company does not count as a mention. Coverage carries no fetch times, so re-reading unchanged pages publishes the same revision. The observation ledger records when each page was checked.

The analyst evidence report includes description slots, relation-typed
technology edges, and coverage by section. It records the cited passage,
source class, dates, and passage offsets where the evidence is literal page
text. Company intent and website visits are unavailable from public sources.
Changes to an enrichment field's evidence or criteria invalidate that field's
cached draft.

## Offline quality checks and catalog review

Export a report with `pheasant gtm report RUN_ID --evidence --output report.json`.
Run `pheasant gtm evaluate report.json labels.json` against a frozen, labeled
snapshot. Labels name the snapshot, field, value, citation URL, and optional
literal quote or technology relation. The scorer reports field precision and
recall, citation precision, and correct values per fetch. It also reports how
many reference facts had an admitted source and measures extraction recall
over that subset. Supply measured
inference spend with `--model-cost` to calculate cost per correct value.

Run `pheasant gtm catalog-candidates report1.json report2.json report3.json` to
review ambiguous aliases found at three or more distinct companies. A reviewed
entry can be added to a watch list or an operator-installed catalog.

## Inspect stored results and token usage

Use `/gtm/runs/{run_id}/persistence`, `inspect_gtm_persistence`, or `pheasant gtm persistence RUN_ID` for checkpoint bytes, parsed document counts, candidate counts, acquisition outcomes, and token usage. The evidence download includes the saved normalized documents and per-URL task state. A managed collection's evidence download also includes the exact `company-context.md` and the snapshot size. The state store keeps normalized parser output and, for collection resyncs, a reusable parser cache. It does not keep original response bodies.

Deterministic acquisition and extraction use zero model tokens. Hosted review and Decisions usage is recorded separately by stage, model, input, output, cached input and reasoning tokens when the provider reports them. A `null` means the total is unknown. Cached input and reasoning counts are breakdowns and should not simply be added to the input and output totals. IDE-agent tokens and optional indexing-embedding usage are metered outside the GTM run. Each hosted review batch requests up to 2,200 reply tokens within the selected model's limits. Reasoning models can use Pheasant's shared reasoning allowance. Actual usage depends on the selected passages and the provider response.

## Add fields and dependencies

Pass a YAML or JSON array as `--fields`, or use the HTTP request's `fields` array. Each entry needs a `key` and a `definition`. A custom key adds a field. A default key replaces that field's complete specification for the run. The effective catalog is stored at creation.

- `type` supports `text`, `integer`, `number`, `boolean`, `url`, `date`, and `enum`. For an enum, list allowed `options`.
- `labels` enables deterministic extraction from a publisher's literal `Label: value` rows. `keywords` focuses discovery and review. Definition and key terms guide review when explicit keywords are absent.
- `sources` restricts evidence to `official`, `jobs`, `news`, `filing`, or `external`. `max_age_days` sets a freshness window and `min_origins` requires corroboration across publisher origins.
- `applies_when` lists typed `field` and `equals` pairs. Each condition must pass. A missing or conflicting dependency blocks the field. A resolved dependency with a different value makes the field inapplicable. The default ticker field requires positive public-company status.
- `derive_from` with ordered `bands` derives a single enum from a resolved integer. The default employee range uses this policy. Dependency cycles are rejected before a run starts.
- `multiple` returns distinct values and their evidence. `inference` allows hypotheses with source quotes and required context. Use `hubspot` for a verified internal property name where a CRM projection is appropriate.

See [custom field examples](../../examples/gtm-research/fields.yaml). The catalog is based on [HubSpot's default company properties](https://knowledge.hubspot.com/properties/hubspot-crm-default-company-properties). Check actual internal names, allowed enum values, and writable properties with the [HubSpot Properties API](https://developers.hubspot.com/docs/api-reference/legacy/crm/properties/guide) before using the preview for import.

## IDE and hosted model review

The [IDE skill](../../examples/gtm-research/gtm-research/SKILL.md) orchestrates the CLI through its structured responses. For analyst review, export `pheasant gtm review-packet RUN_ID --evidence --output review.json`. Submit observations with `apply-review`. Each object has `field`, `value`, `passage_id`, `quote`, and optional `context`. The quote must appear in the selected passage and factual values must be present in the text. The tool records accepted, rejected, and duplicate counts.

Enable automatic review with `--review` or `review: true`. GTM uses Pheasant's default chat model and shared credential resolution, including region connections and Foundry managed identity. Choose another catalog ID with `--model` or `model` where `models.selectable` permits it. The same model list is available from the Models API and the `list_models` MCP tool. Review sends selected public passages through a bounded, tool-free completion.

Pass `--review --decisions` or set both flags in the request to use the region's Decisions model. Choose another permitted catalog ID with `--decision-model` or `decision_model`. The region's `assistant.decisions.mode` governs whether the classifier can reorder passages. Field admissibility stays in code, and deterministic ranking remains available when the classifier is unavailable.

## HTTP workflow

Use the existing Pheasant API bearer token. Contributor or Admin permissions allow start, step, evidence download, and review submission. Requests are scoped to their authenticated principal and region. The local operator CLI can inspect region runs by ID.

| Method and path | Result |
| --- | --- |
| `POST /gtm/runs` | Creates a run and returns its ID. Body accepts `company`, `website`, `urls`, `fields`, the run flags, and optional shared model IDs. |
| `GET /gtm/runs/{run_id}` | Current phase, lease, document counts, progress and latest issue stage. |
| `POST /gtm/runs/{run_id}/step` | Advances one operation. A concurrent worker receives HTTP 409. An unavailable sandbox returns HTTP 503 and preserves the checkpoint. |
| `POST /gtm/runs/{run_id}/control` | Pauses or resumes a run and changes collection settings or URLs. |
| `GET /gtm/runs/{run_id}/persistence` | Returns storage counts, acquisition outcomes, and measured provider token usage. |
| `GET /gtm/runs/{run_id}/report` | Structured summary for clients that can take actions. |
| `GET /gtm/runs/{run_id}/evidence` | Full profile, URL tasks, and stored parser output as a JSON attachment containing untrusted publisher text. |
| `GET /gtm/runs/{run_id}/review` | Opaque passage and source IDs for a completed run. |
| `POST /gtm/runs/{run_id}/review` | Validates reviewed observations and saves them as proposals. |

A calling workflow starts once, stores the run ID, calls `step` until the phase is `complete`, and reads the report. Step calls can be resumed after failures. A completed report can contain missing fields or unresolved identity. `page_limit`, `job_limit`, `signal_days`, `search`, `review`, and `decisions` have the same semantics as the CLI. The endpoints preview data for HubSpot and perform no CRM writes.

The corresponding MCP tools for individual runs are `start_gtm_run`, `step_gtm_run`, `control_gtm_run`, `get_gtm_run`, `inspect_gtm_persistence`, and `get_gtm_report`.

## Exa search for GTM

When the knowledge base's `providers` include `exa` and the workspace allows the `gtm` feature, GTM searches go through Exa first (logged with feature `gtm`). News queries send exact published-date windows with `category: news`; identity queries send `category: company`. Results are still leads: GTM reads and attributes every page itself, and SearXNG-only runs send the same requests as before. See [Exa](exa.md).
