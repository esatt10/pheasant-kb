import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, onApiAuthChanged } from "../api/client";
import type { SourceRecord } from "../api/types";
import { QuickAdd } from "./QuickAdd";
import { SourceStatus } from "./SourceStatus";
import { TileFold, TileGrip } from "./Tiles";
import { colorForNode } from "../graph/graphStyles";
import { HealthPill } from "../browser/HealthPill";
import { sourceLabel } from "../util/sourceLabel";

/**
 * The Sources rail.
 *
 * Selecting a source scopes both retrieval and the graph to it — the same
 * "which of my sources am I asking about" control, applied once. "browse"
 * opens it as folders and files in the taxonomy view beside the chat.
 *
 * Several sources at once: "+ scope" on a row (or Ctrl/⌘-click its name) adds
 * it to the selection, and questions are answered from all of them
 * (`source_names`). A plain click still selects that one source alone. The
 * graph and the taxonomy view follow the first selected source.
 */
export function SourceRail({
  sources,
  waiting = false,
  selected,
  selectedType,
  onSelect,
  onSelectType,
  onChanged,
  onBrowse,
  alsoSelected = [],
  onToggle,
}: {
  sources: SourceRecord[];
  /** The sources have not loaded yet (the region may be waking): not "0 indexed". */
  waiting?: boolean;
  selected: string | null;
  selectedType: string | null;
  onSelect: (name: string | null) => void;
  /** Further sources in the selection, beside `selected`. */
  alsoSelected?: string[];
  /** Add a source to the selection, or take it out. */
  onToggle?: (name: string) => void;
  onSelectType: (type: string | null) => void;
  onChanged: () => void;
  /** Open a source (or, with null, every source) in the taxonomy view. */
  onBrowse?: (name: string | null) => void;
}) {
  const [adding, setAdding] = useState(false);
  const client = useQueryClient();
  const summary = useQuery({
    queryKey: ["source-rail-summary"],
    queryFn: () => api.browse({ source: null, path: "" }),
    enabled: !waiting && sources.length > 0,
    staleTime: 30_000,
    // Activity refreshes it when a sync starts or ends; no idle timer.
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  useEffect(() => onApiAuthChanged(() => {
    void client.resetQueries({ queryKey: ["source-rail-summary"] });
  }), [client]);
  const bySource = new Map(summary.data?.directories.map(folder => [folder.source, folder]));

  // Every kind of source present, in a stable order. Rendered only when there
  // is more than one — with a single kind the chips would be a row that can
  // only ever say what the list already says.
  const types = Array.from(new Set(sources.map((source) => source.type).filter(Boolean))).sort();
  const visible = selectedType
    ? sources.filter((source) => source.type === selectedType)
    : sources;
  const documents = visible.reduce((total, source) => total + (bySource.get(source.name)?.documents ?? 0), 0);

  const sync = useMutation({
    mutationFn: (name: string) => api.syncSource(name, "incremental"),
    onSuccess: onChanged,
  });

  return (
    <>
      <header className="pane__header">
        <TileGrip />
        <span className="pane__title">Sources</span>
        <div className="pane__actions">
          {onBrowse ? (
            <button
              className="btn btn--small"
              onClick={() => onBrowse(selected)}
              title="Browse folders and files beside the chat (@taxonomy)"
            >
              Browse
            </button>
          ) : null}
          <button data-permission="sources.manage"
            className="btn btn--small btn--primary"
            onClick={() => setAdding(true)}
            title="Add a folder, repo or URL"
          >
            + Add
          </button>
          <TileFold />
        </div>
      </header>
      <div className="pane__body">
        {types.length > 1 ? (
          <div className="source-types" role="group" aria-label="Filter sources by type">
            <button
              className={`chip${selectedType === null ? " chip--active" : ""}`}
              onClick={() => onSelectType(null)}
              title="Every kind of source"
            >
              all types
            </button>
            {types.map((type) => (
              <button
                key={type}
                className={`chip${selectedType === type ? " chip--active" : ""}`}
                onClick={() => onSelectType(selectedType === type ? null : type)}
                title={`Ask only what came from ${type} sources`}
              >
                {type}
              </button>
            ))}
          </div>
        ) : null}
        <div className="source-list">
          <button
            className={`source-item${selected === null ? " active" : ""}`}
            onClick={() => onSelect(null)}
          >
            <div className="source-item__top">
              <span className="source-dot" style={{ background: colorForNode("knowledge_base") }} />
              <span className="source-item__name">All sources</span>
            </div>
            <span className="source-item__meta">
              {waiting
                ? "waiting for the knowledge base…"
                : selectedType
                  ? `${visible.length} ${selectedType}`
                  : `${sources.length} indexed`}
              {summary.isSuccess ? ` · ${documents.toLocaleString()} docs` : ""}
            </span>
          </button>

          {visible.map((source) => {
            const inScope = selected === source.name || alsoSelected.includes(source.name);
            const metrics = bySource.get(source.name);
            const count = metrics?.documents ?? 0;
            return (
            // The row is a plain container holding two siblings — selecting the
            // source and syncing it are separate actions, so nesting the sync
            // button inside the select button would be invalid markup and would
            // give screen readers one control where there are two.
            <div
              key={source.id ?? source.name}
              className={`source-item${inScope ? " active" : ""}`}
            >
              <button
                className="source-item__select"
                data-telemetry-action="source.select"
                onClick={(event) =>
                  onToggle && (event.ctrlKey || event.metaKey)
                    ? onToggle(source.name)
                    : onSelect(selected === source.name && !alsoSelected.length ? null : source.name)
                }
                title={`${source.path}${onToggle ? " — Ctrl/⌘-click to add to the selection" : ""}`}
              >
                <span className="source-item__top">
                  <span className="source-dot" style={{ background: colorForNode("source") }} />
                  <span className="source-item__name" title={source.name}>{sourceLabel(source.name)}</span>
                  <span className="source-item__count" title={summary.isSuccess
                    ? `${count.toLocaleString()} indexed documents · ${documents ? (100 * count / documents).toFixed(1) : "0"}% of visible documents`
                    : "Document counts are loading"}>
                    {summary.isSuccess ? `${count.toLocaleString()} doc${count === 1 ? "" : "s"}` : "—"}
                  </span>
                </span>
                <span className="source-item__meta">
                  <span className="pill">{source.type}</span>
                  {source.syncing ? (
                    <span className="thinking">
                      <span className="spinner" /> syncing…
                    </span>
                  ) : source.sync_error ? (
                    <span className="error" title={source.sync_error}>
                      sync failed
                    </span>
                  ) : source.last_status ? (
                    metrics ? <span>{source.last_status}</span> : <SourceStatus source={source} />
                  ) : null}
                  <HealthPill health={metrics?.health} />
                </span>
                <span className="source-item__path">
                  {source.uploaded_archives?.length
                    ? `Archives: ${source.uploaded_archives.join(", ")}`
                    : source.path}
                </span>
              </button>
              <div className="source-item__actions">
                {onToggle ? (
                  <button
                    className="btn btn--small btn--ghost"
                    aria-pressed={inScope}
                    onClick={() => onToggle(source.name)}
                    title={
                      inScope
                        ? `Stop asking ${source.name}`
                        : `Ask ${source.name} too, beside the sources already selected`
                    }
                  >
                    {inScope ? "− scope" : "+ scope"}
                  </button>
                ) : null}
                {onBrowse ? (
                  <button
                    className="btn btn--small btn--ghost"
                    onClick={() => onBrowse(source.name)}
                    title={`Browse ${source.name}'s folders and files beside the chat`}
                  >
                    browse
                  </button>
                ) : null}
                <button data-permission="sources.manage"
                  className="btn btn--small btn--ghost"
                  onClick={() => sync.mutate(source.name)}
                  disabled={sync.isPending || Boolean(source.syncing)}
                >
                  {(sync.isPending && sync.variables === source.name) || source.syncing
                    ? "syncing…"
                    : "sync"}
                </button>
              </div>
            </div>
            );
          })}
        </div>
      </div>

      {adding ? (
        <QuickAdd
          onClose={() => setAdding(false)}
          onAdded={() => {
            setAdding(false);
            onChanged();
          }}
        />
      ) : null}
    </>
  );
}
