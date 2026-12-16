import type { ChannelCost } from "@pheasant/ui/api/admin";
export interface GtmCatalogQuery {
  company_id?: string;
  search?: string;
  sort?: "company" | "industry" | "segment" | "domain";
  descending?: boolean;
  segment?: string;
  industry_code?: string;
  naics_code?: string;
  technology?: string;
  field?: string;
  status?: string;
  value?: string | number | boolean | null;
  offset?: number;
  limit?: number;
}

/** An industry playbook research can use (GET /gtm/playbooks). */
export interface GtmPlaybook {
  id: string;
  name: string;
  version: string;
  naics: { code: string; title: string | null }[];
  keywords: string[];
  slots: string[];
  technologies: number;
}

export interface GtmIndustry {
  edition: number;
  code: string;
  sector_code: string;
  industry: string;
  sub_industry: string | null;
  source: "operator" | "reported" | "reference" | "inferred" | "proposed";
  industry_group?: string | null;
  /** 0-1 per level; 1 for an operator's or a registry's code. */
  confidence?: { sector: number; industry_group: number; industry: number };
  confidence_label?: "high" | "medium" | "low";
  method?: string;
  basis?: { code: string; title: string; phrases?: string[]; evidence_urls?: string[] }[];
  alternatives?: { code: string; title: string; share?: number }[];
}

export interface GtmCompanyRow {
  company_id: string;
  company: string;
  domain: string;
  segment?: string | null;
  classification?: GtmIndustry | null;
  relative_path: string;
  revision: string;
}

/** One catalog company's standing (`describe_gtm_collection`'s `companies`). */
export interface GtmCatalogCompanyStatus {
  company_id: string;
  status: "published" | "waiting" | "collecting" | "failed" | "stopped";
  published: boolean;
  publication_pending?: boolean;
  checked_at: number | null;
  refresh_requested: boolean;
  description?: { status: string; reason?: string; confidence?: string; confidence_reason?: string };
  /** The inferred industry's confidence band, when one is published. */
  industry_confidence?: string;
  /** How many manual values are stored, and which a refresh replaced. */
  manual_values?: number;
  superseded_fields?: string[];
  failure?: {
    reason?: string;
    at?: number;
    error?: string;
    identity?: string;
    failed_reads?: number;
    page_attempts?: number;
    last_errors?: { stage?: string; target?: string; reason?: string }[];
  };
}

export type GtmKeep = "until_confident" | "always";

export interface GtmManualValue {
  note?: string;
  set_at?: string;
  restored_at?: string;
  keep?: GtmKeep;
  value?: unknown;
  outcome?: "superseded" | "confirmed";
}

/** The fields a value can be set for, whether or not the company published. */
export interface GtmManualFields {
  company_id: string;
  published: boolean;
  fields: Record<string, { definition: { definition: string; type: string; multiple?: boolean }; keep: GtmKeep; status?: string }>;
  overrides: Record<string, GtmManualValue & { value: unknown }>;
}

export interface GtmCollectionStatus {
  source_name: string;
  catalog: boolean;
  companies?: GtmCatalogCompanyStatus[];
  company_counts?: Record<string, number>;
  companies_truncated?: boolean;
}

export interface GtmTechnologyTaxonomy {
  id: string;
  version: number;
  concepts: { id: string; label: string; broader: string[]; aliases: string[]; product_count: number }[];
}

type OfferingValue = { value: string; evidence_ids: string[] };

export type GtmTechnologyTier = "core" | "extended";
export type GtmTechnologyKind = "product" | "practice";

export interface GtmTechnologySelection {
  tiers: GtmTechnologyTier[];
  kinds: GtmTechnologyKind[];
  families: string[];
  exclude_families: string[];
  include: string[];
  exclude: string[];
}

export interface GtmTechnologySource {
  title: string;
  url: string;
  license: string;
  license_url: string;
  attribution: string;
  changes: string;
}

export interface GtmTechnologyFamilies {
  families: {
    id: string;
    label: string;
    kind: GtmTechnologyKind;
    broader: string[];
    counts: Record<GtmTechnologyTier, number>;
    examples: string[];
  }[];
  totals: Record<GtmTechnologyTier, number>;
  sources: { extended: GtmTechnologySource };
}

export interface GtmTechnologyPage {
  family: string | null;
  total: number;
  offset: number;
  technologies: { name: string; aliases: string[]; family: string; tier: GtmTechnologyTier; kind: GtmTechnologyKind }[];
}

export interface GtmEnrichmentSettings {
  enabled: boolean;
  model: string;
}

export interface GtmOffering {
  id: string;
  name: string;
  kind: "product" | "service" | "support";
  role: "provider" | "implementation_partner";
  evidence_ids: string[];
  capabilities?: OfferingValue[];
  buyers?: OfferingValue[];
  delivery?: OfferingValue[];
  support?: OfferingValue[];
}

export interface GtmCompanyProfile extends Pick<GtmCompanyRow, "company_id" | "company" | "domain" | "segment" | "classification" | "revision"> {
  publication_pending: boolean;
  artifact_id: string;
  identity_method?: "official_fallback";
  path: string;
  markdown: string | null;
  indexed_at?: string;
  technology?: { name: string; category: string; category_id?: string; signals: { relationship: string; relation?: string; evidence_ids: string[] }[] }[];
  signal_coverage?: { jobs: number; news: number };
  coverage?: Record<string, { status: string; source_types: string[]; fields_found?: string[] }>;
  sales_brief?: {
    fit?: { status: "fit_signal" | "disqualification_signal" | "insufficient_evidence"; evidence_ids: string[] };
    signals: { text: string; date: string; kind: string; event_date?: string | null; evidence_ids: string[] }[];
    questions: { text: string; evidence_ids: string[]; buyer_role?: string | null; purpose?: string }[];
  };
  offerings?: GtmOffering[];
  offering_research?: { before: number; after?: number; budget: number; attempts?: number; outcome?: string };
  enrichment?: { status: string; model?: string; fields: string[]; settings: GtmEnrichmentSettings };
  research?: {
    documents: number;
    passages: number;
    page_limit?: number;
    collection_attempts?: number;
    excerpt_limit?: number;
    excerpts?: number;
    fields_searched: number;
    fields_with_passages: number;
    documents_by_kind: Record<string, number>;
    supplement_tracks: string[];
  };
  hubspot?: { property: string; value: unknown; status: "candidate" | "mapping" | "review"; field: string; estimate?: boolean }[];
  fields: Record<string, {
    definition: { definition: string; type: string; hubspot: string | null; multiple?: boolean };
    status: string;
    value: unknown;
    withheld: boolean;
    evidence_ids: string[];
    reason?: string;
    /** An approximate figure the company states; kept until an exact one or a manual value. */
    estimate?: GtmEstimate;
    /** An operator's value (status "manual"), with what research found in `research`.
     * On a field research now holds, `outcome` says the stored manual `value`
     * was superseded (or confirmed) by a confident refresh; it can be restored. */
    manual?: GtmManualValue;
    research?: { status: string; value?: unknown; estimate?: GtmEstimate; evidence_ids?: string[]; confidence?: number };
    /** A description written from evidence short of what the field asks. */
    confidence_label?: "high" | "medium" | "low";
    confidence_reason?: string;
    detail?: {
      method?: "model";
      summary?: string;
      statements?: { text: string; evidence_ids: string[] }[];
      items?: { value: unknown; text: string; category?: string; evidence_ids: string[] }[];
    };
    related_passage_count?: number;
  }>;
  /** `path`: the indexed page the citation came from, opened in the taxonomy view. */
  evidence: { id: string; graph_node_id: string; path?: string; kind: string; publisher: string; published: string | null; field_keys: string[] }[];
}

export interface GtmResearchCitation {
  url: string;
  title: string | null;
  source: string;
  published: string | null;
  quote: string | null;
}

export interface GtmResearchChoice {
  value: unknown;
  method?: string;
  independent_origins?: number;
  evidence: GtmResearchCitation[];
}

export interface GtmEstimate { qualifier: string; stated: string }

export interface GtmFieldEvidence {
  revision: string;
  source_links: Record<string, string>;
  research: (GtmResearchChoice & {
    status: string;
    reason?: string;
    derived_from?: string;
    items?: GtmResearchChoice[];
    alternatives?: GtmResearchChoice[];
    proposals?: GtmResearchChoice[];
    related?: GtmResearchCitation[];
  }) | null;
}

/** GTM research for an operator (`GET /gtm/telemetry`). */
export interface GtmTelemetry {
  knowledge_base: string;
  window_hours: number;
  generated_at: number;
  runs: {
    total: number;
    read: number;
    complete: number;
    by_phase: Record<string, number>;
    paused: number;
    busy: number;
  };
  research: {
    page_requests: number;
    documents: number;
    quarantined: number;
    model_calls: number;
    decision_calls: number;
    input_tokens: number;
    output_tokens: number;
    models: string[];
  };
  errors_by_stage: Record<string, number>;
  /** What GTM's model calls cost: the region's usage totals over the gtm channel, and the research runs' share. */
  cost: (ChannelCost & { runs?: { costed: number; cost: number | null } }) | null;
  company_costs?: {
    source: string;
    company_id: string;
    model_calls: number;
    unpriced_calls: number;
    cost: number;
    by_kind: Record<string, { model_calls: number; cost: number }>;
  }[] | null;
  recent_runs: {
    run_id: string;
    company: string | null;
    website: string | null;
    phase: string;
    paused: boolean;
    busy: boolean;
    identity: string | null;
    pages: number;
    errors: number;
    last_issue_stage: string | null;
    model_calls: number | null;
    tokens: number | null;
    /** What this run's model calls cost; null unless the caller operates the region. */
    cost: number | null;
    created_at: string;
    updated_at: string;
  }[];
  catalogs: {
    source: string;
    last_status: string | null;
    last_indexed_at: string | null;
    companies: number;
    published: number;
    failed: number;
    in_progress: number;
    requested: number;
    due: number;
    last_checked: number | null;
  }[];
  collections: { source: string; last_status: string | null; last_indexed_at: string | null; state: string }[];
  metrics: Record<string, { series: string; value: number }[]>;
}

/** Web searches one company's research made (`acquisition.web_search` on its run). */
export interface GtmWebSearches {
  searches?: number;
  results?: number;
  failures?: number;
  last_query?: string;
  last_at?: number;
  unavailable?: string;
}

/** One company being researched, or one that finished this pass. */
export interface GtmResearchCompany {
  company_id: string;
  stage: string;
  stage_label: string;
  step?: string;
  started_at: number;
  updated_at: number;
  elapsed_seconds: number;
  page_attempts: number;
  pages_read: number;
  web_searches?: GtmWebSearches | null;
  last_url?: string | null;
  last_read_at?: number | null;
  runner: string;
  waiting_until?: number;
  outcome?: "published" | "unchanged" | "failed" | "stopped" | "interrupted";
  ended_at?: number;
  error?: string;
}

/** What a catalog's research is doing now (`get_gtm_catalog_activity`). */
export interface GtmCatalogActivity {
  knowledge_base: string;
  source_name: string;
  state: "running" | "stopping" | "waiting" | "idle";
  running: boolean;
  pass: {
    started_at: number | null;
    ended_at: number | null;
    elapsed_seconds: number | null;
    runner: string | null;
    stopped: boolean;
    stop_requested_at: number | null;
  } | null;
  counts: {
    total: number;
    done: number;
    running: number;
    waiting: number;
    published?: number;
    unchanged?: number;
    failed?: number;
    stopped?: number;
    interrupted?: number;
  };
  companies: GtmResearchCompany[];
  finished: GtmResearchCompany[];
  waiting_companies: string[];
  web_searches: { searches: number; results: number; failures: number };
  last_activity: { company_id: string; text: string; at: number } | null;
  read_at: number;
}

