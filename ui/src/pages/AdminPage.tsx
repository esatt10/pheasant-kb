import { Suspense, lazy, useDeferredValue, useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { OpenItem } from "../agent/OpenItem";
import { AccessPanel } from "../admin/AccessPanel";
import { AgentsPanel } from "../admin/AgentsPanel";
import { AnswersPanel } from "../admin/AnswersPanel";
import { AuditPanel } from "../admin/AuditPanel";
import { ContentGuardPanel } from "../admin/ContentGuardPanel";
import { KillSwitchPanel, LimitsPanel } from "../admin/ControlsPanel";
import { FleetPanel } from "../admin/FleetPanel";
import { HealthPanel } from "../admin/health/HealthPanel";
import { MediaPanel } from "../admin/MediaPanel";
import { ModelsPanel } from "../admin/ModelsPanel";
import { KnowledgeBaseAccessPanel } from "../admin/KnowledgeBaseAccessPanel";
import { PooledKnowledgeBasesPanel } from "../admin/PooledKnowledgeBasesPanel";
import { SpeedPanel } from "../admin/SpeedPanel";
import { SettingsList } from "../admin/SettingsList";
import { lookable, pageLabel, settle, type AdminArea } from "../admin/settingsModel";
import { useAdminSettings, useNeeds } from "../admin/useAdminSettings";
import { TelemetryPanel } from "../admin/TelemetryPanel";
import { UsagePanel } from "../admin/UsagePanel";
import { WebResearchPanel } from "../admin/WebResearchPanel";
import { WebSearchPanel } from "../admin/WebSearchPanel";
import { Button, Field, Select, TextInput, serviceErrorMessage } from "../components/form";
import { ErrorBoundary } from "../components/ErrorBoundary";
import { useUiExtensions } from "../extensions";
import { api, getActiveKnowledgeBase, request } from "../api/client";
import { knowledgeBases } from "../api/knowledgeBases";
import { usePermissions } from "../state/permissions";

const ConfigPage = lazy(() => import("./ConfigPage").then((m) => ({ default: m.ConfigPage })));

const PER_KNOWLEDGE_BASE: Record<string, string> = { web: "web_research", answers: "answer_reuse", saved: "artifacts", guard: "content_guard" };
const BELOW = new Set(["limits", "web"]);

export function AdminPage() {
  const { can } = usePermissions();
  const extensionTabs = useUiExtensions()
    .flatMap((extension) => (extension.adminTabs ?? []).map((tab) => ({ ...tab, id: `${extension.id}:${tab.id}` })))
    .filter((tab) => can(tab.permission));
  const [params, setParams] = useSearchParams();
  const [scopeKb, setScopeKb] = useState<string | null>(() => getActiveKnowledgeBase() || null);
  const [find, setFind] = useState("");
  const words = useDeferredValue(find.trim());
  const held = useAdminSettings(scopeKb);
  const found = useAdminSettings(scopeKb, words);
  const areas: AdminArea[] = (held.data?.areas ?? [])
    .map((area) => (area.id === "apps" ? { ...area, pages: extensionTabs.map(({ id, label }) => ({ id, label })) } : area))
    .filter((area) => area.pages.length);
  const place = settle(areas, params.get("tab"), extensionTabs);
  const open = (next: string) => {
    const updated = new URLSearchParams(params);
    updated.set("tab", next);
    setParams(updated, { replace: true });
    setFind("");
  };
  if (!can("settings.manage")) {
    return (
      <div className="page">
        <p>Administration is for Contributors and Admins. Search, chat, browsing and downloads remain available.</p>
      </div>
    );
  }
  if (held.isError && !held.data) return <div className="page"><p className="error" role="alert">{serviceErrorMessage(held.error)}</p></div>;
  if (!held.data || !place) return <div className="page"><span className="spinner" /></div>;
  const current = { id: place.page };
  const area = areas.find((one) => one.id === place.area)!;
  const section = PER_KNOWLEDGE_BASE[current.id];
  const scope = { knowledgeBase: section === undefined ? null : scopeKb };
  const here = held.data.settings.filter((one) => one.page === current.id);
  const list = <SettingsList key={current.id} settings={here} knowledgeBase={scope.knowledgeBase} />;
  return (
    <div className="page page--wide admin-page">
      <OpenItem kind="section" id={words || current.id.includes(":") ? null : current.id} />
      <header className="page__header admin-top">
        <h1>Administration</h1>
        <div className="admin-find">
          <Field label="Find a setting">
            <TextInput type="search" value={find} placeholder="Try budget, internet or trash" onChange={(event) => setFind(event.target.value)} />
          </Field>
        </div>
        <PauseAgents paused={held.data.agents_paused} />
      </header>
      <NeedsYou />
      <div className="tabs admin-tabs" role="tablist" aria-label="Administration areas">
        {areas.map((one) => (
          <Button variant="plain" key={one.id} role="tab" aria-selected={!words && one.id === area.id} className={!words && one.id === area.id ? "tab active" : "tab"} onClick={() => open(one.pages[0].id)}>
            {one.label}
          </Button>
        ))}
      </div>
      {words ? (
        <section aria-label="Settings found">
          {found.data && !found.isPlaceholderData && !lookable(found.data.settings, areas).length ? <p className="muted">No setting matches “{words}”.</p> : null}
          <SettingsList title="Found" settings={found.isPlaceholderData ? [] : lookable(found.data?.settings ?? [], areas)} knowledgeBase={null} where={(setting) => pageLabel(areas, setting.page)} />
        </section>
      ) : (
        <>
          <p className="muted small admin-area__says">{area.says}</p>
          {area.pages.length > 1 ? (
            <div className="tabs admin-tabs admin-tabs--pages" role="tablist" aria-label={area.label}>
              {area.pages.map((page) => (
                <Button variant="plain" key={page.id} role="tab" aria-selected={page.id === current.id} className={page.id === current.id ? "tab active" : "tab"} onClick={() => open(page.id)}>
                  {page.label}
                </Button>
              ))}
            </div>
          ) : null}
          {section === undefined ? null : <ScopeBar section={section} knowledgeBase={scopeKb} onChange={setScopeKb} />}
          <ErrorBoundary key={current.id} label="this Admin page">
            {BELOW.has(current.id) ? null : list}
            {current.id === "access" ? <AccessPanel /> : null}
            {current.id === "models" ? <ModelsPanel /> : null}
            {current.id === "usage" ? <UsagePanel /> : null}
            {current.id === "speed" ? <SpeedPanel /> : null}
            {current.id === "health" ? <HealthPanel /> : null}
            {current.id === "telemetry" ? <TelemetryPanel onOpenTab={open} /> : null}
            {current.id === "controls" ? <KillSwitchPanel /> : null}
            {current.id === "limits" ? <LimitsPanel /> : null}
            {current.id === "web" ? <WebResearchPanel scope={scope} /> : null}
            {BELOW.has(current.id) ? list : null}
            {current.id === "web" && can("security.manage") ? <WebSearchPanel /> : null}
            {current.id === "answers" ? <AnswersPanel scope={scope} /> : null}
            {current.id === "agents" ? <AgentsPanel key={scopeKb ?? ""} knowledgeBase={scopeKb} onChange={setScopeKb} /> : null}
            {current.id === "guard" ? <ContentGuardPanel scope={scope} /> : null}
            {current.id === "media" ? <MediaPanel key={scopeKb ?? ""} /> : null}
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
        </>
      )}
    </div>
  );
}

function NeedsYou() {
  const needs = useNeeds();
  const list = needs.data?.needs ?? [];
  if (!list.length) return null;
  return (
    <section className={`banner ${list.some((one) => one.urgent) ? "banner--warn" : "banner--info"}`} aria-label="Things that need you">
      <ul className="admin-needs">
        {list.map((one) => (
          <li key={one.name}>
            <Link to={one.link}>{one.says}</Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

function PauseAgents({ paused }: { paused: boolean }) {
  const client = useQueryClient();
  const change = useMutation({
    mutationFn: () => request("/agent/pause", { method: "POST", body: JSON.stringify({ everyone: true, paused: !paused }) }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["admin-settings"] }),
  });
  return (
    <div>
      <Button data-permission="settings.manage" disabled={change.isPending} onClick={() => change.mutate()}>
        {paused ? "Let agents run again" : "Pause all agents"}
      </Button>
      {change.isError ? <p className="error" role="alert">{serviceErrorMessage(change.error)}</p> : null}
    </div>
  );
}

function ScopeBar({
  section,
  knowledgeBase,
  onChange,
}: {
  section: string;
  knowledgeBase: string | null;
  onChange: (id: string | null) => void;
}) {
  const list = useQuery({ queryKey: ["knowledge-bases"], queryFn: knowledgeBases.list, retry: false, staleTime: 30_000 });
  const scopes = useQuery({
    queryKey: ["setting-scopes", knowledgeBase],
    queryFn: () => api.settingScopes(knowledgeBase),
    retry: false,
  });
  const pooled = (list.data?.knowledge_bases ?? []).filter(
    (entry) => entry.kind !== "configured" && entry.lifecycle !== "purged",
  );
  const chosen = pooled.find((entry) => entry.id === knowledgeBase);
  useEffect(() => {
    if (list.data && knowledgeBase && !chosen) onChange(null);
  }, [list.data, knowledgeBase, chosen, onChange]);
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
