import { useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { GtmAccountBrief, fieldValueText } from "./GtmAccountBrief";
import type { GtmCompanyProfile } from "./types";
import "./detail.css";
import { Button } from "@pheasant/ui/components/form";
import { Listen } from "@pheasant/ui/speech/Listen";
import { companyScript } from "./companyScript";

type Props = {
  profile: GtmCompanyProfile;
  openDocument: (path: string) => void;
  onRefresh: () => void;
  onResearchOfferings: () => void;
  onEnableDeepResearch: () => void;
  onRemove: () => void;
  onDraft: () => void;
  draftPending: boolean;
  refreshPending: boolean;
  removePending: boolean;
  refreshSuccess: boolean;
  children?: ReactNode;
};

export function GtmCompanyDetail({ profile, openDocument, onRefresh, onResearchOfferings, onEnableDeepResearch, onRemove, onDraft, draftPending, refreshPending, removePending, refreshSuccess, children }: Props) {
  const [activeSection, setActiveSection] = useState("overview");
  const panel = useRef<HTMLDivElement>(null);
  const spoken = companyScript(profile);
  const [paging, setPaging] = useState({ before: false, after: false });
  useLayoutEffect(() => {
    const el = panel.current;
    if (!el) return;
    el.scrollTop = 0;
    const measure = () => {
      const before = el.scrollTop > 1;
      const after = el.scrollTop + el.clientHeight < el.scrollHeight - 1;
      setPaging(old => old.before === before && old.after === after ? old : { before, after });
    };
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    for (const child of el.children) observer.observe(child);
    el.addEventListener("scroll", measure);
    measure();
    return () => { observer.disconnect(); el.removeEventListener("scroll", measure); };
  }, [activeSection]);
  const pageBy = (direction: number) => {
    const el = panel.current;
    if (el) el.scrollBy({ top: direction * Math.max(1, el.clientHeight - 36) });
  };
  const selectTabByKey = (event: KeyboardEvent<HTMLButtonElement>) => {
    const tabs = [...(event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>("[role=tab]") ?? [])];
    const index = tabs.indexOf(event.currentTarget);
    const next = event.key === "ArrowRight" ? (index + 1) % tabs.length : event.key === "ArrowLeft" ? (index - 1 + tabs.length) % tabs.length : event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 : -1;
    if (next >= 0) { event.preventDefault(); tabs[next]?.focus(); tabs[next]?.click(); }
  };
  const initials = profile.company.split(/\s+/).filter(Boolean).slice(0, 2).map((word) => word[0]).join("").toUpperCase();
  const location = [profile.fields.city?.value, profile.fields.region?.value, profile.fields.country_code?.value].filter(Boolean).join(", ");
  const size = fieldValueText(profile.fields.employees) ?? fieldValueText(profile.fields.employee_range);
  return <div className="gtm-record">
    <header className="gtm-record__header">
      <div className="gtm-record__identity">
        <div className="gtm-record__avatar" aria-hidden="true">{initials}</div>
        <div><div className="gtm-record__eyebrow">COMPANY RECORD</div><h2>{profile.company}</h2>
          <p>{profile.domain}{profile.identity_method === "official_fallback" ? " · Verification publisher" : ""}</p></div>
      </div>
      <div className="gtm-record__actions">
        <Button size="small" className="gtm-record__primary" data-permission="sources.manage" disabled={refreshPending} onClick={onRefresh}>Refresh research</Button>
        <Button size="small" data-permission="artifacts.manage" pending={draftPending} onClick={onDraft} title="Write this company's briefing beside the chat, with the support for each sentence">Write as draft</Button>
        <Button size="small" onClick={() => openDocument(profile.path)}>View source</Button>
        {spoken ? <Listen key={profile.path} item={{ kind: "text", text: spoken }} target={panel} /> : null}
        <details className="gtm-record__menu"><summary className="btn btn--small">More actions <span aria-hidden="true">⌄</span></summary>
          <div><Button variant="plain" data-permission="sources.manage" disabled={refreshPending} onClick={onResearchOfferings}>Research offerings</Button>
            {!profile.research ? <Button variant="plain" data-permission="sources.manage" disabled={refreshPending} onClick={onEnableDeepResearch}>Enable deep research</Button> : null}
            <Button variant="plain" data-permission="sources.manage" disabled={removePending} onClick={onRemove}>Remove company</Button></div>
        </details>
      </div>
      {refreshSuccess ? <span className="gtm-record__status" role="status">Refresh requested</span> : null}
    </header>
    <div className="gtm-record__body">
      <aside className="gtm-record__sidebar" aria-label="Company summary">
        <h3>About this company</h3>
        <dl><div><dt>Industry</dt><dd>{profile.classification?.industry ?? "Unclassified"}</dd></div>
          <div><dt>Company size</dt><dd>{size ?? "Unverified"}</dd></div>
          <div><dt>Headquarters</dt><dd>{location || "Unverified"}</dd></div>
          <div><dt>Website</dt><dd>{profile.domain || "Unverified"}</dd></div></dl>
        {profile.research ? <div className="gtm-record__research"><strong>Research coverage</strong><p>{profile.research.documents} documents<br />{profile.research.passages} indexed passages
          {profile.research.collection_attempts != null ? <><br />{profile.research.collection_attempts}/{profile.research.page_limit} general page attempts</> : null}
          <br />{profile.research.excerpts != null ? `${profile.research.excerpts}/${profile.research.excerpt_limit} excerpts saved` : `${profile.research.fields_with_passages} fields with matching passages`}</p></div> : null}
      </aside>
      <main className="gtm-record__content">
        <div className="gtm-record__workspace">
          <nav className="gtm-record__nav" aria-label="Company record sections" role="tablist">
            {[ ["overview", "Overview"], ["sales", "Sales briefing"], ["offerings", "Offerings"], ["technology", "Technology"], ...(profile.coverage ? [["coverage", "Evidence"]] : []), ...(profile.hubspot?.length ? [["properties", "CRM properties"]] : []), ["research", "Research settings"] ].map(([id, label]) => <Button variant="plain" key={id} id={`gtm-tab-${id}`} type="button" role="tab" aria-selected={activeSection === id} aria-controls="gtm-detail-panel" tabIndex={activeSection === id ? 0 : -1} onClick={() => setActiveSection(id)} onKeyDown={selectTabByKey}>{label}</Button>)}
          </nav>
          <div ref={panel} id="gtm-detail-panel" className="gtm-record__panels" role="tabpanel" aria-labelledby={`gtm-tab-${activeSection}`} data-active-section={activeSection}>
            <div className="gtm-record__brief"><GtmAccountBrief profile={profile} openDocument={openDocument} /></div>
            <section className="gtm-record__settings"><div className="gtm-record__section-heading"><span>RESEARCH WORKSPACE</span><h3>Research &amp; field settings</h3><p>Manage the evidence and research used to build this company record.</p></div>{children}</section>
          </div>
          {(paging.before || paging.after) && <div className="gtm-record__pager">
            <Button disabled={!paging.before} onClick={() => pageBy(-1)}>Previous page</Button>
            <Button disabled={!paging.after} onClick={() => pageBy(1)}>Next page</Button>
          </div>}
        </div>
      </main>
    </div>
  </div>;
}
