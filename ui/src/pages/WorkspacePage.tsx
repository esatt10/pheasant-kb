import { useState } from "react";
import { PickItem, itemMark } from "../agent/OpenItem";
import { useQuery } from "@tanstack/react-query";
import { Button } from "../components/form";
import { useNavigate } from "react-router-dom";
import { api, getActiveKnowledgeBase, setActiveKnowledgeBase } from "../api/client";
import { knowledgeBases, type KnowledgeBaseEntry } from "../api/knowledgeBases";
import { ExportPackDialog } from "../packs/ExportPackDialog";
import { HeldPackDialog } from "../packs/HeldPackDialog";
import { OpenPackDialog } from "../packs/OpenPackDialog";
import { PackRequests } from "../packs/PackRequests";
import { ServeDialog } from "../packs/ServeDialog";
import { ServedDialog } from "../packs/ServedDialog";
import { builderHref } from "../sources/composed";
import { badgeLine, needsAttention, sentence } from "../packs/words";

export function WorkspacePage() {
  const navigate = useNavigate();
  const [exporting, setExporting] = useState<KnowledgeBaseEntry | null>(null);
  const [opening, setOpening] = useState(false);
  const [versions, setVersions] = useState<KnowledgeBaseEntry | null>(null);
  const [serve, setServe] = useState<KnowledgeBaseEntry | null>(null);
  const [served, setServed] = useState<string | null>(null);
  const list = useQuery({ queryKey: ["knowledge-bases"], queryFn: knowledgeBases.list, retry: false });
  const scopes = useQuery({
    queryKey: ["setting-scopes", null],
    queryFn: () => api.settingScopes(null),
    retry: false,
  });

  function open(entry: KnowledgeBaseEntry, configured: string) {
    setActiveKnowledgeBase(entry.id === configured ? null : entry.id);
    navigate("/");
  }

  const configured = list.data?.configured ?? "";
  const active = getActiveKnowledgeBase() || configured;
  const entries = (list.data?.knowledge_bases ?? []).filter((entry) => entry.lifecycle !== "purged");
  const servedEntry = entries.find((entry) => entry.id === served);
  const totals = entries.reduce(
    (sum, entry) => ({ documents: sum.documents + entry.documents, sources: sum.sources + entry.source_count }),
    { documents: 0, sources: 0 },
  );
  const sections = scopes.data?.sections ?? [];
  return (
    <div className="page workspace">
      <h1>Workspace</h1>
      <p className="muted">
        Every knowledge base in this region. Each one has its own sources, documents, watches, artifacts,
        quality runs and graph; opening one makes it the knowledge base every page reads.
      </p>
      {list.isLoading ? <p className="muted">Loading…</p> : null}
      {list.isError ? <p className="error">{(list.error as Error).message}</p> : null}
      {list.data ? (
        <p className="small muted">
          {entries.length} knowledge base{entries.length === 1 ? "" : "s"} · {totals.sources} sources ·{" "}
          {totals.documents.toLocaleString()} documents
        </p>
      ) : null}
      <div className="workspace__actions">
        <Button data-permission="sources.manage" onClick={() => setOpening(true)}>Open a pack or invitation</Button>
      </div>
      <PackRequests />
      <ul className="workspace__grid" aria-label="Knowledge bases">
        {entries.map((entry) => (
          <li key={entry.id} {...itemMark("knowledge_base", entry.id)} className={`workspace__card${entry.id === active ? " workspace__card--active" : ""}`}>
            <div className="workspace__card-head">
              <PickItem kind="knowledge_base" id={entry.id} name={entry.name} />
              <h2>{entry.name}</h2>
              {entry.id === active ? <span className="pill pill--accent">Open</span> : null}
              {entry.id === configured ? <span className="pill">Region's own</span> : null}
              {entry.kind === "composed" || entry.composition_mode === "reference" ? (
                <span className="pill">◇ Composed · read-only</span>
              ) : null}
              {entry.kind === "task" ? (
                <span className="pill">
                  ⏱ Task{entry.lease_expires_at ? ` · expires ${new Date(entry.lease_expires_at).toLocaleTimeString()}` : ""}
                </span>
              ) : null}
              {entry.kind === "served" ? <span className="pill">Served{entry.served?.by ? ` by ${entry.served.by}` : " to you"}</span> : null}
              {entry.kind === "served" && entry.served?.status !== "active" ? <span className="pill pill--warn">{sentence(entry.served?.status ?? "ended")}</span> : null}
              {entry.pack ? <span className="pill">{badgeLine(entry.pack)}</span> : null}
              {entry.pack && needsAttention(entry.pack) ? <span className="pill pill--warn">{sentence(entry.pack.status)}</span> : null}
              {entry.lifecycle !== "active" && entry.kind !== "served" ? <span className="pill">{lifecycleLabel(entry)}</span> : null}
            </div>
            {entry.description ? <p className="small">{entry.description}</p> : null}
            {entry.origins?.length ? (
              <p className="small muted">References: {entry.origins.join(", ")}</p>
            ) : null}
            {entry.kind === "served" ? null : (
            <dl className="workspace__facts small">
              <dt>Documents</dt>
              <dd>{entry.documents.toLocaleString()}</dd>
              <dt>Sources</dt>
              <dd>{entry.source_count}</dd>
              <dt>Status</dt>
              <dd>{entry.status}</dd>
              <dt>Last indexed</dt>
              <dd>{entry.last_indexed_at ? new Date(entry.last_indexed_at).toLocaleString() : "Never"}</dd>
            </dl>
            )}
            <div className="workspace__actions">
              <Button size="small"
                disabled={entry.id === active}
                onClick={() => open(entry, configured)}
              >
                {entry.id === active ? "Open now" : "Open"}
              </Button>
              {entry.kind === "composed" ? <Button size="small" data-permission="knowledge.build" aria-label={`Edit ${entry.name}`} onClick={() => navigate(builderHref(entry.id))}>Edit</Button> : null}
              {entry.pack && entry.pack.mode !== "copy" ? (
                <Button size="small" aria-label={`Versions of ${entry.name}`} onClick={() => setVersions(entry)}>
                  Versions
                </Button>
              ) : null}
              {entry.kind === "served" ? (
                <Button size="small" aria-label={`Settings of ${entry.name}`} onClick={() => setServed(entry.id)}>Settings</Button>
              ) : null}
              {entry.lifecycle === "active" && entry.kind !== "served" ? (
                <Button size="small" aria-label={`Serve ${entry.name}`} onClick={() => setServe(entry)}>Serve</Button>
              ) : null}
              {entry.lifecycle === "active" && entry.kind !== "served" ? (
                <Button size="small" aria-label={`Export ${entry.name} as a pack`} onClick={() => setExporting(entry)}>
                  Export pack
                </Button>
              ) : null}
            </div>
          </li>
        ))}
      </ul>
      {exporting ? <ExportPackDialog knowledgeBase={exporting.id} name={exporting.name} onClose={() => setExporting(null)} /> : null}
      {serve ? <ServeDialog knowledgeBase={serve.id} name={serve.name} onClose={() => setServe(null)} /> : null}
      {servedEntry ? <ServedDialog entry={servedEntry} onClose={() => setServed(null)} /> : null}
      {versions ? <HeldPackDialog knowledgeBase={versions.id} name={versions.name} onClose={() => setVersions(null)} /> : null}
      {opening ? (
        <OpenPackDialog
          onClose={() => setOpening(false)}
          onOpened={(id) => {
            setOpening(false);
            setActiveKnowledgeBase(id);
            navigate("/");
          }}
        />
      ) : null}
      {sections.length ? (
        <section className="section workspace__scopes" aria-labelledby="workspace-scopes">
          <h2 className="section__title" id="workspace-scopes">
            Where settings apply
          </h2>
          <p className="muted small">
            A workspace setting is one value for every knowledge base. A per-knowledge-base setting starts
            from the workspace default, and an Admin can set it for one knowledge base in Admin, with the
            selector above each tab.
          </p>
          <table className="data-table">
            <thead>
              <tr>
                <th>Setting</th>
                <th>Applies to</th>
                <th>Changed in</th>
              </tr>
            </thead>
            <tbody>
              {sections.map((section) => (
                <tr key={section.section}>
                  <td>{section.label}</td>
                  <td>
                    {section.scope === "knowledge_base" && section.per_knowledge_base.length
                      ? `Each knowledge base (${section.per_knowledge_base.map((key) => key.replace(/_/g, " ")).join(", ")})`
                      : "The whole workspace"}
                  </td>
                  <td className="muted">{section.where}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      ) : null}
    </div>
  );
}

function lifecycleLabel(entry: KnowledgeBaseEntry): string {
  if (entry.lifecycle === "archived") return "Archived";
  if (entry.lifecycle === "purge_scheduled") return "Being removed";
  return entry.lifecycle;
}
