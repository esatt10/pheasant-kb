import { Suspense, lazy, useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { AccessPanel } from "../admin/AccessPanel";
import { AnswersPanel } from "../admin/AnswersPanel";
import { AuditPanel } from "../admin/AuditPanel";
import { ContentGuardPanel } from "../admin/ContentGuardPanel";
import { ControlsPanel } from "../admin/ControlsPanel";
import { FleetPanel } from "../admin/FleetPanel";
import { ModelsPanel } from "../admin/ModelsPanel";
import { KnowledgeBaseAccessPanel } from "../admin/KnowledgeBaseAccessPanel";
import { PooledKnowledgeBasesPanel } from "../admin/PooledKnowledgeBasesPanel";
import { TelemetryPanel } from "../admin/TelemetryPanel";
import { UsagePanel } from "../admin/UsagePanel";
import { WebResearchPanel } from "../admin/WebResearchPanel";
import { ErrorBoundary } from "../components/ErrorBoundary";
import { useUiExtensions } from "../extensions";
import { api, getActiveKnowledgeBase } from "../api/client";
import { knowledgeBases } from "../api/knowledgeBases";
import { usePermissions } from "../state/permissions";

const ConfigPage = lazy(() => import("./ConfigPage").then((m) => ({ default: m.ConfigPage })));

type Tab = string;

const TABS: { id: Tab; label: string; permission: string }[] = [
  // Granting is a Contributor's too; the rest is an Admin's.
  { id: "access", label: "Access", permission: "settings.manage" },
  { id: "models", label: "Models", permission: "security.manage" },
  { id: "usage", label: "Usage", permission: "security.manage" },
  // Where traces, logs and metrics go (OTLP, Application Insights), and each
  // extension's telemetry; addresses and tests are an operator admin's.
  { id: "telemetry", label: "Telemetry", permission: "security.manage" },
  // Read by an Admin; changed by an operator admin only (the server says which).
  { id: "controls", label: "Controls", permission: "security.manage" },
  // Whether answers search the web, and keep what they cite: a Contributor's
  // setting, like the rest of `settings.manage`.
  { id: "web", label: "Web research", permission: "settings.manage" },
  // Answer reuse and the sources answers found disagreeing: the same tier.
  { id: "answers", label: "Answers", permission: "settings.manage" },
  // Secrets and personal details in documents, and the GTM business-contact
  // exception: the same tier, per knowledge base.
  { id: "guard", label: "Content guard", permission: "settings.manage" },
  // The deployment's configuration file, which was the Settings page.
  { id: "config", label: "Configuration", permission: "settings.manage" },
  { id: "fleet", label: "Knowledge bases", permission: "security.manage" },
  // Who did what: the append-only trail of grants, removals and changes.
  { id: "audit", label: "Audit", permission: "security.manage" },
];

/**
 * Tabs whose settings a pooled knowledge base may set for itself; every other
 * tab is one value for the whole workspace (`services/setting_scopes.py`).
 */
const PER_KNOWLEDGE_BASE: Record<string, string> = { web: "web_research", answers: "answer_reuse", guard: "content_guard" };

/**
 * Administration: who may use the region, the models it offers, what it was
 * used for, and the knowledge bases beside it. Each tab is an adapter over one
 * service the HTTP API and MCP expose as well; the server decides what a
 * caller may do, and a tab the caller has no permission for is not offered.
 *
 * Every tab says where it applies. A workspace tab is one setting for every
 * knowledge base; a knowledge-base tab has a selector: the workspace default
 * every knowledge base inherits, or one knowledge base's own setting. The tab
 * is in the address (`/admin?tab=web`), so a link and a reload land on it.
 */
export function AdminPage() {
  const { can } = usePermissions();
  // An installed extension's tabs follow the region's own (the GTM tab's
  // telemetry, say), each gated on the permission its server routes ask for.
  const extensionTabs = useUiExtensions().flatMap((extension) =>
    (extension.adminTabs ?? []).map((tab) => ({ ...tab, id: `${extension.id}:${tab.id}` })),
  );
  const offered = [...TABS, ...extensionTabs].filter((tab) => can(tab.permission));
  const [params, setParams] = useSearchParams();
  const tab: Tab = params.get("tab") ?? "access";
  const setTab = (next: Tab) => {
    const updated = new URLSearchParams(params);
    updated.set("tab", next);
    setParams(updated, { replace: true });
  };
  // A knowledge-base tab opens on the knowledge base this browser has open.
  const [scopeKb, setScopeKb] = useState<string | null>(() => getActiveKnowledgeBase() || null);
  const current = offered.find((entry) => entry.id === tab) ?? offered[0];
  const section = current ? PER_KNOWLEDGE_BASE[current.id] : undefined;
  const perKb = section !== undefined;
  const scope = { knowledgeBase: perKb ? scopeKb : null };

  if (!current) {
    return (
      <div className="page">
        <p>
          Administration is for Contributors (granting access) and Admins. Search, chat, browsing
          and downloads remain available.
        </p>
      </div>
    );
  }
  return (
    <div className="page page--wide admin-page">
      <header className="page__header">
        <h1>Administration</h1>
        <div className="tabs admin-tabs" role="tablist" aria-label="Administration sections">
          {offered.map((entry) => (
            <button
              key={entry.id}
              role="tab"
              aria-selected={current.id === entry.id}
              className={current.id === entry.id ? "tab active" : "tab"}
              onClick={() => setTab(entry.id)}
            >
              {entry.label}
            </button>
          ))}
        </div>
      </header>
      <ScopeBar section={section} knowledgeBase={scopeKb} onChange={setScopeKb} />
      {/* One broken tab shows its own error; the tabs and the rest of the page stay. */}
      <ErrorBoundary key={current.id} label="this Admin tab">
        {current.id === "access" ? <AccessPanel /> : null}
        {current.id === "models" ? <ModelsPanel /> : null}
        {current.id === "usage" ? <UsagePanel /> : null}
        {current.id === "telemetry" ? <TelemetryPanel onOpenTab={setTab} /> : null}
        {current.id === "controls" ? <ControlsPanel /> : null}
        {current.id === "web" ? <WebResearchPanel scope={scope} /> : null}
        {current.id === "answers" ? <AnswersPanel scope={scope} /> : null}
        {current.id === "guard" ? <ContentGuardPanel scope={scope} /> : null}
        {current.id === "config" ? (
          <Suspense fallback={<span className="spinner" />}>
            <ConfigPage embedded />
          </Suspense>
        ) : null}
        {current.id === "audit" ? <AuditPanel /> : null}
        {current.id === "fleet" ? (
          <>
            {/* The ones sharing this region first, then the fleet's other regions. */}
            <PooledKnowledgeBasesPanel />
            <KnowledgeBaseAccessPanel />
            <FleetPanel />
          </>
        ) : null}
        {/* An extension's panel may load on first use; only it waits, not the tabs. */}
        <Suspense fallback={<span className="spinner" />}>
          {extensionTabs.map(({ id, Panel }) => (current.id === id ? <Panel key={id} /> : null))}
        </Suspense>
      </ErrorBoundary>
    </div>
  );
}

/**
 * Where the open tab applies. A workspace tab says so; a knowledge-base tab
 * picks the workspace default or one pooled knowledge base, and names what
 * that knowledge base set for itself (`GET /settings/scopes`).
 */
function ScopeBar({
  section,
  knowledgeBase,
  onChange,
}: {
  /** The settings section the open tab changes; none for a workspace tab. */
  section: string | undefined;
  knowledgeBase: string | null;
  onChange: (id: string | null) => void;
}) {
  const list = useQuery({ queryKey: ["knowledge-bases"], queryFn: knowledgeBases.list, retry: false, staleTime: 30_000 });
  const scopes = useQuery({
    queryKey: ["setting-scopes", knowledgeBase],
    queryFn: () => api.settingScopes(knowledgeBase),
    enabled: section !== undefined,
    retry: false,
  });
  const pooled = (list.data?.knowledge_bases ?? []).filter(
    (entry) => entry.kind !== "configured" && entry.lifecycle !== "purged",
  );
  const chosen = pooled.find((entry) => entry.id === knowledgeBase);
  // A knowledge base removed since this browser opened it falls back to the
  // workspace default, so the selector and the panel name the same thing.
  useEffect(() => {
    if (list.data && knowledgeBase && !chosen) onChange(null);
  }, [list.data, knowledgeBase, chosen, onChange]);
  if (section === undefined) {
    return (
      <p className="admin-scope muted small">
        <span className="pill admin-pill">Workspace</span> One setting for every knowledge base in this region.
      </p>
    );
  }
  const overridden = (scopes.data?.sections ?? [])
    .filter((entry) => entry.section === section)
    .flatMap((entry) => entry.overrides.map((key) => key.replace(/_/g, " ")));
  return (
    <div className="admin-scope">
      <label className="small">
        <span className="pill pill--accent admin-pill">Per knowledge base</span> Applies to{" "}
        <select
          className="text-input text-input--small"
          aria-label="Which knowledge base these settings apply to"
          value={chosen ? chosen.id : ""}
          onChange={(event) => onChange(event.target.value || null)}
        >
          <option value="">The workspace default (every knowledge base inherits it)</option>
          {pooled.map((entry) => (
            <option key={entry.id} value={entry.id}>
              {entry.name} only
            </option>
          ))}
        </select>
      </label>
      <p className="muted small">
        {chosen
          ? overridden.length
            ? `${chosen.name} sets its own ${overridden.join(", ")}; everything else follows the workspace default.`
            : `${chosen.name} follows the workspace default for everything here. A change below becomes its own setting.`
          : pooled.length
            ? "A knowledge base that set its own value keeps it; the rest follow this one."
            : "There is one knowledge base, so this is its setting."}
      </p>
    </div>
  );
}
