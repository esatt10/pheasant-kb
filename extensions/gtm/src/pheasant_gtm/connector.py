"""A managed company source, driven by the ordinary Pheasant sync engine."""

from __future__ import annotations

import contextvars
import json
import logging
import os
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import partial
from hashlib import sha256
from threading import Lock

from pheasant import cancel_scope
from pheasant.sync.connectors import (
    ConnectorHealth,
    ConnectorItem,
    ConnectorPayload,
    ConnectorUnavailable,
    SourceConnector,
)
from pheasant_gtm import (
    catalog_activity,
    enrichment,
    field_report,
    native_description,
    observations,
    offerings,
    presentation,
    research_service,
    runbook,
    telemetry,
    web_archive,
    web_search,
    workflow,
)
from pheasant_gtm import catalog_store as gtm_catalog
from pheasant_gtm import collection_store as gtm_collections
from pheasant_gtm.catalog import MAX_RESEARCH_LIMIT, Request, ordered_fields
from pheasant_gtm.context import (
    SOURCES_DOCUMENT,
    curated,
    field_results,
    markdown,
    sources_markdown,
)
from pheasant_gtm.plugin import SOURCE_TYPE
from pheasant_gtm.render import renderer as configured_renderer
from pheasant_gtm.runtime import IsolationUnavailable, reuse_parsed
from pheasant_gtm.sources import FetchError, fetch

DOCUMENT = gtm_catalog.DOCUMENT
logger = logging.getLogger(__name__)
#: Follow-up passes one crawl's pages get before GTM stops waiting for them to
#: be indexed (an unreadable page, an index that refuses them).
DESCRIBE_ATTEMPTS = 3
#: A refresh that verified its company still publishes when no more than this
#: share of the pages it attempted kept failing transiently (timeouts, 5xx)
#: after their retries. A large site seen from a datacentre network always has
#: a few; one of them used to fail the whole company on every pass. Such a page
#: keeps its earlier approved copy, and its error stays in the report.
TRANSIENT_SHARE = 0.2
_BUDGET_LOCK = Lock()


def report_version() -> str:
    """What a published report was derived by: the report's own shape and the
    describer that answers its narrative fields. A publication stamped with
    another is republished on the catalog's next incremental sync, which asks
    the fields again, so a new describer reaches every company at once rather
    than at each one's next scheduled refresh."""

    return f"{field_report.VERSION}+native.{native_description.VERSION}"


def tolerable(failed_reads: set[str], run: dict) -> bool:
    """Whether a verified refresh's unresolved transient reads are few enough."""

    attempted = {task["url"] for task in run["tasks"] if task["attempts"]}
    return len(failed_reads) <= int(TRANSIENT_SHARE * len(attempted))


CATALOG_WORKERS = "PHEASANT_GTM_CATALOG_WORKERS"
#: Read the public registries for every target that does not set
#: `acquisition.registries` itself.
REGISTRIES_ENV = "PHEASANT_GTM_REGISTRIES"


def catalog_workers() -> int:
    """Companies researched at once in one catalog sync (1-16, default 4)."""
    try:
        return max(1, min(16, int(os.environ.get(CATALOG_WORKERS) or 4)))
    except ValueError:
        return 4


def _target_key(target: Request, *, broad_only: bool = False) -> str:
    # A disabled offering crawl hashes exactly like a pre-upgrade target.
    exclude = {
        key
        for key in ("product_page_limit", "product_urls")
        if broad_only or not getattr(target, key)
    }
    return sha256(
        target.model_dump_json(
            exclude={
                **dict.fromkeys(exclude, True),
                "enrichment": True,
                "excerpt_limit": True,
                "fields": {"__all__": {"rich_text"}},
                **(
                    {"acquisition": {"registries", "registry_ids"}}
                    if not target.acquisition.registries
                    else {}
                ),
            }
        ).encode()
    ).hexdigest()


def effective_target(state, settings: dict, seeds: list[str]) -> Request:
    config = dict(settings.get("target") or {})
    claim = settings.get("input_source")
    if claim:
        row = state.get_source(claim)
        if not row or row["type"] != "web_collection" or not row["enabled"]:
            raise ValueError("GTM input source must be an enabled web collection")
        seeds = [*seeds, *json.loads(row["config_json"]).get("urls", [])]
    config["urls"] = list(dict.fromkeys(seeds))[:MAX_RESEARCH_LIMIT]
    config["review"], config["decisions"] = False, False
    if os.getenv(REGISTRIES_ENV, "").strip().lower() in {"1", "on", "true"}:
        # A region that reaches the public registries reads them for every
        # target that does not say otherwise: Wikidata, Wikipedia, EDGAR and
        # GLEIF, and through them a company whose own site refuses crawlers.
        config["acquisition"] = {"registries": True, **(config.get("acquisition") or {})}
    return Request.model_validate(config)


class GTMConnector(SourceConnector):
    connector_type = SOURCE_TYPE
    # The sensitive content guard keeps a company's business contact details
    # (its own email addresses, phone numbers, offices, named business
    # contacts) where it would otherwise flag or hold them: they are what a
    # GTM catalog exists to find. Secrets and identifiers are never excepted.
    content_guard_exception = "business_contact"
    complete_listing = True

    @property
    def catalog(self) -> bool:
        return bool((self.source.extension_settings or {}).get("catalog"))

    def _web_search(self):
        """The region's web search for this source's knowledge base, or why none."""
        from pheasant.registry.kb_names import owner_of

        config = getattr(self, "region_config", None)
        configured = getattr(config, "knowledge_base_id", None) or ""
        return web_search.for_knowledge_base(
            config, getattr(self, "state", None), owner_of(self.source.name, configured) or None
        )

    def _target(self) -> Request:
        settings = self.source.extension_settings
        if settings is None:
            raise ConnectorUnavailable("Register a GTM target before syncing this source")
        try:
            return effective_target(self.state, settings, self.source.urls)
        except ValueError as exc:
            raise ConnectorUnavailable(
                "GTM collection target or linked URL list is invalid"
            ) from exc

    def list_items(self) -> list[ConnectorItem]:
        if self.catalog:
            return self._catalog_items()
        target = self._target()
        self._snapshot = self._redescribed(target) or self._collect(target)
        pages = self._page_items(self._snapshot["web_pages"])
        archived = observations.history(self.state, self.source.name).get("", [])
        sources = self._snapshot.get("sources_markdown")
        return [
            *pages,
            *self._research_links(
                self._snapshot["profile"]["source_outcomes"], self._snapshot["web_pages"]
            ),
            *self._history_items(archived, None),
            ConnectorItem(
                identity=f"gtm:{self.source.name}:{DOCUMENT}",
                relative_path=DOCUMENT,
                uri=target.website or f"gtm:{self.source.name}",
                mime_type="text/markdown",
                sha256=self._snapshot["revision"],
                size_bytes=len(self._snapshot["markdown"].encode("utf-8")),
            ),
            *(
                [
                    ConnectorItem(
                        identity=f"gtm:{self.source.name}:{SOURCES_DOCUMENT}",
                        relative_path=SOURCES_DOCUMENT,
                        uri=f"gtm:{self.source.name}/{SOURCES_DOCUMENT}",
                        mime_type="text/markdown",
                        sha256=sha256(sources.encode("utf-8")).hexdigest(),
                        size_bytes=len(sources.encode("utf-8")),
                        metadata={"sources_document": True},
                    )
                ]
                if sources and self._allows_relative_path(SOURCES_DOCUMENT)
                else []
            ),
        ]

    def _page_items(self, pages: dict, company: str | None = None) -> list[ConnectorItem]:
        return [
            item
            for item in web_archive.items(pages, self.source.name, company)
            if self._allows_relative_path(item.relative_path)
        ]

    def _history_items(self, rows: list[dict], company: str | None) -> list[ConnectorItem]:
        return [
            item
            for item in observations.items(rows, self.source.name, company)
            if self._allows_relative_path(item.relative_path)
        ]

    def _research_links(
        self, outcomes: list[dict], pages: dict, company: str | None = None
    ) -> list[ConnectorItem]:
        item = web_archive.link_index(outcomes, pages, self.source.name, company)
        return [item] if item and self._allows_relative_path(item.relative_path) else []

    def _catalog_items(self) -> list[ConnectorItem]:
        name = self.source.name
        republished = []
        # With the research service on, an incremental pass only indexes what
        # the service has already collected and described (`research_service`):
        # the writer is never held for a crawl or a model call.
        elsewhere = research_service.handles(self.sync_mode)
        if elsewhere and self.sync_mode in {"full", "repair"}:
            # Every company is researched again, by the service; this pass
            # re-indexes what is published now and returns the writer.
            gtm_catalog.request_all(self.state, name)
        if self.sync_mode == "incremental" and not elsewhere:
            # Companies the last pass admitted pages for, now indexed: their
            # descriptions are answered from the index without collecting.
            outdated = [
                *gtm_catalog.describe_pending(self.state, name),
                *gtm_catalog.outdated_reports(self.state, name, report_version()),
            ]
            for row in {row["company_id"]: row for row in outdated}.values():
                cancel_scope.check()
                if self.republish(row):
                    republished.append(row["company_id"])
        due = (
            []
            # A follow-up pass describes; collecting waits for the next pass.
            if getattr(self, "following_up", False) or elsewhere
            else gtm_catalog.due(
                self.state, name, time.time(), refresh_all=self.sync_mode in {"full", "repair"}
            )
        )
        failures: dict[str, str] = {}
        catalog_activity.plan(
            self.state, name, [row["company_id"] for row in due], self.activity_runner
        )
        workers = min(catalog_workers(), len(due)) or 1
        progress = self.listing_progress
        if progress and workers > 1:
            lock = Lock()

            def serialized(*args, **kwargs):
                with lock:
                    progress(*args, **kwargs)

            self.listing_progress = serialized
        try:
            if workers == 1:
                for index, row in enumerate(due, start=1):
                    cancel_scope.check()
                    if error := self._research_company(row, index, len(due)):
                        failures[row["company_id"]] = error
            else:
                # Companies are independent: each run reads its own sites and
                # checkpoints its own row. Shared hosts are paced in sources.
                with ThreadPoolExecutor(workers, thread_name_prefix="gtm-company") as pool:
                    futures = {
                        pool.submit(
                            contextvars.copy_context().run,
                            self._research_company,
                            row,
                            index,
                            len(due),
                        ): row["company_id"]
                        for index, row in enumerate(due, start=1)
                    }
                    try:
                        for future in as_completed(futures):
                            if error := future.result():
                                failures[futures[future]] = error
                    except BaseException:
                        pool.shutdown(wait=True, cancel_futures=True)
                        raise
        finally:
            self.listing_progress = progress
        failed = [row["company_id"] for row in due if row["company_id"] in failures]
        failures = {company: failures[company] for company in failed}
        self.listing_details = {
            "gtm_catalog": {
                "attempted": len(due),
                "attempted_company_ids": [row["company_id"] for row in due],
                "failed_company_ids": failed,
                "failures": failures,
                "republished_company_ids": republished,
            }
        }
        inventories = gtm_catalog.archive_inventory(self.state, name)
        archived = observations.history(self.state, name)
        items = []
        for row in gtm_catalog.listings(self.state, name):
            company = row["company_id"]
            pages, outcomes = inventories.get(company, ({}, []))
            items.extend(self._page_items(pages, company))
            items.extend(self._research_links(outcomes, pages, company))
            items.extend(self._history_items(archived.get(company, []), company))
            if not self._allows_relative_path(gtm_catalog.path(company)):
                continue
            items.append(
                ConnectorItem(
                    identity=f"gtm:{name}:{company}",
                    relative_path=gtm_catalog.path(company),
                    uri=f"gtm:{name}/{company}",
                    mime_type="text/markdown",
                    sha256=row["revision"],
                    metadata={"company_id": company},
                )
            )
            sources_path = f"{company}/{SOURCES_DOCUMENT}"
            if row.get("sources_sha256") and self._allows_relative_path(sources_path):
                items.append(
                    ConnectorItem(
                        identity=f"gtm:{name}:{company}:{SOURCES_DOCUMENT}",
                        relative_path=sources_path,
                        uri=f"gtm:{name}/{sources_path}",
                        mime_type="text/markdown",
                        sha256=row["sources_sha256"],
                        metadata={"company_id": company, "sources_of": row["revision"]},
                    )
                )
        return items

    def republish(self, row: dict) -> bool:
        """Publish ``row`` again from the pages it already holds (no collecting)."""

        settings = json.loads(row["settings_json"])
        try:
            target = effective_target(self.state, settings, settings["urls"])
        except ValueError:
            return False
        snapshot = json.loads(row["state_json"])["snapshot"]
        if snapshot.get("target_key") != _target_key(target):
            return False
        return self._publish(row, settings, target, snapshot)

    #: Who researches, as the GTM page names it (`research_service` sets its own).
    activity_runner = "sync"

    def _research_company(self, row: dict, index: int, total: int) -> str | None:
        """Research and publish one catalog company. Returns its failure, if any.

        What it is doing is recorded as it goes (`catalog_activity`), and a stop
        asked for meanwhile ends it at its next step with its checkpoint kept."""

        cancel_scope.check()
        name, company = self.source.name, row["company_id"]
        if not catalog_activity.begin(self.state, name, row, self.activity_runner):
            return None  # stopped and skipped before it started
        outcome, error = "interrupted", None
        try:
            error, published = self._research(row, index, total)
            outcome = "failed" if error else "published" if published else "unchanged"
            return error
        except catalog_activity.ResearchStopped:
            outcome = "stopped"
            # Checked, as a finished company is: the next refresh resumes it.
            gtm_catalog.checked(self.state, name, row, time.time())
            return None
        except BaseException as exc:
            error = str(exc)[:300] or type(exc).__name__
            raise
        finally:
            catalog_activity.end(self.state, name, company, outcome, error)

    def _research(self, row: dict, index: int, total: int) -> tuple[str | None, bool]:
        """Research one company: its failure, if any, and whether it published."""

        name = self.source.name
        company = row["company_id"]
        if self.listing_progress:
            self.listing_progress("researching", index - 1, total, company)
        settings = json.loads(row["settings_json"])
        try:
            target = effective_target(self.state, settings, settings["urls"])
            snapshot = None
            if (
                row["requested_at"]
                and settings.get("enrichment_refresh")
                and self.sync_mode == "incremental"
            ):
                previous = json.loads(row["state_json"]).get("snapshot") or {}
                if previous.get("target_key") == _target_key(target) and "web_pages" in previous:
                    snapshot = previous
            if snapshot is None:
                snapshot = self._collect(
                    target,
                    row=row,
                    catalog_progress=(index - 1, total),
                    product_refresh=bool(row["requested_at"] and settings.get("product_refresh")),
                )
        except (ValueError, ConnectorUnavailable) as exc:
            if isinstance(exc.__cause__, IsolationUnavailable):
                raise
            if not isinstance(exc, ConnectorUnavailable):
                record = json.loads(row["state_json"] or "{}")
                gtm_catalog.checkpoint(
                    self.state,
                    name,
                    row,
                    {
                        **record,
                        "failed": True,
                        "failure": {
                            "at": time.time(),
                            "reason": "invalid_target",
                            "error": str(exc)[:500],
                        },
                    },
                )
            # Keep the prior publication and allow other companies to proceed.
            gtm_catalog.checked(self.state, name, row, time.time(), failed=True)
            return str(exc)[:300], False
        catalog_activity.stage(self.state, name, company, "describe")
        if catalog_activity.stopping(self.state, name, company):
            raise catalog_activity.ResearchStopped(company)
        if self._publish(row, settings, target, snapshot, progress=(index - 1, total)):
            gtm_catalog.checked(self.state, name, row, time.time())
            return None, True
        return None, False

    def _escalations(self, policy) -> native_description.Budget:
        """One budget per pass, shared by every company the pass describes."""

        with _BUDGET_LOCK:
            budget = getattr(self, "_escalation_budget", None)
            if budget is None:
                budget = native_description.Budget(policy.max_escalations)
                self._escalation_budget = budget
            return budget

    def _searcher(self, policy):
        if not (policy.enabled and policy.native and self.region_searcher is not None):
            return None
        try:
            return self.region_searcher()
        except Exception:  # noqa: BLE001 - the packet writer still describes it
            logger.warning("GTM could not open the region's search", exc_info=True)
            return None

    def _classify(
        self, target: Request, report: dict, pages: dict, snapshot: dict, company_id: str | None
    ) -> dict | None:
        """The industry answered from the company's indexed folder, or ``None``
        to publish the research workflow's (`native_description.classify`)."""

        if native_description.has_stated_classification(report):
            return None
        searcher = self._searcher(target.enrichment)
        if searcher is None:
            return None
        try:
            kept = native_description.classify(
                self.region_config,
                self.state,
                searcher,
                target.enrichment,
                report,
                pages,
                snapshot.get("classification_cache") or {},
                source=self.source.name,
                company_id=company_id,
            )
        except Exception:  # noqa: BLE001 - the research workflow's classification stands
            logger.warning("GTM could not classify %s from the index", company_id, exc_info=True)
            return None
        if kept is None:
            return (snapshot.get("classification_cache") or {}).get("classification")
        snapshot["classification_cache"] = kept
        return kept.get("classification")

    def _describe(
        self,
        target: Request,
        fields: list,
        report: dict,
        profile: dict,
        pages: dict,
        snapshot: dict,
        company_id: str | None,
    ) -> dict | None:
        """The narrative fields answered from the index (`native_description`).

        Returns what to publish for them, or ``None`` for the packet writer alone.
        """

        policy = target.enrichment
        previous = snapshot.get("native_cache") or None
        searcher = self._searcher(policy)
        if searcher is None:
            snapshot.pop("describe_pending", None)
            return None
        native = native_description.describe(
            self.region_config,
            self.state,
            searcher,
            policy,
            fields,
            report,
            profile,
            pages,
            previous or {},
            source=self.source.name,
            company_id=company_id,
            budget=self._escalations(policy),
        )
        if native is None:
            # Pages this pass admits are indexed when it commits, so they are
            # answered on the pass the engine runs next. Until then the last
            # answers stand, or the packet writer describes it.
            attempts = int(snapshot.get("describe_pending") or 0)
            if attempts >= DESCRIBE_ATTEMPTS:
                logger.warning(
                    "GTM %s/%s: pages still not indexed after %d passes; described without them",
                    self.source.name,
                    company_id or "",
                    attempts,
                )
                snapshot.pop("describe_pending", None)
                return previous
            snapshot["describe_pending"] = attempts + 1
            self.follow_up = True
            return previous
        snapshot.pop("describe_pending", None)
        snapshot["native_cache"] = native
        return native

    @telemetry.refresh("describe")
    def _projection(
        self,
        target: Request,
        snapshot: dict,
        overrides: dict | None = None,
        company_id: str | None = None,
    ) -> tuple[dict, dict, dict]:
        fields = ordered_fields(target)
        report, pages = snapshot["profile"], snapshot["web_pages"]
        documents = [
            doc
            for doc in web_archive.research_documents(report, pages, snapshot.get("parsed"))
            if doc.acquisition != "regulatory"
        ]
        previous_passages = report.get("related_passages", {})
        index = runbook.PassageIndex(documents)
        passages = workflow.retrieve_field_passages(
            index,
            [
                field
                for field in fields
                if target.excerpt_limit is not None
                or not previous_passages
                or field.key in runbook.PROFILE_FIELDS
            ],
            report["fields"],
            report["as_of"],
            excerpt_limit=target.excerpt_limit,
        )
        if target.excerpt_limit is not None:
            previous_passages = {}
            by_kind = Counter(
                row["kind"]
                for row in report["source_outcomes"]
                if row["attributed"] and not row["quarantined"]
            )
            report = {
                **report,
                "research": {
                    **report.get("research", {}),
                    "documents": sum(by_kind.values()),
                    "documents_by_kind": dict(by_kind),
                    "passages": len(index.passages),
                    "fields_searched": len(passages),
                    "fields_with_passages": sum(bool(rows) for rows in passages.values()),
                    "excerpt_limit": target.excerpt_limit,
                    "excerpts": sum(map(len, passages.values())),
                },
            }
        report = {
            **report,
            "related_passages": {
                **{key: rows for key, rows in previous_passages.items() if key not in passages},
                **{key: rows for key, rows in passages.items() if rows},
            },
        }
        inventory, offering_traces = offerings.inventory(
            documents, report["website"], report.get("company") or target.company
        )
        if (answered := self._classify(target, report, pages, snapshot, company_id)) is not None:
            report = {**report, "classification": answered}
        profile = curated(fields, report, target.company, pages, inventory, overrides)
        thin = enrichment.too_little_evidence(pages) if target.enrichment.enabled else None
        if thin is not None:
            # Nothing was read to cite: the deterministic profile is published, saying why.
            native, result = None, thin
            snapshot.pop("describe_pending", None)
            snapshot.pop("native_cache", None)
        else:
            native = self._describe(target, fields, report, profile, pages, snapshot, company_id)
            answered = set((native or {}).get("fields", ()))
            result = enrichment.enrich(
                self.region_config,
                self.state,
                target.enrichment,
                [spec for spec in fields if spec.key not in answered],
                report,
                profile,
                pages,
                snapshot.get("enrichment_cache", {}),
            )
        snapshot["enrichment_cache"] = result
        enrichment.apply(profile, enrichment.combined(result, native))
        if thin is None and (low := enrichment.low_evidence(pages)):
            # Described from what little was read, and saying so.
            profile["enrichment"].update(low)
        if thin is None:
            short = enrichment.mark_thin(profile, (native or {}).get("thin_fields") or ())
            if short and "confidence" not in profile["enrichment"]:
                # The company is low only when what says what it is was thin;
                # a sparse technology stack is that field's own label.
                profile["enrichment"].update(
                    confidence="low",
                    confidence_reason="the sources did not cover everything asked for "
                    + ", ".join(short),
                )
        profile["enrichment"]["settings"] = target.enrichment.model_dump(mode="json")
        return report, profile, offering_traces

    def _publish(
        self,
        row: dict,
        settings: dict,
        target: Request,
        snapshot: dict,
        *,
        progress: tuple[int, int | None] = (0, None),
    ) -> bool:
        if self.listing_progress and target.enrichment.enabled:
            self.listing_progress(
                "researching", *progress, f"{row['company_id']} · preparing grounded descriptions"
            )
        overrides = json.loads(row["state_json"] or "{}").get("overrides") or {}
        report, profile, offering_traces = self._projection(
            target, snapshot, overrides, company_id=row["company_id"]
        )
        pages = snapshot["web_pages"]
        if segment := settings.get("segment"):
            profile["segment"] = segment
        evidence_ids = {ref["id"] for ref in profile["evidence"]}
        evidence = {
            "field_report_version": report_version(),
            "source_links": {
                ref: doc["url"]
                for doc in report["source_outcomes"]
                if (ref := field_report.evidence_id(doc["url"])) in evidence_ids
            },
            "web_inputs": web_archive.inputs(
                self._page_items(pages, row["company_id"]), profile["evidence"]
            ),
            "field_results": field_results(report["fields"], report.get("related_passages")),
            "offering_traces": offering_traces,
            "enrichment_traces": {
                **snapshot["enrichment_cache"]["fields"],
                **(snapshot.get("native_cache") or {}).get("fields", {}),
            },
            **({"overrides": overrides} if overrides else {}),
        }
        if registry := report.get("registry"):
            evidence["registry"] = {
                **registry,
                "records": [
                    {key: value for key, value in record.items() if key != "observed_at"}
                    for record in registry["records"]
                ],
            }
        if review := report.get("naics_review"):
            evidence["naics_review"] = review
        if regulatory := report.get("regulatory"):
            evidence["regulatory"] = {
                **regulatory,
                "records": [
                    {
                        **record,
                        "evidence": {
                            key: value
                            for key, value in record["evidence"].items()
                            if key != "accessed_at"
                        },
                    }
                    for record in regulatory["records"]
                ],
            }
        # The page's source references live in their own file beside it.
        sources = sources_markdown(ordered_fields(target), report, target.company, profile, pages)
        evidence["sources_markdown"] = sources
        evidence["sources_sha256"] = sha256(sources.encode("utf-8")).hexdigest()
        digest = sha256(json.dumps([profile, evidence], sort_keys=True).encode()).hexdigest()
        content = markdown(ordered_fields(target), report, target.company, profile)
        content += f"\n<!-- GTM catalog metadata {digest} -->\n"
        revision = sha256(content.encode()).hexdigest()
        return gtm_catalog.prepare(
            self.state, self.source.name, row, revision, profile, content, evidence, snapshot
        )

    @telemetry.refresh("refresh")
    def _collect(
        self,
        target: Request,
        *,
        row: dict | None = None,
        catalog_progress: tuple[int, int] | None = None,
        product_refresh: bool = False,
    ) -> dict:
        name = self.source.name
        key = _target_key(target)
        broad_key = _target_key(target, broad_only=True)
        record = json.loads(row["state_json"]) if row else gtm_collections.load(self.state, name)
        save = (
            partial(gtm_catalog.checkpoint, self.state, name, row)
            if row
            else partial(gtm_collections.save, self.state, name)
        )
        previous = record.get("snapshot") or {}
        mode = self.sync_mode or "incremental"
        pending = record.get("pending") or {}
        if (
            pending.get("key") != key
            or pending.get("mode") != mode
            or bool(pending.get("product_refresh")) != product_refresh
            or pending.get("run", {}).get("version") != workflow.CHECKPOINT_VERSION
        ):
            run = workflow.initialize(target)
            settings = json.loads(row["settings_json"]) if row else self.source.extension_settings
            if input_source := (settings or {}).get("input_source"):
                checkpoint = self.state.get_source_checkpoint(input_source) or {}
                cursor = checkpoint.get("cursor") or {}
                workflow.seed_discovery(run, target, (cursor.get("crawl") or {}).get("pages") or {})
            # Managed syncs publish deterministic context. They never build a
            # passage packet for an individual run's reviewer.
            run["review_passages"] = {}
            pending = {
                "key": key,
                "mode": mode,
                "run": run,
                "parsed": {},
                "failed_reads": [],
                "product_refresh": product_refresh,
            }
            if (
                mode == "incremental"
                and target.product_page_limit
                and previous.get("web_pages")
                and (product_refresh or previous.get("target_key") != key)
                and previous.get("broad_target_key", previous.get("target_key")) == broad_key
            ):
                archive = previous["profile"]
                documents = web_archive.research_documents(
                    archive, previous["web_pages"], previous.get("parsed")
                )
                run.update(
                    website=archive["website"],
                    company=archive["company"],
                    identity=archive["identity"],
                    documents={doc.url: doc.dump() for doc in documents},
                    tasks=[],
                )
                workflow.start_offerings(run, target, archive_only=True)
                pending["parsed"].update(previous.get("parsed", {}))
        run = pending["run"]
        parsed = pending["parsed"]
        captures = pending.setdefault("web_captures", {})
        responses = {}
        old_parsed = previous.get("parsed", {}) if mode == "incremental" else {}
        failed_reads = set(pending["failed_reads"])
        last_read: dict = {}

        def reader(
            url: str, robots: dict, *, optional: bool = False, **options
        ) -> tuple[str, str, str]:
            last_read.update(url=url, at=time.time())
            try:
                result = fetch(url, robots, **options)
            except FetchError as exc:
                if exc.retryable and not optional:
                    failed_reads.add(url)
                raise
            failed_reads.discard(url)
            final_url, response_type, body = result
            responses[final_url] = (response_type, body)
            return result

        # A rendered page replaces its shell in the archive, so the snapshot a
        # reader opens is the HTML the parser read.
        configured = configured_renderer()

        def renderer(url: str, robots: dict) -> tuple[str, str, str]:
            assert configured is not None
            result = configured(url, robots)
            final_url, response_type, body = result
            responses[final_url] = (response_type, body)
            return result

        classifier = None
        searcher = self._web_search()
        while run["phase"] != "complete":
            cancel_scope.check()
            if run["phase"] == "extract" and classifier is None:
                classifier = native_description.classifier(
                    self.region_config, self.state, target.enrichment
                )
            with reuse_parsed(old_parsed, parsed):
                try:
                    workflow.advance(
                        run,
                        scoped_reader=reader,
                        renderer=renderer if configured else None,
                        classifier=classifier,
                        searcher=searcher,
                    )
                except IsolationUnavailable as exc:
                    raise ConnectorUnavailable(str(exc)) from exc
            for url, (response_type, body) in responses.items():
                doc = run["documents"].get(url)
                if doc and not doc["quarantined"]:
                    web_archive.capture(self.media_store, captures, url, response_type, body)
            responses.clear()
            pending["failed_reads"] = sorted(failed_reads)
            save({"snapshot": previous, "pending": pending})
            attempts = sum(task["attempts"] for task in run["tasks"])
            focused = sum(t["attempts"] for t in run["tasks"] if t["role"] == "offering")
            detail = (
                "waiting for publisher retry window"
                if run.get("next_step_at")
                else "indexing company passages and checking field coverage"
                if run["phase"] == "research"
                else f"researching offerings · {focused} attempts"
                if run["phase"] == "offerings"
                else f"{attempts} page {'attempt' if attempts == 1 else 'attempts'} saved"
            )
            if row:
                # Raises ResearchStopped when someone stopped this research.
                catalog_activity.step(
                    self.state,
                    name,
                    row["company_id"],
                    {
                        "stage": run["phase"],
                        "step": detail,
                        "page_attempts": attempts,
                        "pages_read": len(run["documents"]),
                        "web_searches": run.get("web_search") or {},
                        "last_url": last_read.get("url"),
                        "last_read_at": last_read.get("at"),
                        "next_step_at": run.get("next_step_at"),
                        "errors": len(run.get("errors") or []),
                    },
                )
            if self.listing_progress:
                if catalog_progress and row:
                    current, total = catalog_progress
                    self.listing_progress(
                        "researching", current, total, f"{row['company_id']} · {detail}"
                    )
                else:
                    self.listing_progress("researching", attempts, None, detail)
            if retry_at := run.get("next_step_at"):
                # In short waits, so a stop ends a long publisher wait promptly.
                while (remaining := retry_at - time.time()) > 0:
                    if row and catalog_activity.stopping(self.state, name, row["company_id"]):
                        raise catalog_activity.ResearchStopped(row["company_id"])
                    cancel_scope.sleep(min(remaining, 10.0))
        if (run["identity"].get("selected") or {}).get("fallback_url"):
            # Identity alternatives can recover a failed website. Failures in
            # the following evidence collection still obey allow_partial.
            failed_reads.difference_update(
                task["url"] for task in run["tasks"] if task["role"] in workflow.IDENTITY_ROLES
            )
        unread_ok = target.acquisition.allow_partial or tolerable(failed_reads, run)
        if (failed_reads and not unread_ok) or run["identity"]["status"] != "matched":
            identity = run["identity"]["status"]
            # Keep why, or an operator running hundreds of companies sees only
            # "failed" and the run that explains it is gone.
            failure = {
                "at": time.time(),
                "reason": "identity_" + identity
                if identity != "matched"
                else "unresolved_transient_reads",
                "identity": identity,
                "failed_reads": sorted(failed_reads)[:20],
                "page_attempts": sum(task["attempts"] for task in run["tasks"]),
                "errors": run["errors"][-12:],
            }
            save({"snapshot": previous, "failed": True, "failure": failure})
            raise ConnectorUnavailable(
                f"GTM refresh failed ({failure['reason']}): it could not verify its target "
                "or had unresolved transient page failures"
            )
        report = workflow.profile(run)
        pages = web_archive.admitted(workflow.docs(run), captures)
        if run.get("offering_research", {}).get("archive_only"):
            archive = previous["profile"]
            source_data = {doc["url"]: doc for doc in archive["source_outcomes"]}
            source_data.update({doc["url"]: doc for doc in report["source_outcomes"]})
            report = {
                **archive,
                "source_outcomes": list(source_data.values()),
                "exceptions": [*archive["exceptions"], *report["exceptions"]],
                "offering_research": report["offering_research"],
                "related_passages": {},
            }
            pages = {**pages, **previous["web_pages"]}
        if failed_reads and previous.get("target_key") == key:
            # A paced/partial refresh can keep a previously approved document
            # on a transient fetch error. A quarantine or invalid identity
            # is not a retryable read and cannot enter this path.
            for url in failed_reads:
                ref = web_archive.reference(url)
                if ref in previous.get("web_pages", {}) and url not in run["documents"]:
                    pages.setdefault(ref, previous["web_pages"][ref])
        snapshot = {
            "parsed": parsed,
            "profile": report,
            "acquisition": presentation.acquisition(run),
            "page_tasks": run["tasks"],
            "token_usage": presentation.token_usage(run),
            "target_key": key,
            "broad_target_key": broad_key,
            "web_pages": pages,
            "enrichment_cache": previous.get("enrichment_cache", {}),
            **({"native_cache": previous["native_cache"]} if "native_cache" in previous else {}),
            # The last answered industry stands while a new one is not answered.
            **(
                {"classification_cache": previous["classification_cache"]}
                if "classification_cache" in previous
                else {}
            ),
        }
        if row is None:
            self._single_projection(target, snapshot)
        # Fold this refresh into the point-in-time ledger before the snapshot
        # replaces the previous one: a version the new snapshot lacks stays
        # listed under history/ with its dates.
        snapshot["observations"] = observations.record(
            self.state,
            name,
            row["company_id"] if row else "",
            report,
            pages,
            run["tasks"],
            time.time(),
        )
        if row is None:
            save({"snapshot": snapshot})
        return snapshot

    def _single_projection(self, target: Request, snapshot: dict) -> None:
        report, profile, _ = self._projection(target, snapshot)
        pages = snapshot["web_pages"]
        content = markdown(ordered_fields(target), report, target.company, profile)
        snapshot["sources_markdown"] = sources_markdown(
            ordered_fields(target), report, target.company, profile, pages
        )
        self._single_inputs = web_archive.inputs(self._page_items(pages), profile["evidence"])
        if self._single_inputs:
            encoded = json.dumps(self._single_inputs, sort_keys=True).encode()
            content += f"\n<!-- GTM web inputs {sha256(encoded).hexdigest()} -->\n"
        snapshot.update(
            revision=sha256(content.encode()).hexdigest(),
            markdown=content,
            enrichment=profile["enrichment"],
        )

    def _redescribed(self, target: Request) -> dict | None:
        """On the engine's follow-up pass, the last snapshot described from the index.

        Nothing is collected: the pass exists because the previous one admitted
        pages that are indexed now.
        """

        if not getattr(self, "following_up", False):
            return None
        record = gtm_collections.load(self.state, self.source.name)
        snapshot = record.get("snapshot") or {}
        if not snapshot.get("describe_pending") or snapshot.get("target_key") != _target_key(
            target
        ):
            return None
        self._single_projection(target, snapshot)
        gtm_collections.save(self.state, self.source.name, {**record, "snapshot": snapshot})
        return snapshot

    def _single_projection(self, target: Request, snapshot: dict) -> None:
        report, profile, _ = self._projection(target, snapshot)
        pages = snapshot["web_pages"]
        content = markdown(ordered_fields(target), report, target.company, profile)
        snapshot["sources_markdown"] = sources_markdown(
            ordered_fields(target), report, target.company, profile, pages
        )
        self._single_inputs = web_archive.inputs(self._page_items(pages), profile["evidence"])
        if self._single_inputs:
            encoded = json.dumps(self._single_inputs, sort_keys=True).encode()
            content += f"\n<!-- GTM web inputs {sha256(encoded).hexdigest()} -->\n"
        snapshot.update(
            revision=sha256(content.encode()).hexdigest(),
            markdown=content,
            enrichment=profile["enrichment"],
        )

    def _redescribed(self, target: Request) -> dict | None:
        """On the engine's follow-up pass, the last snapshot described from the index.

        Nothing is collected: the pass exists because the previous one admitted
        pages that are indexed now.
        """

        if not getattr(self, "following_up", False):
            return None
        record = gtm_collections.load(self.state, self.source.name)
        snapshot = record.get("snapshot") or {}
        if not snapshot.get("describe_pending") or snapshot.get("target_key") != _target_key(
            target
        ):
            return None
        self._single_projection(target, snapshot)
        gtm_collections.save(self.state, self.source.name, {**record, "snapshot": snapshot})
        return snapshot

    def read_item(self, item: ConnectorItem) -> ConnectorPayload:
        if links := item.metadata.get("research_links"):
            return ConnectorPayload(
                item, links.encode(), mime_type=item.mime_type, sha256=item.sha256
            )
        if revision := item.metadata.get("sources_of"):
            saved = gtm_catalog.publication(
                self.state, self.source.name, item.metadata["company_id"], revision
            )
            text = json.loads(saved.get("evidence_json") or "{}").get("sources_markdown")
            if text is None:
                raise ConnectorUnavailable("Prepared GTM sources are missing")
            return ConnectorPayload(
                item, text.encode("utf-8"), mime_type=item.mime_type, sha256=item.sha256
            )
        if item.metadata.get("sources_document"):
            return ConnectorPayload(
                item,
                self._snapshot["sources_markdown"].encode("utf-8"),
                mime_type=item.mime_type,
                sha256=item.sha256,
            )
        if observation := item.metadata.get("observation"):
            url, digest = observation
            text = observations.read(
                self.state, self.source.name, item.metadata.get("company_id") or "", url, digest
            )
            return ConnectorPayload(
                item, text.encode(), mime_type=item.mime_type, sha256=item.sha256
            )
        if ref := item.metadata.get("page_reference"):
            page = (
                gtm_catalog.page(self.state, self.source.name, item.metadata["company_id"], ref)
                if self.catalog
                else self._snapshot["web_pages"].get(ref, {})
            )
            return web_archive.payload(item, page, self.media_store)
        if self.catalog:
            saved = gtm_catalog.publication(
                self.state, self.source.name, item.metadata["company_id"], item.sha256
            )
            if not saved:
                raise ConnectorUnavailable("Prepared GTM publication is missing")
            profile = json.loads(saved["profile_json"])
            return ConnectorPayload(
                item,
                saved["markdown"].encode(),
                mime_type=item.mime_type,
                sha256=item.sha256,
                metadata={
                    "extension_provenance": [
                        {**ref, "label": f"{ref['publisher']} · {ref['kind']}"}
                        for ref in profile["evidence"]
                    ],
                    "extension_inputs": json.loads(saved["evidence_json"]).get("web_inputs", {}),
                },
            )
        return ConnectorPayload(
            item,
            self._snapshot["markdown"].encode("utf-8"),
            mime_type=item.mime_type,
            sha256=item.sha256,
            metadata={"extension_inputs": self._single_inputs},
        )

    def validate(self) -> ConnectorHealth:
        if self.catalog:
            count = len(gtm_catalog.listings(self.state, self.source.name))
            return ConnectorHealth(True, "healthy", count, 0, checkpoint=self.get_checkpoint())
        try:
            self._target()
        except ConnectorUnavailable as exc:
            return ConnectorHealth(False, "unhealthy", 0, 0, errors=[str(exc)])
        return ConnectorHealth(True, "healthy", 1, 0, checkpoint=self.get_checkpoint())

    def checkpoint_from_items(self, items):
        cursor, watermark = super().checkpoint_from_items(items)
        if self.catalog:
            pages = sum("page_reference" in item.metadata for item in items)
            return cursor, {**watermark, "gtm": {"companies": len(items) - pages, "pages": pages}}
        profile = self._snapshot["profile"]
        cursor["revision"] = self._snapshot["revision"]
        watermark["gtm"] = {
            "sources": len(profile["source_outcomes"]),
            "quarantined": sum(row["quarantined"] for row in profile["source_outcomes"]),
            "field_status_counts": profile["field_status_counts"],
        }
        return cursor, watermark
