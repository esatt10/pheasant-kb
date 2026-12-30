import { useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { gtmApi } from "./api";
import { useOpenItem } from "@pheasant/ui/agent/OpenItem";
import { localName } from "@pheasant/ui/agent/workspaceModel";
import { pollEvery } from "@pheasant/ui/api/polling";
import { SkeletonRows } from "@pheasant/ui/components/Skeleton";
import type { SourceRecord } from "@pheasant/ui/api/types";
import type { GtmCatalogCompanyStatus, GtmCatalogQuery, GtmCompanyProfile, GtmEnrichmentSettings } from "./types";
import { useSession } from "@pheasant/ui/state/session";
import { GtmCompanyDetail } from "./GtmCompanyDetail";
import { CompanyList, companyName, needsReview } from "./CompanyList";
import { GtmResearchActivity } from "./GtmResearchActivity";
import { GtmResearchFields } from "./GtmResearchFields";

import { ManualEntry } from "./GtmManualValues";
import { defaultEnrichment, GtmEnrichmentControls } from "./GtmEnrichmentControls";
import { GtmResearchLimits, MAX_RESEARCH_LIMIT, validLimit } from "./GtmResearchLimits";
import { Button, Field, NumberInput, Select, TextInput } from "@pheasant/ui/components/form";

const PAGE_SIZE = 25;
const STATUSES = ["observed", "derived", "inferred", "estimated", "manual", "proposed", "conflict", "missing", "blocked", "not_applicable"];

function ResearchSettings({ profile, pending, refresh, offerings }: {
  profile: GtmCompanyProfile;
  pending: boolean;
  refresh: (pageLimit?: number, excerptLimit?: number) => void;
  offerings: (productPageLimit: number) => void;
}) {
  const [limits, setLimits] = useState({ page: "", excerpt: "" });
  const [product, setProduct] = useState(String(profile.offering_research?.budget || 48));
  const valid = validLimit(limits.page, 4) && validLimit(limits.excerpt, 1);
  return <details className="gtm-brief-section" data-permission="sources.manage">
    <summary><strong>Research limits</strong></summary>
    <p className="muted small">Blank limits keep the current settings. The offering scan has a separate page budget.</p>
    <form onSubmit={(event) => {
      event.preventDefault();
      if (valid && (limits.page || limits.excerpt)) {
        refresh(limits.page ? Number(limits.page) : undefined, limits.excerpt ? Number(limits.excerpt) : undefined);
      }
    }}>
      <GtmResearchLimits value={limits} onChange={setLimits} deep />
      <Button type="submit" size="small" disabled={pending || !valid || (!limits.page && !limits.excerpt)}>Apply limits and refresh</Button>
    </form>
    <Field className="field" label="Targeted offering page attempts">
      <NumberInput min={1} max={MAX_RESEARCH_LIMIT} value={product}
        onChange={(event) => setProduct(event.target.value)} aria-invalid={!validLimit(product, 1)} />
    </Field>
    <Button size="small" disabled={pending || !product || !validLimit(product, 1)}
      onClick={() => offerings(Number(product))}>Run offering scan</Button>
  </details>;
}

function DescriptionSettings({ profile, pending, update }: {
  profile: GtmCompanyProfile;
  pending: boolean;
  update: (settings: GtmEnrichmentSettings) => void;
}) {
  const [settings, setSettings] = useState(profile.enrichment?.settings ?? defaultEnrichment);
  const result = profile.enrichment;
  return <details className="gtm-brief-section" data-permission="sources.manage">
    <summary><strong>Description settings</strong>{result?.fields.length
      ? <span className="muted small"> · {result.fields.length} fields enriched with {result.model}</span>
      : result?.status === "model_unavailable" ? <span className="muted small"> · Extracted profile in use</span> : null}</summary>
    <GtmEnrichmentControls value={settings} onChange={setSettings} />
    <Button size="small" disabled={pending} onClick={() => update(settings)}>Update descriptions</Button>
  </details>;
}

const FAILURE_REASONS: Record<string, string> = {
  invalid_target: "The registration could not be used",
  unresolved_transient_reads: "Pages kept failing to load",
  identity_unresolved: "No page could be read to confirm the company's website",
  identity_ambiguous: "More than one website could be the company's",
  identity_pending: "The company's website was never reached",
};

export function failureText(failure: NonNullable<GtmCatalogCompanyStatus["failure"]>): string {
  const reason = failure.reason ? FAILURE_REASONS[failure.reason] ?? failure.reason.replace(/_/g, " ") : "Research failed";
  const last = failure.last_errors?.[failure.last_errors.length - 1];
  const detail = failure.error ?? (last?.reason ? `${last.reason}${last.target ? ` (${last.target})` : ""}` : "");
  return detail ? `${reason}: ${detail}` : reason;
}

function researchProgress(row: GtmCatalogCompanyStatus): string | null {
  if (row.status === "collecting") return "Collecting and verifying publisher pages…";
  if (row.status === "stopped") return "Stopped; its research resumes when you refresh it";
  if (row.publication_pending) return "Research is ready for indexing…";
  if (row.refresh_requested) return "Research requested. Waiting for a researcher…";
  return null;
}

function CatalogAttention({ source, companies, pending, retry }: {
  source: string; companies: GtmCatalogCompanyStatus[]; pending: boolean; retry: (company: string) => void;
}) {
  const undescribed = (row: GtmCatalogCompanyStatus) => row.description?.status === "too_little_evidence";
  const low = (row: GtmCatalogCompanyStatus) => row.description?.confidence === "low";
  const rows = companies.filter((row) => row.status === "failed" || undescribed(row) || low(row) || row.superseded_fields?.length);
  if (!rows.length) return null;
  return <details className="gtm-attention" open>
    <summary>{rows.length} {rows.length === 1 ? "company needs" : "companies need"} attention</summary>
    <ul>
      {rows.map((row) => {
        const notes = [
          row.status === "failed"
            ? `${row.published ? "Failed to refresh; the last profile stands" : "Not published"} · ${row.failure ? failureText(row.failure) : "Research failed"}`
            : undescribed(row)
              ? `Published without a description · ${row.description?.reason ?? "nothing was read"}`
              : low(row)
                ? `Low confidence · ${row.description?.confidence_reason ?? "described from little evidence"}`
                : "",
          row.superseded_fields?.length
            ? `A refresh replaced manual values for ${row.superseded_fields.map((key) => key.replaceAll("_", " ")).join(", ")}; open the company to restore or accept them`
            : "",
        ].filter(Boolean);
        return <li key={row.company_id}>
          <strong>{row.published ? <Link to={gtmLocation(source, row.company_id)}>{row.company_id}</Link> : row.company_id}</strong>{" "}
          <span className="muted small">{notes.join(" · ")}</span>{" "}
          {row.status === "failed" || undescribed(row) || low(row) ? <Button size="small" data-permission="sources.manage" disabled={pending || row.refresh_requested}
            onClick={() => retry(row.company_id)}>{row.refresh_requested ? "Retry requested" : "Retry"}</Button> : null}
          {row.status === "failed" && !row.published ? <ManualEntry source={source} company={row.company_id} /> : null}
        </li>;
      })}
    </ul>
  </details>;
}

export function isGtmCatalog(source: SourceRecord): boolean {
  if (source.type !== "gtm_research" || !source.config_json) return false;
  try { const config = JSON.parse(source.config_json); return (config.extension_settings ?? config.gtm)?.catalog === true; }
  catch { return false; }
}

export function gtmLocation(catalog: string, company?: string) {
  const params = new URLSearchParams({ catalog });
  if (company) params.set("company", company);
  return { pathname: "/gtm", search: `?${params}` };
}

export function GtmCatalog({ source, selected }: { source: string; selected: string | null }) {
  const [criteria, setCriteria] = useState<GtmCatalogQuery>({ limit: PAGE_SIZE, offset: 0 });
  const [view,setView]=useState<"all"|"review"|"activity">("all");
  const [filters,setFilters]=useState(false);
  const [industryCode, setIndustryCode] = useState("");
  const [naicsCode, setNaicsCode] = useState("");
  const [technology, setTechnology] = useState("");
  const catalog = localName(source);
  useOpenItem("catalog", catalog);
  useOpenItem("company", selected ? `${catalog}/${selected}` : null, selected ? companyName(selected) : undefined);
  const [key, setKey] = useState("");
  const [status, setStatus] = useState("");
  const [value, setValue] = useState("");
  const [filterError, setFilterError] = useState("");
  const navigate = useNavigate();
  const { dispatch } = useSession();
  const queryClient = useQueryClient();
  const naics = useQuery({ queryKey: ["gtm-naics"], queryFn: gtmApi.gtmNaics, staleTime: Infinity });
  const taxonomy = useQuery({
    queryKey: ["gtm-technology-taxonomy"], queryFn: gtmApi.gtmTechnologyTaxonomy, staleTime: Infinity,
  });
  const companies = useQuery({
    queryKey: ["gtm-catalog", source, "query", criteria],
    queryFn: () => gtmApi.queryGtmCatalog(source, criteria),
    refetchInterval: pollEvery(8000),
    placeholderData: keepPreviousData,
  });
  const standing = useQuery({
    queryKey: ["gtm-catalog", source, "standing"],
    queryFn: () => gtmApi.readGtmCollection(source),
    refetchInterval: pollEvery(15000),
  });
  const catalogStatus = standing.data?.companies ?? [];
  const selectedStatus = catalogStatus.find((row) => row.company_id === selected);

  const profile = useQuery({
    queryKey: ["gtm-catalog", source, "company", selected],
    enabled: selected !== null && (selectedStatus?.published ?? true),
    retry: false,
    queryFn: () => gtmApi.readGtmCompany(source, selected!),
    refetchInterval: pollEvery(8000),
  });
  const refresh = useMutation({
    mutationFn: ({ company, ...settings }: { company: string; deep?: boolean; productPageLimit?: number; enrichment?: GtmEnrichmentSettings; pageLimit?: number; excerptLimit?: number }) =>
      gtmApi.syncGtmCompany(source, company, settings),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["sources"] });
      queryClient.invalidateQueries({ queryKey: ["index-queue"] });
    },
  });
  const remove = useMutation({
    mutationFn: (company: string) => gtmApi.removeGtmCompany(source, company),
    onSuccess: () => {
      navigate(gtmLocation(source));
      queryClient.invalidateQueries({ queryKey: ["gtm-catalog", source] });
      queryClient.invalidateQueries({ queryKey: ["index-queue"] });
    },
  });
  const draft = useMutation({
    mutationFn: (company: string) => gtmApi.draftGtmBriefing(source, company),
    onSuccess: ({ id }) => {
      dispatch({ type: "open-draft", id });
      navigate("/");
    },
  });
  const openDocument = (path: string) => {
    dispatch({ type: "open-file", file: { source, path } });
    navigate("/");
  };

  function applyFilters() {
    const requested = value.trim();
    const field = key.trim();
    setFilterError("");
    const code = naicsCode.trim();
    if (code && naics.data && !naics.data.codes.some((row) => row.code === code && (!industryCode || row.sector_code === industryCode))) {
      setFilterError("Choose a NAICS sub-industry code within the selected industry.");
      return;
    }
    let parsed: GtmCatalogQuery["value"];
    if (requested && field) {
      try {
        const candidate: unknown = JSON.parse(requested);
        if (candidate !== null && typeof candidate === "object") {
          setFilterError("Enter one value, such as Kubernetes, 100, or true.");
          return;
        }
        parsed = candidate as GtmCatalogQuery["value"];
      } catch { parsed = requested; }
    }
    setCriteria({ search:criteria.search,sort:criteria.sort,descending:criteria.descending, industry_code: industryCode || undefined, naics_code: code || undefined,
      technology: technology.trim() || undefined, field: field || undefined, status: field && status || undefined,
      value: parsed, limit: PAGE_SIZE, offset: 0 });
    setFilters(false);
  }

  const data = profile.data;
  const profileError = standing.isLoading || selectedStatus?.published === false ? null : profile.error;
  const review=catalogStatus.filter(needsReview);
  const pending=catalogStatus.filter(row=>!row.published && row.status!=="failed");
  const hasFilters=[criteria.industry_code,criteria.naics_code,criteria.technology,criteria.field].filter(Boolean).length;
  const clear=()=>{
    setIndustryCode("");setNaicsCode("");setTechnology("");setKey("");setStatus("");setValue("");setFilterError("");
    setCriteria({limit:PAGE_SIZE,offset:0});
  };
  const rows = companies.data?.companies ?? [];
  const categories = taxonomy.data?.concepts ?? [];
  const categoryLabels = new Map(categories.map((category) => [category.id, category.label]));
  const typedTechnology = technology.trim().toLowerCase();
  const selectedCategory = categories.find((category) =>
    [category.id, category.label, ...category.aliases].some((value) => value.toLowerCase() === typedTechnology),
  );

  if(selected)return <section aria-label="Company profile">
    <Link className="crm-back" to={gtmLocation(source)}>← All companies</Link>
    {!data && (standing.isLoading || profile.isLoading) ? <SkeletonRows rows={5} label="Opening company" /> : null}
    {selectedStatus && !selectedStatus.published && <div className="crm-blank">
      <h2>{companyName(selected)}</h2><p role="status">{researchProgress(selectedStatus) ?? (selectedStatus.failure ? failureText(selectedStatus.failure) : "Registered and waiting for research.")}</p>
      <Button variant="primary" data-permission="sources.manage" disabled={refresh.isPending || !!researchProgress(selectedStatus)} onClick={()=>refresh.mutate({company:selected})}>Request research</Button>
      <ManualEntry source={source} company={selected}/></div>}
    {(profileError || refresh.error || remove.error) && <p className="error" role="alert">{(profileError ?? refresh.error ?? remove.error)?.message}</p>}
    {data && <GtmCompanyDetail key={data.company_id} profile={data} openDocument={openDocument}
      onRefresh={()=>refresh.mutate({company:selected})} onResearchOfferings={()=>refresh.mutate({company:selected,productPageLimit:48})}
      onEnableDeepResearch={()=>refresh.mutate({company:selected,deep:true})}
      onRemove={()=>{if(window.confirm("Remove "+data.company+" from this catalog?"))remove.mutate(selected);}}
      onDraft={()=>draft.mutate(selected)} draftPending={draft.isPending}
      refreshPending={refresh.isPending} removePending={remove.isPending} refreshSuccess={refresh.isSuccess}>
      <ResearchSettings key={"research-"+data.revision} profile={data} pending={refresh.isPending}
        refresh={(pageLimit,excerptLimit)=>refresh.mutate({company:selected,deep:true,pageLimit,excerptLimit})}
        offerings={productPageLimit=>refresh.mutate({company:selected,productPageLimit})}/>
      <DescriptionSettings key={data.revision} profile={data} pending={refresh.isPending} update={enrichment=>refresh.mutate({company:selected,enrichment})}/>
      <GtmResearchFields source={source} profile={data} openDocument={openDocument}/>
    </GtmCompanyDetail>}
  </section>;
  return (
    <section aria-label="Company research">
      <div className="crm-tabs">
        <Button variant="plain" aria-pressed={view==="all"} onClick={()=>setView("all")}>Companies <span>{catalogStatus.filter(r=>r.published).length}{standing.data?.companies_truncated?"+":""}</span></Button>
        <Button variant="plain" aria-pressed={view==="review"} onClick={()=>setView("review")}>Needs review <span>{review.length}</span></Button>
        <Button variant="plain" aria-pressed={view==="activity"} onClick={()=>setView("activity")}>Research activity {pending.length>0&&<span>{pending.length}</span>}</Button>
        <span className="crm-spacer"/>
        <Link to="/activity?view=history">Sync history ↗</Link>
      </div>
      {standing.error&&<p role="alert" className="error">{standing.error.message}</p>}
      {refresh.error&&<p role="alert" className="error">{refresh.error.message}</p>}
      {draft.error&&<p role="alert" className="error">{draft.error.message}</p>}
      {view==="activity"&&<div className="crm-blank">
        <GtmResearchActivity source={source}/>
        <h2>Research queue</h2>
        {catalogStatus.map(row=><div className="crm-queue" key={row.company_id}>
          <Link to={gtmLocation(source,row.company_id)}>{companyName(row.company_id)}</Link>
          <span>{researchProgress(row) || (row.status==="failed" && row.failure?failureText(row.failure):companyName(row.status))}</span>
        </div>)}
        {!catalogStatus.length&&<p>No research has been requested.</p>}
      </div>}
      {view==="review"&&<div className="crm-blank">
        {review.length?<CatalogAttention source={source} companies={review} pending={refresh.isPending} retry={company=>refresh.mutate({company})}/>:<p>No companies need review.</p>}
        {refresh.isSuccess&&<p role="status">Refresh requested</p>}
      </div>}
      {view==="all"&&<>
        {pending.length>0&&<Button variant="plain" className="crm-progress" onClick={()=>setView("activity")}>{pending.length} {pending.length===1?"company":"companies"} in the research queue · View activity →</Button>}
        {filters&&<div className="crm-overlay" onClick={()=>setFilters(false)} onKeyDown={e=>{if(e.key==="Escape")setFilters(false);}}>
        <aside className="crm-drawer" role="dialog" aria-modal="true" aria-label="Company filters" onClick={e=>e.stopPropagation()}>
        <div className="crm-toolbar"><h2>Filter companies</h2><span className="crm-spacer"/><Button autoFocus onClick={()=>setFilters(false)}>Close</Button></div>
        <form className="gtm-filters" onSubmit={(event) => { event.preventDefault(); applyFilters(); }}>
          <Field className="field" label="Industry"><Select value={industryCode} onChange={(event) => { setIndustryCode(event.target.value); setNaicsCode(""); }}>
            <option value="">All industries</option>
            {naics.data?.codes.filter((row) => row.code === row.sector_code).map((row) => <option key={row.code} value={row.code}>{row.industry}</option>)}
          </Select></Field>
          <Field className="field" label="Sub-industry"><TextInput list="gtm-filter-naics" maxLength={6} value={naicsCode} onChange={(event) => setNaicsCode(event.target.value)} placeholder="NAICS code" />
            <datalist id="gtm-filter-naics">{naics.data?.codes.filter((row) => row.sub_industry && (!industryCode || row.sector_code === industryCode)).map((row) => <option key={row.code} value={row.code} label={row.sub_industry ?? ""} />)}</datalist>
          </Field>
          <Field className="field" label="Technology"><TextInput maxLength={120} value={technology} onChange={(event) => setTechnology(event.target.value)} placeholder="e.g. SAP EWM or WMS" /></Field>

          <details className="gtm-advanced-filters">
            <summary>Browse technology categories</summary>
            <Field className="field" label="Technology category">
              <Select value={selectedCategory?.id ?? ""} onChange={(event) => {
                setTechnology(categoryLabels.get(event.target.value) ?? "");
              }}>
                <option value="">Choose a category</option>
                {categories.map((category) => <option key={category.id} value={category.id}>
                  {category.broader.length ? `${category.broader.map((parent) => categoryLabels.get(parent)).join(" / ")} › ` : ""}
                  {category.label}
                </option>)}
              </Select>
            </Field>
            {taxonomy.error ? <p className="error small" role="status">{taxonomy.error.message}</p> : null}
          </details>
          <details className="gtm-advanced-filters">
            <summary>Advanced field filters</summary>
            <div className="button-row">
              <Field className="field" label="Field key"><TextInput value={key} onChange={(event) => setKey(event.target.value)} placeholder="technology_stack" /></Field>
              <Field className="field" label="Status"><Select value={status} disabled={!key.trim()} onChange={(event) => setStatus(event.target.value)}>
                <option value="">Any status</option>{STATUSES.map((entry) => <option key={entry}>{entry}</option>)}
              </Select></Field>
              <Field className="field" label="Exact value"><TextInput value={value} disabled={!key.trim()} onChange={(event) => setValue(event.target.value)} /></Field>
            </div>
          </details>
          {filterError&&<p role="alert" className="error">{filterError}</p>}
          <div className="button-row"><Button type="submit" variant="primary">Apply filters</Button><Button onClick={()=>{clear();setFilters(false);}}>Clear all</Button></div>
        </form></aside></div>}
        {companies.error&&<p className="error" role="alert">{companies.error.message}</p>}
        <CompanyList source={source} rows={rows} standing={catalogStatus} criteria={criteria} change={setCriteria}
          link={id=>"/gtm"+gtmLocation(source,id).search} loading={companies.isLoading} more={!!companies.data?.has_more}
          openFilters={()=>setFilters(true)} filterCount={hasFilters} clear={clear}/>
      </>}
    </section>
  );
}
