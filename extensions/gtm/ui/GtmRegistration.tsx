import { useState } from "react";
import { GtmResearchLimits, MAX_RESEARCH_LIMIT, validLimit } from "./GtmResearchLimits";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@pheasant/ui/api/client";
import type { SourceRecord } from "@pheasant/ui/api/types";
import { sourceConfig } from "@pheasant/ui/sources/sourceConfig";
import { gtmApi } from "./api";
import { isGtmCatalog } from "./GtmCatalog";
import { defaultEnrichment, GtmEnrichmentControls } from "./GtmEnrichmentControls";
import { GtmTechnologySelection, selectionPayload, technologySelection } from "./GtmTechnologySelection";
import type { GtmEnrichmentSettings } from "./types";
import "./registration.css";

/** The catalog new companies are filed in unless the person names another. */
export const DEFAULT_CATALOG = "gtm-research";
const localSourceName = (value: string) => value.replace(/^[a-z0-9][a-z0-9-]{1,46}[a-z0-9]~/, "");

interface Props {
  source?: SourceRecord;
  catalogName?: string;
  catalogOnly?: boolean;
  onGtmRegistered?: (name: string, company: string | undefined) => void;
  onClose: () => void;
}

export function GtmRegistration({ source, catalogName, catalogOnly, onGtmRegistered, onClose }: Props) {
  const queryClient = useQueryClient();
  const editing = Boolean(source);
  const initial = sourceConfig(source);
  // A new registration files the company in the general catalog unless another is named.
  const [name, setName] = useState(localSourceName(String(initial.name ?? catalogName ?? (editing ? "" : DEFAULT_CATALOG))));
  const [urlsText, setUrlsText] = useState(lines(initial.urls));
  const [syncNow, setSyncNow] = useState(!editing);
  // "" keeps what the source has (on demand for a new one); a number turns on automatic refresh.
  const [refresh, setRefresh] = useState("");
  const [error, setError] = useState<string | null>(null);
  const known = useQuery({ queryKey: ["sources"], queryFn: api.sources });
  const [grouped, setGrouped] = useState(!editing);
  const [directory, setDirectory] = useState("");
  const knownSource = known.data?.find((entry) => localSourceName(entry.name) === name.trim());
  const nameTaken = !editing && !!knownSource && !(grouped && isGtmCatalog(knownSource));
  const gtmSettings = (initial.extension_settings ?? initial.gtm ?? {}) as Record<string, unknown>;
  const gtmTarget = (gtmSettings.target ?? {}) as Record<string, unknown>;
  const [naicsCode, setNaicsCode] = useState(String(gtmTarget.naics_code ?? ""));
  const naics = useQuery({ queryKey: ["gtm-naics"], queryFn: gtmApi.gtmNaics, staleTime: Infinity });
  const playbooks = useQuery({ queryKey: ["gtm-playbooks"], queryFn: gtmApi.gtmPlaybooks, staleTime: Infinity });
  const gtmAcquisition = (gtmTarget.acquisition ?? {}) as Record<string, unknown>;
  const [company, setCompany] = useState(String(gtmTarget.company ?? ""));
  const folder = directory.trim() || company.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 80);
  const [website, setWebsite] = useState(String(gtmTarget.website ?? ""));
  const [fallbackUrls, setFallbackUrls] = useState(lines(gtmAcquisition.identity_fallback_urls));
  const [inputSource, setInputSource] = useState(String(gtmSettings.input_source ?? ""));
  // Web search is on for a new company, as the request's own default is; an
  // edit keeps what it has.
  const [discover, setDiscover] = useState(Boolean(gtmTarget.search ?? !editing));
  // Public registries and DNS records are on for a new company; an edit keeps what it has.
  const [registries, setRegistries] = useState(editing ? Boolean(gtmAcquisition.registries) : true);
  const [dnsSignals, setDnsSignals] = useState(editing ? Boolean(gtmTarget.dns_signals) : true);
  const [pack, setPack] = useState(String(gtmTarget.industry_pack ?? ""));
  const [researchInputs, setResearchInputs] = useState(() => JSON.stringify({
    playbook: gtmTarget.playbook, seller_profile: gtmTarget.seller_profile,
    watch_list: gtmTarget.watch_list,
  }, null, 2));
  const [technologies, setTechnologies] = useState(() => technologySelection(gtmTarget.technologies));
  const initialDepth = gtmTarget.depth === "deep" ? "deep" : "standard";
  const [depth, setDepth] = useState<"standard" | "deep">(editing ? initialDepth : "deep");
  const [limits, setLimits] = useState({ page: String(gtmTarget.page_limit ?? ""), excerpt: String(gtmTarget.excerpt_limit ?? "") });
  const [productBudget, setProductBudget] = useState(Number(gtmTarget.product_page_limit ?? 0));
  const [enrichment, setEnrichment] = useState({
    ...defaultEnrichment, ...gtmTarget.enrichment as Partial<GtmEnrichmentSettings> | undefined,
  });

  const mutation = useMutation({
    mutationFn: () => {
    let inputs: Record<string, unknown>;
    try {
      const parsed = JSON.parse(researchInputs.trim() || "{}");
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)
        || Object.keys(parsed).some((key) => !["playbook", "seller_profile", "watch_list"].includes(key))) {
        throw new Error();
      }
      inputs = parsed as Record<string, unknown>;
    } catch {
      throw new Error("Enter a JSON object with playbook, seller_profile, or watch_list settings.");
    }
    return gtmApi.registerGtmCollection({
      name: name.trim(),
      company_id: grouped ? folder : undefined,
      target: {
        ...gtmTarget,
        ...(depth !== initialDepth ? { job_limit: undefined } : {}),
        depth,
        page_limit: limits.page === "" ? undefined : Number(limits.page),
        excerpt_limit: depth === "deep" && limits.excerpt !== "" ? Number(limits.excerpt) : undefined,
        product_page_limit: productBudget,
        enrichment,
        company: company.trim() || null,
        website: website.trim() || null,
        naics_code: naicsCode.trim() || null,
        industry_pack: pack || null,
        dns_signals: dnsSignals,
        playbook: inputs.playbook ?? null,
        seller_profile: inputs.seller_profile ?? null,
        watch_list: inputs.watch_list ?? [],
        technologies: selectionPayload(technologies),
        acquisition: { ...gtmAcquisition, registries, identity_fallback_urls: fallbackUrls.split(/\r?\n/).map((url) => url.trim()).filter(Boolean) },
        urls: urlsText.split(/\r?\n/).map((url) => url.trim()).filter(Boolean),
        search: discover,
      },
      input_source: inputSource || null,
      sync_now: syncNow,
      refresh_interval_seconds: refresh ? Number(refresh) : null,
    });
    },
    onSuccess: (result) => {
      const registeredName = typeof result.source.name === "string" ? result.source.name : name.trim();
      for (const queryKey of [["sources"], ["graph"], ["index-queue"], ["taxonomy", registeredName], ["gtm-catalog", registeredName]]) {
        void queryClient.invalidateQueries({ queryKey });
      }
      if (onGtmRegistered) onGtmRegistered(registeredName, result.company_id);
      else onClose();
    },
    onError: (err) => setError((err as Error).message),
  });

  const nameValid = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}$/.test(name.trim());
  const folderValid = !grouped || /^[a-z0-9][a-z0-9_-]{0,79}$/.test(folder);
  const validNaics = !naicsCode.trim() || (naics.data
    ? naics.data.codes.some((row) => row.code === naicsCode.trim())
    : /^(?:[0-9]{2,6}|[0-9]{2}-[0-9]{2})$/.test(naicsCode.trim()));
  const hasTarget = Boolean(website.trim() || urlsText.trim()
    || (company.trim() && (discover || inputSource)));
  const hasFallbackDetails = !fallbackUrls.trim() || Boolean(company.trim() && website.trim());
  const limitsValid = validLimit(limits.page, 4) && (depth !== "deep" || validLimit(limits.excerpt, 1));
  const missing = [
    !name.trim() ? `a ${grouped ? "catalog " : ""}source name` : null,
    name.trim() && !nameValid ? "a source name of letters, digits, - or _ (no spaces)" : null,
    nameTaken ? "a source name that is not already taken" : null,
    !folderValid ? "a company folder ID of lowercase letters, digits, - or _" : null,
    !hasTarget ? "an official website, seed URLs, or a company name with an input web collection" : null,
    !hasFallbackDetails ? "a company name and official website for the fallback URLs" : null,
    !validNaics ? "a NAICS code from the list, or none" : null,
    !limitsValid ? "research limits from the allowed range, or blank" : null,
  ].filter(Boolean);
  return (
    <div className="modal-scrim gtm-registration-scrim" onClick={onClose}>
      <section className="modal modal--wide gtm-registration" role="dialog" aria-modal="true" onClick={(e) => e.stopPropagation()} aria-labelledby="gtm-registration-title">
        <header className="modal__header gtm-registration__header">
          <div><span className="gtm-registration__eyebrow">GTM RESEARCH</span><h2 id="gtm-registration-title">{editing ? "Edit company" : "Add a company"}</h2></div>
          <button className="btn btn--ghost" aria-label="Close dialog" onClick={onClose}>×</button>
        </header>
        <p className="gtm-registration__intro">Start with the company identity. You can adjust discovery and research depth later.</p>
        <div className="gtm-registration__primary">
          <label className="field">
            <span>{grouped ? "Catalog" : "Source name"}</span>
            <input className="text-input" disabled={editing} value={name} onChange={(e) => setName(e.target.value)} list={grouped ? "gtm-registration-catalogs" : undefined} placeholder={grouped ? DEFAULT_CATALOG : "example-gtm"} aria-invalid={nameTaken || !!name && !nameValid} />
            {grouped ? <datalist id="gtm-registration-catalogs">{(known.data ?? []).filter(isGtmCatalog).map((entry) => <option key={entry.name} value={localSourceName(entry.name)} />)}</datalist> : null}
            {grouped && !editing ? <span className="muted small">{knownSource && isGtmCatalog(knownSource) ? "Adds this company to the existing catalog." : "New catalog. Use one catalog to compare companies together."}</span> : null}
            {nameTaken ? <span className="error small">This source name is already taken.</span> : null}
          </label>
          {!editing && !catalogName && !catalogOnly ? <label className="checkbox"><input type="checkbox" checked={grouped} onChange={(e) => setGrouped(e.target.checked)} />Group under a company catalog</label> : null}
          {grouped ? <label className="field"><span>Company ID</span><input className="text-input" value={directory} placeholder={folder || "example-company"} aria-invalid={!!directory && !folderValid} onChange={(e) => setDirectory(e.target.value)} /><span className="muted small">Folder ID used to group this company's research.</span></label> : null}
          <div className="gtm-registration__identity">
            <label className="field"><span>Company name</span><input className="text-input" autoFocus value={company} onChange={(e) => setCompany(e.target.value)} placeholder="Acme, Inc." /></label>
            <label className="field"><span>Official website</span><input className="text-input" type="url" value={website} onChange={(e) => setWebsite(e.target.value)} placeholder="https://example.com" /></label>
          </div>
        </div>
        <details className="gtm-registration__advanced">
          <summary><span>Research settings</span><small>Sources, industry, depth, and refresh schedule</small></summary>
          <div className="gtm-registration__grid">
            <section className="gtm-registration__section"><h3>Sources and industry</h3>
              <label className="field"><span>Seed URLs, one per line</span><textarea className="text-area" value={urlsText} onChange={(e) => setUrlsText(e.target.value)} /></label>
              <label className="field"><span>Official fallback URLs, one per line</span><textarea className="text-area" value={fallbackUrls} onChange={(e) => setFallbackUrls(e.target.value)} /><span className="muted small">Used if the primary website cannot establish identity. Requires a company name and website.</span></label>
              <label className="field"><span>NAICS industry code (optional)</span><input className="text-input" value={naicsCode} list="gtm-registration-naics" placeholder="513210 · Software Publishers" maxLength={6} aria-invalid={!validNaics} onChange={(e) => setNaicsCode(e.target.value)} /><datalist id="gtm-registration-naics">{naics.data?.codes.map((row) => <option key={row.code} value={row.code} label={row.sub_industry ?? row.industry} />)}</datalist></label>
              <label className="field"><span>Industry playbook</span><select className="text-input" value={pack} onChange={(event) => setPack(event.target.value)}><option value="">Automatically, from the industry</option>{(playbooks.data?.playbooks ?? []).map((entry) => <option key={entry.id} value={entry.id}>{entry.name}{entry.naics.length ? ` (NAICS ${entry.naics.map((row) => row.code).join(", ")})` : ""}</option>)}{pack && playbooks.data && !playbooks.data.playbooks.some((entry) => entry.id === pack) ? <option value={pack}>{pack}</option> : null}</select><span className="muted small">Automatic uses the NAICS code above, or the industry found during research.</span></label>
              <label className="field"><span>Input web collection</span><select className="text-input" value={inputSource} onChange={(e) => setInputSource(e.target.value)}><option value="">None</option>{(known.data ?? []).filter((entry) => entry.type === "web_collection" && entry.enabled).map((entry) => <option key={entry.name} value={entry.name}>{entry.name}</option>)}</select></label>
              <label className="checkbox"><input type="checkbox" checked={discover} onChange={(e) => setDiscover(e.target.checked)} />Discover additional sources with web search</label>
              <label className="checkbox"><input type="checkbox" checked={registries} onChange={(e) => setRegistries(e.target.checked)} />Check public company registries</label>
              <label className="checkbox"><input type="checkbox" checked={dnsSignals} onChange={(e) => setDnsSignals(e.target.checked)} />Check public DNS records</label>
            </section>
            <section className="gtm-registration__section"><h3>Research depth and output</h3>
              <label className="checkbox"><input type="checkbox" checked={depth === "deep"} onChange={(e) => { setDepth(e.target.checked ? "deep" : "standard"); setLimits((current) => ({ ...current, page: "" })); }} />Deep research</label>
              <GtmResearchLimits value={limits} onChange={setLimits} deep={depth === "deep"} />
              <p className="muted small">Blank limits use the defaults for this research depth.</p>
              <label className="field"><span>Additional product and service page attempts</span><input className="text-input" type="number" min={0} max={MAX_RESEARCH_LIMIT} value={productBudget} onChange={(e) => setProductBudget(Math.max(0, Math.min(MAX_RESEARCH_LIMIT, Math.trunc(Number(e.target.value)))))} /></label>
              <GtmTechnologySelection value={technologies} onChange={setTechnologies} />
              <GtmEnrichmentControls value={enrichment} onChange={setEnrichment} />
              <details className="gtm-registration__json"><summary>Advanced research inputs</summary><label className="field"><span>Playbook, seller profile, and watch list as JSON</span><textarea className="text-area" value={researchInputs} onChange={(event) => setResearchInputs(event.target.value)} /></label></details>
            </section>
          </div>
          <div className="gtm-registration__schedule">
            <label className="checkbox"><input type="checkbox" checked={syncNow} onChange={(e) => setSyncNow(e.target.checked)} />Sync now</label>
            <label className="field"><span>Refresh schedule</span><select className="text-input" value={refresh} onChange={(event) => setRefresh(event.target.value)}><option value="">{editing ? "Keep the current schedule" : "On demand only"}</option><option value="86400">Automatically, daily</option><option value="604800">Automatically, weekly</option></select><span className="muted small">On demand research runs at registration, on Sync now, or when you request a refresh.</span></label>
          </div>
        </details>
        {error ? <p className="error" role="alert">{error}</p> : null}
        {missing.length ? <p className="gtm-registration__validation muted small">Still needed: {missing.join("; ")}.</p> : null}
        <footer className="gtm-registration__footer"><button className="btn btn--ghost" onClick={onClose}>Cancel</button><button className="btn btn--primary" disabled={!nameValid || !folderValid || !validNaics || !limitsValid || nameTaken || !hasTarget || !hasFallbackDetails || mutation.isPending} onClick={() => mutation.mutate()}>{mutation.isPending ? "Saving..." : editing ? "Save company" : grouped ? "Add company" : "Register source"}</button></footer>
      </section>
    </div>
  );
}

function lines(value: unknown): string {
  return Array.isArray(value) ? value.join("\n") : "";
}
