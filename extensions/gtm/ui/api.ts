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
  readGtmCollection: (source: string) =>
    request<GtmCollectionStatus>(`/gtm/collections/${encodeURIComponent(source)}`),
  readGtmActivity: (source: string) =>
    request<GtmCatalogActivity>(`/gtm/catalogs/${encodeURIComponent(source)}/activity`),
  stopGtmResearch: (source: string) =>
    request<{ stopping: string[]; skipped: string[]; activity: GtmCatalogActivity }>(
      `/gtm/catalogs/${encodeURIComponent(source)}/stop`, { method: "POST" }),
  queryGtmCatalog: (source: string, criteria: GtmCatalogQuery) =>
    request<{ companies: GtmCompanyRow[]; has_more: boolean }>(`/gtm/catalogs/${encodeURIComponent(source)}/query`, {
      method: "POST", body: JSON.stringify(criteria),
    }),
  gtmTelemetry: (windowHours = 168) => request<GtmTelemetry>(`/gtm/telemetry${qs({ window_hours: windowHours })}`),
  gtmNaics: () => request<{ edition: number; codes: GtmIndustry[] }>("/gtm/naics"),
  gtmPlaybooks: () => request<{ playbooks: GtmPlaybook[] }>("/gtm/playbooks"),
  gtmTechnologyTaxonomy: () => request<GtmTechnologyTaxonomy>("/gtm/technology-taxonomy"),
  gtmTechnologyFamilies: () => request<GtmTechnologyFamilies>("/gtm/technologies"),
  gtmTechnologies: (family: string, query = "", limit = 500) =>
    request<GtmTechnologyPage>(`/gtm/technologies${qs({ family, query: query || undefined, limit })}`),
  readGtmCompany: (source: string, company: string) =>
    request<GtmCompanyProfile>(`/gtm/catalogs/${encodeURIComponent(source)}/companies/${encodeURIComponent(company)}`),
  draftGtmBriefing: (source: string, company: string) =>
    request<{ id: string }>(
      `/gtm/catalogs/${encodeURIComponent(source)}/companies/${encodeURIComponent(company)}/draft`,
      { method: "POST", body: "{}" },
    ),
  removeGtmCompany: (source: string, company: string) =>
    request(`/gtm/catalogs/${encodeURIComponent(source)}/companies/${encodeURIComponent(company)}`, { method: "DELETE" }),
  readGtmFieldEvidence: (source: string, company: string, field: string, revision: string, signal?: AbortSignal) =>
    request<GtmFieldEvidence>(
      `/gtm/catalogs/${encodeURIComponent(source)}/companies/${encodeURIComponent(company)}/evidence${qs({ field, revision })}`,
      { signal, cache: "no-store" },
    ),
  setGtmField: (source: string, company: string, field: string, override: { value: unknown; note?: string; keep?: GtmKeep } | null) =>
    request<{ overrides: Record<string, unknown> }>(
      `/gtm/catalogs/${encodeURIComponent(source)}/companies/${encodeURIComponent(company)}/fields/${encodeURIComponent(field)}`,
      override ? { method: "PUT", body: JSON.stringify(override) } : { method: "DELETE" },
    ),
  revertGtmField: (source: string, company: string, field: string, keep?: GtmKeep) =>
    request<{ overrides: Record<string, unknown> }>(
      `/gtm/catalogs/${encodeURIComponent(source)}/companies/${encodeURIComponent(company)}/fields/${encodeURIComponent(field)}/revert${qs({ keep })}`,
      { method: "POST" },
    ),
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
