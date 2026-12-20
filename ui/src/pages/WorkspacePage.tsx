import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api, getActiveKnowledgeBase, setActiveKnowledgeBase } from "../api/client";
import { knowledgeBases, type KnowledgeBaseEntry } from "../api/knowledgeBases";

/**
 * The workspace: every knowledge base this region holds, side by side, and
 * which settings are one value for all of them and which each one sets for
 * itself. Opening a knowledge base makes it the one every other page reads
 * (the top bar's switcher, one click shorter).
 *
 * Read from `GET /knowledge-bases` and `GET /settings/scopes`, both asked of
 * the region unbound, so the knowledge base this browser has open cannot hide
 * the others.
 */
export function WorkspacePage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const list = useQuery({ queryKey: ["knowledge-bases"], queryFn: knowledgeBases.list, retry: false });
  const scopes = useQuery({
    queryKey: ["setting-scopes", null],
    queryFn: () => api.settingScopes(null),
    retry: false,
  });

  function open(entry: KnowledgeBaseEntry, configured: string) {
    setActiveKnowledgeBase(entry.id === configured ? null : entry.id);
    // Every cached read belongs to the knowledge base it was asked of.
    void queryClient.resetQueries();
    navigate("/");
  }

  const configured = list.data?.configured ?? "";
  const active = getActiveKnowledgeBase() || configured;
  const entries = (list.data?.knowledge_bases ?? []).filter((entry) => entry.lifecycle !== "purged");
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
      <ul className="workspace__grid" aria-label="Knowledge bases">
        {entries.map((entry) => (
          <li key={entry.id} className={`workspace__card${entry.id === active ? " workspace__card--active" : ""}`}>
            <div className="workspace__card-head">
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
              {entry.lifecycle !== "active" ? <span className="pill">{lifecycleLabel(entry)}</span> : null}
            </div>
            {entry.description ? <p className="small">{entry.description}</p> : null}
            {entry.origins?.length ? (
              <p className="small muted">References: {entry.origins.join(", ")}</p>
            ) : null}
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
            <button
              type="button"
              className="btn btn--small"
              disabled={entry.id === active}
              onClick={() => open(entry, configured)}
            >
              {entry.id === active ? "Open now" : "Open"}
            </button>
          </li>
        ))}
      </ul>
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
