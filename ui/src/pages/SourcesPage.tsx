import "../sources/sources-page.css";
import { OpenItem, PickItem, itemMark } from "../agent/OpenItem";
import { Button, SegmentedControl, TextInput, serviceErrorMessage } from "../components/form";
import { Fragment, Suspense, lazy, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, api } from "../api/client";
import type { SourceRecord, VisibilityToken } from "../api/types";
import { trackWrite } from "../state/receipts";
import { SourceSyncProgress, formatDuration } from "../components/SyncProgress";
import { OverflowMenu, type OverflowItem } from "../components/OverflowMenu";
import { useActivity, useSourceSyncReceipt } from "../activity/ActivityProvider";
import { caption, stateLabel, type ActivityItem } from "../activity/model";
import { useUiExtensions, type SourceUi } from "../extensions";
import { TaxonomyOutline } from "../sources/TaxonomyOutline";
import { LoadCard } from "../activity/LoadCard";
import { QuickAdd } from "../components/QuickAdd";
import { LiveSourcesPanel } from "../sources/LiveSources";
import { ConnectionsPanel } from "../sources/Connections";
import { ExaWebsetLink } from "../sources/ExaWebsetLink";
import { NeedsBrowser, SourceStatus } from "../components/SourceStatus";
import { SkeletonRows } from "../components/Skeleton";
import { useSession } from "../state/session";
import { ExportPanel } from "../browser/ExportButton";
import { FoundVideos } from "../sources/FoundVideos";
import { TablesPanel } from "../sources/TablesPanel";
import { pollEvery, pollWhile } from "../api/polling";
import { useActiveKnowledgeBase } from "../api/activeKnowledgeBase";
import { ComposedFrom } from "../sources/ComposedFrom";
import { SourceSharing } from "../packs/SourceSharing";
import { isComposed, isReadOnlySource, readOnlyActions } from "../sources/composed";

const AddSourceWizard = lazy(() => import("../sources/AddSourceWizard").then((module) => ({ default: module.AddSourceWizard })));
const SourceUse = lazy(() => import("../learning/SourceUse").then((module) => ({ default: module.SourceUse })));

const OTHER_SYNC_MODES: { mode: string; label: string }[] = [
  { mode: "full", label: "Full re-sync" },
  { mode: "validate_only", label: "Validate only" },
  { mode: "repair", label: "Repair" },
];

export function hasTaxonomy(source: SourceRecord): boolean {
  if (!source.config_json) return false;
  try {
    const config = JSON.parse(source.config_json) as { taxonomy?: { enabled?: boolean } };
    return Boolean(config.taxonomy?.enabled);
  } catch {
    return false;
  }
}

export function SourcesPage() {
  const sourceExtensions = useUiExtensions().flatMap((extension) => extension.sources ?? []);
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const { dispatch } = useSession();
  const sources = useQuery({
    queryKey: ["sources"],
    queryFn: api.sources,
    refetchInterval: pollWhile<SourceRecord[]>((data) => (data?.some((s) => s.syncing) ? 1000 : false)),
  });
  const active = useActiveKnowledgeBase();
  const composed = isComposed(active.entry);
  const monitor = useQuery({ queryKey: ["ingest-monitor"], queryFn: api.ingestMonitor });
  const me = useQuery({ queryKey: ["capabilities"], queryFn: api.me, retry: false, staleTime: 10_000 });
  const browserJobs = useQuery({ queryKey: ["browser-jobs"], queryFn: api.browserJobs, enabled: me.data?.person === true, refetchInterval: pollEvery(60_000) });
  const [showWizard, setShowWizard] = useState(false);
  const [editingSource, setEditingSource] = useState<SourceRecord | null>(null);
  const [extensionEditor, setExtensionEditor] = useState<{ Editor: SourceUi["Editor"]; source?: SourceRecord } | null>(null);
  const [patch, setPatch] = useState<string | null>(null);
  const [outlineFor, setOutlineFor] = useState<string | null>(null);
  const [exportFor, setExportFor] = useState<string | null>(null);

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["sources"] });
    queryClient.invalidateQueries({ queryKey: ["graph"] });
    queryClient.invalidateQueries({ queryKey: ["overview"] });
  };

  const { items: activity, noteRequested, startSync } = useActivity();
  const pendingBySource = new Map<string, ActivityItem>();
  for (const item of activity) {
    if (item.active && item.source && item.state !== "running" && item.state !== "stalled" && !pendingBySource.has(item.source)) {
      pendingBySource.set(item.source, item);
    }
  }
  const [notice, setNotice] = useState<SyncNotice | null>(null);
  const [params, setParams] = useSearchParams();
  const filter = params.get("filter") ?? "";
  const visibleSources = sources.data?.filter((source) =>
    source.name.toLowerCase().includes(filter.trim().toLowerCase()),
  );

  const sync = useMutation({
    mutationFn: ({ name, mode }: { name: string; mode: string }) => api.syncSource(name, mode),
    onMutate: ({ name, mode }) => noteRequested(name, mode === "incremental" ? `Sync ${name}` : `Sync ${name} (${mode})`),
    onSuccess: (data, { name, mode }) => {
      const status = (data as { status?: string }).status;
      const token = (data as { visibility?: VisibilityToken | null }).visibility;
      if (token?.token) trackWrite({ label: mode === "incremental" ? `Sync ${name}` : `Sync ${name} (${mode})`, source: name, token });
      const tasks = (data as { queued_tasks?: string[] }).queued_tasks ?? [];
      if (status === "queued") {
        setNotice({
          kind: "warn",
          text: `${name}: queued for an indexer${tasks[0] ? ` (task ${tasks[0]})` : ""}. This replica publishes syncs rather than running them; the source shows as indexing once an indexer claims it.`,
          awaiting: name,
        });
      } else if (status === "already_syncing") {
        setNotice({
          kind: "info",
          text: `${name} is already syncing — another job holds it, so no second sync was started. Changes since it began are picked up by the next one.`,
        });
      } else {
        setNotice(null);
      }
      invalidate();
    },
    onError: (error, variables) => {
      if (error instanceof ApiError && error.code === "REGION_BUSY") {
        setNotice({
          kind: "warn",
          text: `${variables.name}: the region is busy (${error.message}). Nothing was started; it is safe to retry.`,
          retry: variables,
        });
      } else {
        setNotice({ kind: "error", text: `${variables.name}: ${(error as Error).message}` });
      }
    },
  });
  const disable = useMutation({
    mutationFn: (name: string) => api.disableSource(name),
    onSuccess: invalidate,
  });
  const remove = useMutation({
    mutationFn: (name: string) => api.removeSource(name),
    onSuccess: (data, name) => {
      const tasks = (data as { queued_tasks?: string[] }).queued_tasks ?? [];
      setNotice(
        data.status === "removal_queued"
          ? {
              kind: "info",
              text: `${name}: removal queued for the indexer${tasks[0] ? ` (task ${tasks[0]})` : ""}. The source is disabled now and leaves the list once the indexer has removed it.`,
            }
          : null,
      );
      invalidate();
    },
    onError: (error, name) =>
      setNotice({ kind: "error", text: `${name}: ${(error as Error).message}` }),
  });
  const promote = useMutation({
    mutationFn: (name: string) => api.promoteSource(name, false),
    onSuccess: (data) => setPatch(data.yaml_patch),
  });

  return (
    <div className="page page--wide sources-page">
      <OpenItem kind="source" id={outlineFor ?? exportFor} />
      <div className="page__header sources-page__header">
        <div><p className="sources-page__eyebrow">Knowledge base</p><h1>Sources</h1><p className="muted">Bring your knowledge together and keep it up to date.</p></div>
        <div className="button-row">
          <Button data-permission="sources.manage" onClick={() => setShowWizard(true)}>
            Advanced…
          </Button>
          {sourceExtensions.map(({ type, addLabel, Editor }) => (
            <Button key={type} data-permission="sources.manage" onClick={() => setExtensionEditor({ Editor })}>
              {addLabel}
            </Button>
          ))}
        </div>
      </div>

      <SegmentedControl
        aria-label="Sources view"
        value={params.get("view") === "usage" ? "usage" : "all"}
        onChange={(next: "all" | "usage") => setParams(next === "usage" ? { view: next } : {})}
        options={[{ value: "all", label: "All sources" }, { value: "usage", label: "Usage" }]}
      />
      {params.get("view") === "usage" ? <Suspense fallback={<SkeletonRows label="Loading usage" />}><SourceUse /></Suspense> : <>
      {composed && active.id ? <ComposedFrom id={active.id} /> : null}
      <div data-permission="sources.manage"><QuickAdd inline onClose={() => {}} onAdded={invalidate} /></div>
      <LoadCard />

      {sources.isLoading && (
        <SkeletonRows label="Loading sources" />
      )}
      {notice && !superseded(notice, pendingBySource) ? (
        <div className={`banner banner--${notice.kind} sync-notice`} role="status">
          <span>{notice.text}</span>
          {notice.retry ? (
            <Button size="small" data-permission="sources.manage" onClick={() => sync.mutate(notice.retry!)}>
              Retry
            </Button>
          ) : null}
          <Button variant="ghost" size="small" onClick={() => setNotice(null)}>
            Dismiss
          </Button>
        </div>
      ) : null}
      {sources.isError && (
        <div className="banner banner--error" role="alert">{serviceErrorMessage(sources.error)}</div>
      )}

      <div className="sources-page__layout"><section aria-labelledby="your-sources-heading">
      <div className="sources-page__section-heading">
        <h2 id="your-sources-heading">Your sources <span className="muted">{visibleSources?.length ?? ""}</span></h2>
        <TextInput type="search" aria-label="Filter sources by name"
          placeholder="Filter by name" value={filter} onChange={(event) => {
            const next = new URLSearchParams(params);
            if (event.target.value) next.set("filter", event.target.value);
            else next.delete("filter");
            setParams(next, { replace: true });
          }} />
      </div>
      <div className="table-scroll table-scroll--cards">
        <table className="data-table data-table--cards">
        <thead>
          <tr>
            <th>Name</th>
            <th>Type</th>
            <th>Path</th>
            <th>Status</th>
            <th style={{ textAlign: "right" }}>Actions</th>
          </tr>
        </thead>
        <tbody>
          {visibleSources?.map((source: SourceRecord) => {
            const extension = sourceExtensions.find((entry) => entry.type === source.type);
            const appearance = extension?.appearance(source);
            const detection = monitor.data?.sources.find((row) => row.source === source.name)?.freshness.detection;
            return (
            <Fragment key={source.id}>
            <tr className={source.enabled ? "" : "row--disabled"} {...itemMark("source", source.name)}>
              <td className="source-name-cell">
                <PickItem kind="source" id={source.name} name={source.name} />
                {source.name}
                {source.uploaded_archives?.length ? (
                  <div className="muted small">ZIP: {source.uploaded_archives.join(", ")}</div>
                ) : null}
                <SourceTeam source={source} />
                <SourceSharing source={source.name} readOnly={isReadOnlySource(composed, source)} />
              </td>
              <td data-label="Type">
                <span className="pill">{appearance?.label ?? source.type}</span>
              </td>
              <td className="path-cell" data-label="Path" title={appearance ? undefined : source.path}>
                {appearance ? <span className="muted">{appearance.pathLabel}</span> : source.type === "pack" ? <span className="muted">Not attached</span> : source.path}
              </td>
              <td className="muted small" data-label="Status">
                {source.syncing ? (
                  <span
                    className={`thinking${source.progress?.stalled ? " thinking--stalled" : ""}`}
                  >
                    <span className="spinner" />{" "}
                    {source.progress?.stalled ? "no progress" : (source.progress?.phase ?? "syncing…")}
                  </span>
                ) : pendingBySource.has(source.name) ? (
                  <PendingState item={pendingBySource.get(source.name)!} />
                ) : source.sync_error ? (
                  <span className="error" title={source.sync_error}>
                    sync failed
                  </span>
                ) : (
                  <SourceStatus source={source} />
                )}
                <NeedsBrowser jobs={(browserJobs.data ?? []).filter((job) => job.source === source.name)} />
                <div>
                  Detection: {detection?.mode ? `${detection.mode} · ` : ""}{detection?.schedule ?? "Unknown"} · Provider check: {detection?.last_provider_check_at
                    ? new Date(detection.last_provider_check_at).toLocaleString() : "unknown"}
                  {detection?.coverage ? ` · ${detection.coverage.checked}/${detection.coverage.listed ?? "?"} pages checked` : ""}
                </div>
                {(() => {
                  const meas = monitor.data?.sources.find((row) => row.source === source.name)?.freshness.measured;
                  if (!meas) return null;
                  return (
                    <div>
                      Measured visibility: p50 {meas.p50_seconds ?? "—"}s · p95 {meas.p95_seconds ?? "—"}s ({meas.documents} docs)
                    </div>
                  );
                })()}
                {source.repository?.managed ? (
                  <div
                    className={
                      source.repository.fresh || repositoryVerificationPending(source)
                        ? ""
                        : "error"
                    }
                    title={repositoryFreshnessTitle(source)}
                  >
                    remote{" "}
                    {source.repository.fresh
                      ? "current"
                      : repositoryVerificationPending(source)
                        ? "verification pending"
                        : "not verified"}
                    {source.repository.indexed_commit
                      ? ` · ${source.repository.indexed_commit.slice(0, 8)}`
                      : ""}
                  </div>
                ) : null}
              </td>
              <td className="actions-cell">
                {isReadOnlySource(composed, source) ? null : <SourceSyncButton source={source.name} syncing={Boolean(source.syncing)} queued={pendingBySource.has(source.name)} onSync={() => void startSync(source.name)} />}
                <OverflowMenu
                  label={`More for ${source.name}`}
                  items={sourceActions({
                    readOnly: isReadOnlySource(composed, source),
                    source,
                    appearance,
                    exporting: exportFor === source.name,
                    outlining: outlineFor === source.name,
                    busy: Boolean(source.syncing),
                    onSync: (mode) => sync.mutate({ name: source.name, mode }),
                    onEdit: () => (extension ? setExtensionEditor({ Editor: extension.Editor, source }) : setEditingSource(source)),
                    onBrowse: () => {
                      dispatch({ type: "open-browser", source: source.name, path: "" });
                      navigate("/");
                    },
                    onExport: () => setExportFor(exportFor === source.name ? null : source.name),
                    onOutline: () => setOutlineFor(outlineFor === source.name ? null : source.name),
                    onPromote: () => promote.mutate(source.name),
                    onDisable: () => disable.mutate(source.name),
                    onRemove: () => remove.mutate(source.name),
                  })}
                />
                {remove.isPending && remove.variables === source.name ? <span className="muted small">removing…</span> : null}
              </td>
            </tr>
            {source.progress ? (
              <tr className="row--progress">
                <td colSpan={5}>
                  <SourceSyncProgress row={source.progress} />
                </td>
              </tr>
            ) : null}
            {exportFor === source.name ? (
              <tr className="row--export">
                <td colSpan={5}>
                  <ExportPanel source={source.name} />
                </td>
              </tr>
            ) : null}
            {outlineFor === source.name ? (
              <tr>
                <td colSpan={5}>
                  <TaxonomyOutline sourceName={source.name} />
                </td>
              </tr>
            ) : null}
            </Fragment>
            );
          })}
          {visibleSources?.length === 0 ? (
            <tr>
              <td colSpan={5} className="muted small" style={{ textAlign: "center" }}>
                {filter ? "No sources match this filter." : "No sources yet."}
              </td>
            </tr>
          ) : null}
        </tbody>
        </table>
      </div>

      </section>
      <aside className="sources-page__side" aria-label="Live sources and recent activity">
      {composed ? null : <LiveSourcesPanel />}
      <div className="sources-page__activity">
        <h2 id="sources-activity-heading">Recent activity</h2>
        <div className="sources-page__activity-card">
          {activity.length ? (
            <ul>
              {activity.slice(0, 4).map((item) => (
                <li key={item.id}>
                  <strong>{item.label}</strong>
                  <p className="muted small">{[stateLabel(item), caption(item)].filter(Boolean).join(" · ")}</p>
                </li>
              ))}
            </ul>
          ) : <p className="muted small">No recent activity.</p>}
          <Link to="/activity">View all activity →</Link>
        </div>
      </div>
      </aside>
      </div>

      <ConnectionsPanel />

      <ExaWebsetLink />

      <FoundVideos />
      <TablesPanel />

      {showWizard && <Suspense fallback={null}><AddSourceWizard onClose={() => setShowWizard(false)} /></Suspense>}
      {editingSource && (
        <Suspense fallback={null}><AddSourceWizard source={editingSource} onClose={() => setEditingSource(null)} /></Suspense>
      )}
      {extensionEditor && <extensionEditor.Editor source={extensionEditor.source} onClose={() => setExtensionEditor(null)} />}

      {patch && (
        <div className="modal-scrim" onClick={() => setPatch(null)}>
          <div className="modal modal--narrow" onClick={(e) => e.stopPropagation()}>
            <header className="modal__header">
              <h2>YAML patch</h2>
              <Button variant="plain" className="btn btn--ghost btn--icon" aria-label="Close" onClick={() => setPatch(null)}>
                ✕
              </Button>
            </header>
            <p className="muted small">
              Add this to your pheasant.yaml to make the source durable across restarts.
            </p>
            <pre className="content-block">{patch}</pre>
          </div>
        </div>
      )}
      </>}
    </div>
  );
}

function SourceSyncButton({ source, syncing, queued, onSync }: { source: string; syncing: boolean; queued: boolean; onSync: () => void }) {
  const receipt = useSourceSyncReceipt(source);
  const { forgetSyncReceipt } = useActivity();
  const [stopping, setStopping] = useState(false);
  const [stopError, setStopError] = useState("");
  const pending = syncing || queued || Boolean(receipt?.pending);
  const stop = async () => {
    setStopping(true);
    setStopError("");
    try {
      await api.cancelSync(source);
    } catch (e) {
      setStopError(e instanceof Error ? e.message : "Could not stop sync");
    } finally {
      setStopping(false);
    }
  };
  return <>
    <Button variant="primary" size="small" data-permission="sources.manage" data-sync-origin={source} disabled={pending} onClick={onSync}>
      {syncing ? "Syncing…" : receipt?.error ? "Unconfirmed" : pending ? "Queued" : "Sync"}
    </Button>
    {(syncing || queued) && (
      <Button variant="danger" size="small" data-permission="sources.manage" disabled={stopping} onClick={() => void stop()}>
        {stopping ? "Stopping…" : "Stop"}
      </Button>
    )}
    {stopError && <span className="error small" role="alert">{stopError}</span>}
    {receipt && <span className="source-receipt">{receipt.error ? <span className="error" role="alert">{receipt.error} </span> : null}{receipt.receipt.requestId ? <Link data-sync-origin={source} to={receipt.href}>View sync activity</Link> : null}{!receipt.pending || receipt.error ? <Button variant="ghost" size="small" onClick={() => forgetSyncReceipt(source)} aria-label={`Dismiss sync receipt for ${source}`}>Dismiss</Button> : null}</span>}
  </>;
}

function repositoryFreshnessTitle(source: SourceRecord): string {
  const repository = source.repository;
  if (!repository) return "";
  return [
    repository.remote_url,
    repository.tracking_ref ? `tracking: ${repository.tracking_ref}` : null,
    repository.remote_commit ? `remote: ${repository.remote_commit}` : null,
    repository.local_commit ? `checkout: ${repository.local_commit}` : null,
    repository.indexed_commit ? `indexed: ${repository.indexed_commit}` : null,
  ]
    .filter(Boolean)
    .join("\n");
}

function repositoryVerificationPending(source: SourceRecord): boolean {
  return Boolean(
    source.repository?.managed &&
      !source.repository.fresh &&
      !source.repository.indexed_commit &&
      source.last_status === "registered",
  );
}

function sourceActions({
  readOnly,
  source,
  appearance,
  exporting,
  outlining,
  busy,
  onSync,
  onEdit,
  onBrowse,
  onExport,
  onOutline,
  onPromote,
  onDisable,
  onRemove,
}: {
  readOnly: boolean;
  source: SourceRecord;
  appearance: ReturnType<SourceUi["appearance"]> | undefined;
  exporting: boolean;
  outlining: boolean;
  busy: boolean;
  onSync: (mode: string) => void;
  onEdit: () => void;
  onBrowse: () => void;
  onExport: () => void;
  onOutline: () => void;
  onPromote: () => void;
  onDisable: () => void;
  onRemove: () => void;
}): OverflowItem[] {
  const items: OverflowItem[] = [
    { id: "browse", label: titleCase(appearance?.browseLabel ?? "Browse files"), onSelect: onBrowse },
    { id: "export", label: exporting ? "Hide export" : "Export documents", onSelect: onExport },
  ];
  if (hasTaxonomy(source) && appearance?.outline !== false) {
    items.push({ id: "outline", label: outlining ? "Hide outline" : "Show outline", onSelect: onOutline });
  }
  if (appearance?.link) items.push({ id: "link", label: appearance.link.label, to: appearance.link.to });
  items.push({ id: "edit", label: titleCase(appearance?.editLabel ?? "Edit"), permission: "sources.manage", onSelect: onEdit, separated: true });
  for (const { mode, label } of OTHER_SYNC_MODES) {
    items.push({ id: `sync-${mode}`, label, permission: "sources.manage", disabled: busy, onSelect: () => onSync(mode) });
  }
  items.push(
    { id: "promote", label: "Promote to YAML", permission: "security.manage", onSelect: onPromote, separated: true },
    { id: "disable", label: "Disable", permission: "sources.manage", onSelect: onDisable },
    {
      id: "remove",
      label: "Remove…",
      confirm: `Confirm: remove ${source.name}`,
      danger: true,
      permission: "sources.manage",
      onSelect: onRemove,
    },
  );
  return readOnlyActions(items, readOnly);
}

function titleCase(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

interface SyncNotice {
  kind: "info" | "warn" | "error";
  text: string;
  retry?: { name: string; mode: string };
  awaiting?: string;
}

function superseded(notice: SyncNotice, pending: Map<string, ActivityItem>): boolean {
  if (!notice.awaiting) return false;
  const item = pending.get(notice.awaiting);
  return !item || item.state !== "waiting";
}

function PendingState({ item }: { item: ActivityItem }) {
  const tone = item.state === "claimed" ? "pill--accent" : item.lapsed ? "pill--danger" : "pill--warn";
  const word =
    item.state === "requested"
      ? "requested"
      : item.state === "claimed"
        ? `claimed${item.claimed_by ? ` · ${item.claimed_by}` : ""}`
        : item.retry
          ? "retry scheduled"
          : "waiting for an indexer";
  return (
    <span className="source-queue-state" title={caption(item)}>
      <span className={`pill ${tone}`}>{word}</span>
      {item.waiting_seconds != null ? <span className="mono">{formatDuration(item.waiting_seconds)}</span> : null}
    </span>
  );
}

const SHARING_TYPES = new Set(["gdrive", "sharepoint"]);

function SourceTeam({ source }: { source: SourceRecord }) {
  const queryClient = useQueryClient();
  const settle = { onSuccess: () => queryClient.invalidateQueries({ queryKey: ["sources"] }) };
  const owner = useMutation({ mutationFn: (value: string | null) => api.setSourceOwner(source.name, value), ...settle });
  const refresh = useMutation({ mutationFn: () => api.refreshSourcePermissions(source.name), ...settle });
  const sharing = SHARING_TYPES.has(source.type);
  return (
    <div className="muted small source-team">
      {source.owner ? `Owner: ${source.owner}` : "No owner"}{" "}
      <Button variant="ghost" size="small"
        data-permission="sources.manage"
        disabled={owner.isPending}
        onClick={() => {
          const next = window.prompt("Owner's email (leave empty to clear)", source.owner ?? "");
          if (next !== null) owner.mutate(next.trim() || null);
        }}
      >
        Change owner
      </Button>
      {sharing ? (
        <>
          {" "}
          <span className="pill" title="Each person sees only the documents shared with them there">
            follows sharing
          </span>{" "}
          <Button variant="ghost" size="small"
            data-permission="sources.manage"
            disabled={refresh.isPending}
            onClick={() => refresh.mutate()}
          >
            {refresh.isSuccess ? "Refreshing sharing" : "Refresh sharing"}
          </Button>
        </>
      ) : null}
      {owner.isError ? <div className="error">{(owner.error as Error).message}</div> : null}
      {refresh.isError ? <div className="error">{(refresh.error as Error).message}</div> : null}
    </div>
  );
}
