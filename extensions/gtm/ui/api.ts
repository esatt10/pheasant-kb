import { request, qs } from "@pheasant/ui/api/client";
import type {
  GtmCatalogActivity,
  GtmCatalogQuery,
  GtmIndustry,
  GtmPlaybook,
  GtmCompanyProfile,
  GtmCompanyRow,
  GtmCollectionStatus,
  GtmFieldEvidence,
  GtmKeep,
  GtmManualFields,
  GtmEnrichmentSettings,
  GtmTechnologyFamilies,
  GtmTechnologyPage,
  GtmTechnologyTaxonomy,
  GtmTelemetry,
} from "./types";

export const gtmApi = {
  registerGtmCollection: (body: {
    name: string;
    company_id?: string;
    segment?: string;
    target: Record<string, unknown>;
    input_source: string | null;
    sync_now: boolean;
    refresh_interval_seconds?: number | null;
  }) =>
    request<{ status: string; source: Record<string, unknown>; company_id?: string }>("/gtm/collections", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  /** Each catalog company's standing, failed ones with their reason. */
  readGtmCollection: (source: string) =>
    request<GtmCollectionStatus>(`/gtm/collections/${encodeURIComponent(source)}`),
  /** What the catalog's research is doing now: who, which stage, how far along. */
  readGtmActivity: (source: string) =>
    request<GtmCatalogActivity>(`/gtm/catalogs/${encodeURIComponent(source)}/activity`),
  /** Skip the companies waiting and end the running ones at their next step. */
  stopGtmResearch: (source: string) =>
    request<{ stopping: string[]; skipped: string[]; activity: GtmCatalogActivity }>(
      `/gtm/catalogs/${encodeURIComponent(source)}/stop`, { method: "POST" }),
  queryGtmCatalog: (source: string, criteria: GtmCatalogQuery) =>
    request<{ companies: GtmCompanyRow[]; has_more: boolean }>(`/gtm/catalogs/${encodeURIComponent(source)}/query`, {
      method: "POST", body: JSON.stringify(criteria),
    }),
  /** GTM research for an operator (Admin); the Admin page's GTM tab. */
  gtmTelemetry: (windowHours = 168) => request<GtmTelemetry>(`/gtm/telemetry${qs({ window_hours: windowHours })}`),
  gtmNaics: () => request<{ edition: number; codes: GtmIndustry[] }>("/gtm/naics"),
  gtmPlaybooks: () => request<{ playbooks: GtmPlaybook[] }>("/gtm/playbooks"),
  gtmTechnologyTaxonomy: () => request<GtmTechnologyTaxonomy>("/gtm/technology-taxonomy"),
  gtmTechnologyFamilies: () => request<GtmTechnologyFamilies>("/gtm/technologies"),
  gtmTechnologies: (family: string, query = "", limit = 500) =>
    request<GtmTechnologyPage>(`/gtm/technologies${qs({ family, query: query || undefined, limit })}`),
  readGtmCompany: (source: string, company: string) =>
    request<GtmCompanyProfile>(`/gtm/catalogs/${encodeURIComponent(source)}/companies/${encodeURIComponent(company)}`),
  removeGtmCompany: (source: string, company: string) =>
    request(`/gtm/catalogs/${encodeURIComponent(source)}/companies/${encodeURIComponent(company)}`, { method: "DELETE" }),
  readGtmFieldEvidence: (source: string, company: string, field: string, revision: string, signal?: AbortSignal) =>
    request<GtmFieldEvidence>(
      `/gtm/catalogs/${encodeURIComponent(source)}/companies/${encodeURIComponent(company)}/evidence${qs({ field, revision })}`,
      { signal, cache: "no-store" },
    ),
  /** Set an operator's value for one field (published as "manual"); null clears it. */
  setGtmField: (source: string, company: string, field: string, override: { value: unknown; note?: string; keep?: GtmKeep } | null) =>
    request<{ overrides: Record<string, unknown> }>(
      `/gtm/catalogs/${encodeURIComponent(source)}/companies/${encodeURIComponent(company)}/fields/${encodeURIComponent(field)}`,
      override ? { method: "PUT", body: JSON.stringify(override) } : { method: "DELETE" },
    ),
  /** Publish a manual value again over the research a refresh replaced it with. */
  revertGtmField: (source: string, company: string, field: string, keep?: GtmKeep) =>
    request<{ overrides: Record<string, unknown> }>(
      `/gtm/catalogs/${encodeURIComponent(source)}/companies/${encodeURIComponent(company)}/fields/${encodeURIComponent(field)}/revert${qs({ keep })}`,
      { method: "POST" },
    ),
  /** The fields a value can be set for, published or not, and those already set. */
  readGtmManualFields: (source: string, company: string) =>
    request<GtmManualFields>(
      `/gtm/catalogs/${encodeURIComponent(source)}/companies/${encodeURIComponent(company)}/fields`,
      { cache: "no-store" },
    ),
  syncGtmCompany: (source: string, company: string, {
    deep, productPageLimit, enrichment, pageLimit, excerptLimit,
  }: {
    deep?: boolean; productPageLimit?: number; enrichment?: GtmEnrichmentSettings; pageLimit?: number; excerptLimit?: number;
  }) => {
    const query = qs({ deep: deep ? "true" : undefined, product_page_limit: productPageLimit,
      page_limit: pageLimit, excerpt_limit: excerptLimit,
      enrichment_enabled: enrichment ? String(enrichment.enabled) : undefined, enrichment_model: enrichment?.model });
    return request(`/gtm/catalogs/${encodeURIComponent(source)}/companies/${encodeURIComponent(company)}/sync${query}`, { method: "POST" });
  },
};
