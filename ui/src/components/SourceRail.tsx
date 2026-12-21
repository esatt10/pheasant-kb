import { Button } from "./form";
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

export function SourceRail({
  sources,
  waiting = false,
  error = null,
  readOnly = false,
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
  waiting?: boolean;
  error?: string | null;
  readOnly?: boolean;
  selected: string | null;
  selectedType: string | null;
  onSelect: (name: string | null) => void;
  alsoSelected?: string[];
  onToggle?: (name: string) => void;
  onSelectType: (type: string | null) => void;
  onChanged: () => void;
  onBrowse?: (name: string | null) => void;
}) {
  const [adding, setAdding] = useState(false);
  const client = useQueryClient();
  const summary = useQuery({
    queryKey: ["source-rail-summary"],
    queryFn: () => api.browse({ source: null, path: "" }),
    enabled: !waiting && sources.length > 0,
    staleTime: 30_000,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  useEffect(() => onApiAuthChanged(() => {
    void client.resetQueries({ queryKey: ["source-rail-summary"] });
  }), [client]);
  const bySource = new Map(summary.data?.directories.map(folder => [folder.source, folder]));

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
            <Button size="small"
              onClick={() => onBrowse(selected)}
              title="Browse folders and files beside the chat (@taxonomy)"
            >
              Browse
            </Button>
          ) : null}
          {readOnly ? null : (
            <Button variant="primary" size="small" data-permission="sources.manage"
              onClick={() => setAdding(true)}
              title="Add a folder, repo or URL"
            >
              + Add
            </Button>
          )}
          <TileFold />
        </div>
      </header>
      <div className="pane__body">
        {types.length > 1 ? (
          <div className="source-types" role="group" aria-label="Filter sources by type">
            <Button variant="plain"
              className={`chip${selectedType === null ? " chip--active" : ""}`}
              onClick={() => onSelectType(null)}
              title="Every kind of source"
            >
              all types
            </Button>
            {types.map((type) => (
              <Button variant="plain"
                key={type}
                className={`chip${selectedType === type ? " chip--active" : ""}`}
                onClick={() => onSelectType(selectedType === type ? null : type)}
                title={`Ask only what came from ${type} sources`}
              >
                {type}
              </Button>
            ))}
          </div>
        ) : null}
        <div className="source-list">
          <Button variant="plain"
            className={`source-item${selected === null ? " active" : ""}`}
            onClick={() => onSelect(null)}
          >
            <div className="source-item__top">
              <span className="source-dot" style={{ background: colorForNode("knowledge_base") }} />
              <span className="source-item__name">All sources</span>
            </div>
            <span className="source-item__meta">
              {error
                ? error
                : waiting
                ? "waiting for the knowledge base…"
                : selectedType
                  ? `${visible.length} ${selectedType}`
                  : `${sources.length} indexed`}
              {summary.isSuccess ? ` · ${documents.toLocaleString()} docs` : ""}
            </span>
          </Button>

          {visible.map((source) => {
            const inScope = selected === source.name || alsoSelected.includes(source.name);
            const metrics = bySource.get(source.name);
            const count = metrics?.documents ?? 0;
            return (
            <div
              key={source.id ?? source.name}
              className={`source-item${inScope ? " active" : ""}`}
            >
              <Button variant="plain"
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
              </Button>
              <div className="source-item__actions">
                {onToggle ? (
                  <Button variant="ghost" size="small"
                    aria-pressed={inScope}
                    onClick={() => onToggle(source.name)}
                    title={
                      inScope
                        ? `Stop asking ${source.name}`
                        : `Ask ${source.name} too, beside the sources already selected`
                    }
                  >
                    {inScope ? "− scope" : "+ scope"}
                  </Button>
                ) : null}
                {onBrowse ? (
                  <Button variant="ghost" size="small"
                    onClick={() => onBrowse(source.name)}
                    title={`Browse ${source.name}'s folders and files beside the chat`}
                  >
                    browse
                  </Button>
                ) : null}
                {readOnly ? null : (
                  <Button variant="ghost" size="small" data-permission="sources.manage"
                    onClick={() => sync.mutate(source.name)}
                    disabled={sync.isPending || Boolean(source.syncing)}
                  >
                    {(sync.isPending && sync.variables === source.name) || source.syncing
                      ? "syncing…"
                      : "sync"}
                  </Button>
                )}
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
