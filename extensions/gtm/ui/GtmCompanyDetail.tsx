import { useState, type KeyboardEvent, type ReactNode } from "react";
import { GtmAccountBrief, fieldValueText } from "./GtmAccountBrief";
import type { GtmCompanyProfile } from "./types";
import "./detail.css";

type Props = {
  profile: GtmCompanyProfile;
  openDocument: (path: string) => void;
  onRefresh: () => void;
  onResearchOfferings: () => void;
  onEnableDeepResearch: () => void;
  onRemove: () => void;
  refreshPending: boolean;
  removePending: boolean;
  refreshSuccess: boolean;
  children?: ReactNode;
};

export function GtmCompanyDetail({ profile, openDocument, onRefresh, onResearchOfferings, onEnableDeepResearch, onRemove, refreshPending, removePending, refreshSuccess, children }: Props) {
  const [activeSection, setActiveSection] = useState("overview");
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
        <button className="btn btn--small gtm-record__primary" data-permission="sources.manage" disabled={refreshPending} onClick={onRefresh}>Refresh research</button>
        <button className="btn btn--small" onClick={() => openDocument(profile.path)}>View source</button>
        <details className="gtm-record__menu"><summary className="btn btn--small">More actions <span aria-hidden="true">⌄</span></summary>
          <div><button data-permission="sources.manage" disabled={refreshPending} onClick={onResearchOfferings}>Research offerings</button>
            {!profile.research ? <button data-permission="sources.manage" disabled={refreshPending} onClick={onEnableDeepResearch}>Enable deep research</button> : null}
            <button data-permission="sources.manage" disabled={removePending} onClick={onRemove}>Remove company</button></div>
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
            {[ ["overview", "Overview"], ["sales", "Sales briefing"], ["offerings", "Offerings"], ["technology", "Technology"], ["research", "Research settings"] ].map(([id, label]) => <button key={id} id={`gtm-tab-${id}`} type="button" role="tab" aria-selected={activeSection === id} aria-controls="gtm-detail-panel" tabIndex={activeSection === id ? 0 : -1} onClick={() => setActiveSection(id)} onKeyDown={selectTabByKey}>{label}</button>)}
          </nav>
          <div id="gtm-detail-panel" className="gtm-record__panels" role="tabpanel" aria-labelledby={`gtm-tab-${activeSection}`} data-active-section={activeSection}>
            <div className="gtm-record__brief"><GtmAccountBrief profile={profile} openDocument={openDocument} /></div>
            <section className="gtm-record__settings"><div className="gtm-record__section-heading"><span>RESEARCH WORKSPACE</span><h3>Research &amp; field settings</h3><p>Manage the evidence and research used to build this company record.</p></div>{children}</section>
          </div>
        </div>
      </main>
    </div>
  </div>;
}
