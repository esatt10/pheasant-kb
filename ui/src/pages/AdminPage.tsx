import { Suspense, lazy, useEffect, useState } from "react";
import { Button, Select } from "../components/form";
import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { AccessPanel } from "../admin/AccessPanel";
import { AgentsPanel } from "../admin/AgentsPanel";
import { AnswersPanel } from "../admin/AnswersPanel";
import { AuditPanel } from "../admin/AuditPanel";
import { ContentGuardPanel } from "../admin/ContentGuardPanel";
import { ControlsPanel } from "../admin/ControlsPanel";
import { FleetPanel } from "../admin/FleetPanel";
import { HealthPanel } from "../admin/health/HealthPanel";
import { ModelsPanel } from "../admin/ModelsPanel";
import { KnowledgeBaseAccessPanel } from "../admin/KnowledgeBaseAccessPanel";
import { PooledKnowledgeBasesPanel } from "../admin/PooledKnowledgeBasesPanel";
import { SessionDefaults } from "../admin/SessionDefaults";
import { TelemetryPanel } from "../admin/TelemetryPanel";
import { UsagePanel } from "../admin/UsagePanel";
import { WebResearchPanel } from "../admin/WebResearchPanel";
import { WebSearchPanel } from "../admin/WebSearchPanel";
import { ErrorBoundary } from "../components/ErrorBoundary";
import { useUiExtensions } from "../extensions";
import { api, getActiveKnowledgeBase } from "../api/client";
import { knowledgeBases } from "../api/knowledgeBases";
import { usePermissions } from "../state/permissions";

const ConfigPage = lazy(() => import("./ConfigPage").then((m) => ({ default: m.ConfigPage })));

type Tab = string;

const TABS: { id: Tab; label: string; permission: string }[] = [
  { id: "access", label: "Access", permission: "settings.manage" },
  { id: "models", label: "Models", permission: "security.manage" },
  { id: "usage", label: "Usage", permission: "security.manage" },
  { id: "health", label: "Health", permission: "security.manage" },
  { id: "controls", label: "Controls", permission: "security.manage" },
  { id: "web", label: "Web research", permission: "settings.manage" },
  { id: "web-search", label: "Web search", permission: "security.manage" },
  { id: "answers", label: "Answers", permission: "settings.manage" },
  { id: "agents", label: "Agents", permission: "sources.manage" },
  { id: "guard", label: "Content guard", permission: "settings.manage" },
  { id: "config", label: "Configuration", permission: "settings.manage" },
  { id: "fleet", label: "Knowledge bases", permission: "security.manage" },
  { id: "audit", label: "Audit", permission: "security.manage" },
];

const PER_KNOWLEDGE_BASE: Record<string, string> = { web: "web_research", answers: "answer_reuse", guard: "content_guard" };

export function AdminPage() {
  const { can } = usePermissions();
  const extensionTabs = useUiExtensions().flatMap((extension) =>
    (extension.adminTabs ?? []).map((tab) => ({ ...tab, id: `${extension.id}:${tab.id}` })),
  );
  const offered = [...TABS, ...extensionTabs].filter((tab) => can(tab.permission));
  const [params, setParams] = useSearchParams();
  const asked = params.get("tab") ?? "access";
  const tab: Tab = asked === "telemetry" ? "health" : asked;
  const setTab = (next: Tab) => {
    const updated = new URLSearchParams(params);
    updated.set("tab", next);
    setParams(updated, { replace: true });
  };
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
            <Button variant="plain"
              key={entry.id}
              role="tab"
              aria-selected={current.id === entry.id}
              className={current.id === entry.id ? "tab active" : "tab"}
              onClick={() => setTab(entry.id)}
            >
              {entry.label}
            </Button>
          ))}
        </div>
      </header>
      {current.id === "agents" || current.id === "health" ? null : <ScopeBar section={section} knowledgeBase={scopeKb} onChange={setScopeKb} />}
      <ErrorBoundary key={current.id} label="this Admin tab">
        {current.id === "access" ? <AccessPanel /> : null}
        {current.id === "models" ? <ModelsPanel /> : null}
        {current.id === "usage" ? <UsagePanel /> : null}
        {current.id === "health" ? (
          <>
            <HealthPanel />
            <details className="hl-telemetry" open={asked === "telemetry"}>
              <summary>Telemetry</summary>
              <TelemetryPanel onOpenTab={setTab} />
            </details>
          </>
        ) : null}
        {current.id === "controls" ? <ControlsPanel /> : null}
        {current.id === "web" ? <WebResearchPanel scope={scope} /> : null}
        {current.id === "web-search" ? <WebSearchPanel /> : null}
        {current.id === "answers" ? <AnswersPanel scope={scope} /> : null}
        {current.id === "agents" ? (
          <>
            {can("settings.manage") ? <SessionDefaults /> : null}
            <AgentsPanel key={scopeKb ?? ""} knowledgeBase={scopeKb} onChange={setScopeKb} />
          </>
        ) : null}
        {current.id === "guard" ? <ContentGuardPanel scope={scope} /> : null}
        {current.id === "config" ? (
          <Suspense fallback={<span className="spinner" />}>
            <ConfigPage embedded />
          </Suspense>
        ) : null}
        {current.id === "audit" ? <AuditPanel /> : null}
        {current.id === "fleet" ? (
          <>
            <PooledKnowledgeBasesPanel />
            <KnowledgeBaseAccessPanel />
            <FleetPanel />
          </>
        ) : null}
        <Suspense fallback={<span className="spinner" />}>
          {extensionTabs.map(({ id, Panel }) => (current.id === id ? <Panel key={id} /> : null))}
        </Suspense>
      </ErrorBoundary>
    </div>
  );
}

function ScopeBar({
  section,
  knowledgeBase,
  onChange,
}: {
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
        <Select compact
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
        </Select>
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
