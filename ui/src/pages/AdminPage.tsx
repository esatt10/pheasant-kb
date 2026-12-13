import { Suspense, useState } from "react";
import { AccessPanel } from "../admin/AccessPanel";
import { AnswersPanel } from "../admin/AnswersPanel";
import { AuditPanel } from "../admin/AuditPanel";
import { ControlsPanel } from "../admin/ControlsPanel";
import { FleetPanel } from "../admin/FleetPanel";
import { ModelsPanel } from "../admin/ModelsPanel";
import { PooledKnowledgeBasesPanel } from "../admin/PooledKnowledgeBasesPanel";
import { TelemetryPanel } from "../admin/TelemetryPanel";
import { UsagePanel } from "../admin/UsagePanel";
import { WebResearchPanel } from "../admin/WebResearchPanel";
import { useUiExtensions } from "../extensions";
import { usePermissions } from "../state/permissions";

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
  { id: "fleet", label: "Knowledge bases", permission: "security.manage" },
  // Who did what: the append-only trail of grants, removals and changes.
  { id: "audit", label: "Audit", permission: "security.manage" },
];

/**
 * Administration: who may use the region, the models it offers, what it was
 * used for, and the knowledge bases beside it. Each tab is an adapter over one
 * service the HTTP API and MCP expose as well; the server decides what a
 * caller may do, and a tab the caller has no permission for is not offered.
 */
export function AdminPage() {
  const { can } = usePermissions();
  // An installed extension's tabs follow the region's own (the Harness tab's
  // telemetry, say), each gated on the permission its server routes ask for.
  const extensionTabs = useUiExtensions().flatMap((extension) =>
    (extension.adminTabs ?? []).map((tab) => ({ ...tab, id: `${extension.id}:${tab.id}` })),
  );
  const offered = [...TABS, ...extensionTabs].filter((tab) => can(tab.permission));
  const [tab, setTab] = useState<Tab>("access");
  const current = offered.find((entry) => entry.id === tab) ?? offered[0];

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
      {current.id === "access" ? <AccessPanel /> : null}
      {current.id === "models" ? <ModelsPanel /> : null}
      {current.id === "usage" ? <UsagePanel /> : null}
      {current.id === "telemetry" ? <TelemetryPanel onOpenTab={setTab} /> : null}
      {current.id === "controls" ? <ControlsPanel /> : null}
      {current.id === "web" ? <WebResearchPanel /> : null}
      {current.id === "answers" ? <AnswersPanel /> : null}
      {current.id === "audit" ? <AuditPanel /> : null}
      {current.id === "fleet" ? (
        <>
          {/* The ones sharing this region first, then the fleet's other regions. */}
          <PooledKnowledgeBasesPanel />
          <FleetPanel />
        </>
      ) : null}
      {/* An extension's panel may load on first use; only it waits, not the tabs. */}
      <Suspense fallback={<span className="spinner" />}>
        {extensionTabs.map(({ id, Panel }) => (current.id === id ? <Panel key={id} /> : null))}
      </Suspense>
    </div>
  );
}
