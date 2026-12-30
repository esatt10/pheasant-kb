import { lazy, Suspense, useMemo, useState } from "react";
import { Button } from "../components/form";
import { Link, useSearchParams } from "react-router-dom";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, getActiveKnowledgeBase, request } from "../api/client";
import { PickItem, itemMark } from "../agent/OpenItem";
import { useActivity } from "../activity/ActivityProvider";
import { activityDetail } from "../activity/details";
import { IndexingTimings } from "../activity/IndexingTimings";
import { IngestMonitor } from "../activity/IngestMonitor";
import { LoadCard, LoadedDetails } from "../activity/LoadCard";
import { NeedCard } from "../admin/health/NeedCard";
import { useRegionStatus } from "../hooks/useRegion";
import { SyncPreview } from "../activity/SyncPreview";
import { caption, ORIGIN_LABEL, stateLabel, type ActivityItem, type ActivityListing } from "../activity/model";
import { CancelSyncButton } from "../components/CancelSyncButton";
import { ProgressBar, formatBytes } from "../components/SyncProgress";
import { SkeletonRows } from "../components/Skeleton";
import { useUiExtensions } from "../extensions";
import { AgentJobs } from "../findings/AgentJobs";
import { dismissTransfer, useBackground, type Transfer } from "../state/background";
import { usePermissions } from "../state/permissions";

const SyncsPage = lazy(() => import("./SyncsPage").then((module) => ({ default: module.SyncsPage })));

type Filter = "all" | "active" | "attention";

export function ActivityPage() {
  const [params, setParams] = useSearchParams();
  const requested = params.get("view");
  const view =
    requested === "history" || requested === "timings" || requested === "ingest" ? requested : "now";
  const { items, listing, connection, refresh } = useActivity();
  const receiptId = params.get("request");
  const receiptKb = params.get("kb");
  const validReceipt = !!receiptId && receiptKb === getActiveKnowledgeBase();
  const exact = useQuery({
    queryKey: ["activity-receipt", receiptKb, receiptId],
    queryFn: () => request<ActivityListing>(`/activity?request_id=${encodeURIComponent(receiptId!)}`),
    enabled: validReceipt && !items.some((item) => item.request_id === receiptId),
  });
  const selected = validReceipt ? items.find((item) => item.request_id === receiptId) ?? exact.data?.items.find((item) => item.request_id === receiptId) : undefined;
  const { transfers } = useBackground();
  const { can } = usePermissions();
  const [filter, setFilter] = useState<Filter>("all");

  const active = items.filter((item) => item.active);
  const finished = items.filter((item) => !item.active && item.state !== "attention");
  const attention = items.filter(needsAttention);
  const region = useRegionStatus();
  const needs = region.data?.needs ?? [];
  const upkeepShown = needs.length > 0 && filter !== "active";
  const shown = useMemo(() => {
    const pick = filter === "active" ? active : filter === "attention" ? attention : items;
    return {
      active: pick.filter((item) => item.active),
      waiting: pick.filter((item) => item.state === "attention"),
      finished: pick.filter((item) => !item.active && item.state !== "attention"),
    };
  }, [filter, items, active, attention]);

  const canClearJobs = can("jobs.manage");
  const hasFinishedJobs = canClearJobs && finished.some((item) => item.job_id);
  const hasFinishedExtensions = finished.some((item) => item.clearable);
  const clear = useMutation({
    mutationFn: async (item?: ActivityItem) => {
      if (item) {
        if (item.job_id) await api.clearJob(item.job_id);
        else if (item.clearable) await api.clearExtensionActivity(item.id);
        return;
      }
      const results = await Promise.allSettled([
        ...(hasFinishedJobs ? [api.clearJobs()] : []),
        ...(hasFinishedExtensions ? [api.clearExtensionActivity()] : []),
      ]);
      for (const result of results) if (result.status === "rejected") throw result.reason;
    },
    onSettled: refresh,
  });

  const setView = (next: "now" | "ingest" | "history" | "timings") => {
    const nextParams = new URLSearchParams(params);
    if (next !== "now") nextParams.set("view", next);
    else nextParams.delete("view");
    setParams(nextParams, { replace: true });
  };

  return (
    <div className="page page--wide activity">
      <div className="page__header activity__header">
        <div>
          <h1>Activity</h1>
          <p className="muted">
            {active.length
              ? `${active.length} running or waiting.`
              : listing === null ? "" : "Nothing running."}{" "}
            Syncs, uploads, exports and extension runs, from the web, the API and agents.
          </p>
        </div>
        <div className="segmented" role="tablist" aria-label="View">
          <Button variant="plain" role="tab" aria-selected={view === "now"} className="segmented__item" onClick={() => setView("now")}>
            Now
          </Button>
          <Button variant="plain" role="tab" aria-selected={view === "ingest"} className="segmented__item" onClick={() => setView("ingest")}>
            Ingest
          </Button>
          <Button variant="plain" role="tab" aria-selected={view === "history"} className="segmented__item" onClick={() => setView("history")}>
            Pipelines &amp; history
          </Button>
          <Button variant="plain" role="tab" aria-selected={view === "timings"} className="segmented__item" onClick={() => setView("timings")}>
            Indexing times
          </Button>
        </div>
      </div>

      {view === "history" ? (
        <Suspense fallback={<SkeletonRows label="Loading pipelines" />}>
          <SyncsPage embedded />
        </Suspense>
      ) : view === "timings" ? (
        <IndexingTimings />
      ) : view === "ingest" ? (
        <IngestMonitor />
      ) : (
        <>
          {receiptId ? <section className="activity__group" aria-label="Selected sync" role="status">
            <h2 className="activity__group-title">Selected sync</h2>
            {!validReceipt ? <p>This sync belongs to a different knowledge base. Switch to it to view the receipt.</p> : selected ? <ul className="activity__list"><ActivityRow item={selected} /></ul> : exact.isLoading ? <p>Looking up this sync…</p> : <p>Could not find this sync. Its last status is unconfirmed; refresh or check Activity before starting another.</p>}
          </section> : null}
          <LoadCard />
          {can("sources.manage") ? <SyncPreview onStarted={refresh} /> : null}
          <AgentJobs />
          <div className="activity__tools">
            <div className="chip-row" role="group" aria-label="Show">
              <FilterChip value="all" current={filter} onPick={setFilter} label="All" count={items.length} />
              <FilterChip value="active" current={filter} onPick={setFilter} label="Running" count={active.length} />
              <FilterChip value="attention" current={filter} onPick={setFilter} label="Needs attention" count={attention.length + needs.length} />
            </div>
            <span className="activity__connection muted small" role="status">
              {connection === "live" ? "Live" : connection === "polling" ? "Updating every few seconds" : connection === "offline" ? "Can't reach the server" : "Connecting…"}
            </span>
            {hasFinishedJobs || hasFinishedExtensions ? (
              <Button size="small" onClick={() => clear.mutate(undefined)} disabled={clear.isPending}>
                Clear finished
              </Button>
            ) : null}
          </div>

          {clear.error ? <p className="error small" role="alert">{clear.error.message}</p> : null}

          {listing?.unavailable?.length ? (
            <p className="muted small">
              Couldn't read work from {listing.unavailable.join(", ")}; the rest is shown.
            </p>
          ) : null}

          {transfers.length ? (
            <section className="activity__group" aria-label="Uploads from this tab">
              <h2 className="activity__group-title">Sending from this tab</h2>
              <ul className="activity__list">
                {transfers.map((transfer) => (
                  <TransferRow key={transfer.id} transfer={transfer} />
                ))}
              </ul>
            </section>
          ) : null}

          {shown.active.length ? (
            <section className="activity__group" aria-label="In progress">
              <h2 className="activity__group-title">In progress</h2>
              <ul className="activity__list">
                {shown.active.map((item) => (
                  <ActivityRow key={item.id} item={item} />
                ))}
              </ul>
            </section>
          ) : null}

          {shown.waiting.length || upkeepShown ? (
            <section className="activity__group" aria-label="Needs attention">
              <h2 className="activity__group-title">Needs attention</h2>
              {upkeepShown ? (
                <ul className="hl-needs">
                  {needs.map((need) => <NeedCard key={need.id} need={need} limits={region.data?.memory_limits} />)}
                </ul>
              ) : null}
              <ul className="activity__list">
                {shown.waiting.map((item) => (
                  <ActivityRow
                    key={item.id}
                    item={item}
                    onClear={item.clearable ? () => clear.mutate(item) : undefined}
                    clearing={clear.isPending}
                    onChanged={refresh}
                  />
                ))}
              </ul>
            </section>
          ) : null}

          {shown.finished.length ? (
            <section className="activity__group" aria-label="Finished">
              <h2 className="activity__group-title">Finished</h2>
              <ul className="activity__list">
                {shown.finished.map((item) => (
                  <ActivityRow
                    key={item.id}
                    item={item}
                    onClear={(item.job_id && canClearJobs) || item.clearable ? () => clear.mutate(item) : undefined}
                    clearing={clear.isPending}
                  />
                ))}
              </ul>
            </section>
          ) : null}

          {listing === null && !items.length && connection !== "offline" && connection !== "refused" ? (
            <SkeletonRows label="Loading activity" />
          ) : !shown.active.length && !shown.waiting.length && !upkeepShown && !shown.finished.length && !transfers.length ? (
            <div className="activity__empty">
              <p>{filter === "all" ? "Nothing has run yet." : "Nothing here right now."}</p>
              <p className="muted small">
                Start a sync from <Link to="/sources">Sources</Link>, or see each source's pipeline under{" "}
                <Button variant="plain" className="link-button" onClick={() => setView("history")}>
                  Pipelines &amp; history
                </Button>
                .
              </p>
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}

function needsAttention(item: ActivityItem): boolean {
  return (
    item.state === "attention" ||
    item.state === "stalled" ||
    item.lapsed ||
    item.retry ||
    item.outcome === "failed" ||
    item.outcome === "dead" ||
    item.outcome === "partial" ||
    item.failed_files > 0
  );
}

function FilterChip({
  value,
  current,
  onPick,
  label,
  count,
}: {
  value: Filter;
  current: Filter;
  onPick: (value: Filter) => void;
  label: string;
  count: number;
}) {
  return (
    <Button variant="plain" className="chip" aria-pressed={current === value} onClick={() => onPick(value)}>
      {label}
      <span className="chip__count">{count}</span>
    </Button>
  );
}

function tone(item: ActivityItem): string {
  if (item.state === "attention" || item.state === "stalled" || item.lapsed || item.retry) return "warn";
  if (item.state !== "done") return "busy";
  if (item.outcome === "failed" || item.outcome === "dead") return "error";
  if (item.outcome === "partial" || item.failed_files) return "warn";
  if (item.outcome === "cancelled") return "muted";
  return "ok";
}

function ActivityRow({ item, onClear, clearing, onChanged }: {
  item: ActivityItem; onClear?: () => void; clearing?: boolean; onChanged?: () => void;
}) {
  const Detail = item.attention ? activityDetail(item.kind) : undefined;
  const extensions = useUiExtensions();
  const { noteRequested } = useActivity();
  const sync = useMutation({
    mutationFn: (source: string) => api.syncSource(source, "incremental", false),
    onMutate: (source) => noteRequested(source, `Sync ${source}`),
  });
  const kindLabel = item.extension
    ? extensions.find((extension) => extension.id === item.extension)?.activityKinds?.[item.kind.split(":")[1] ?? ""]?.label
    : undefined;
  const origin = item.origin ? ORIGIN_LABEL[item.origin] ?? item.origin : null;
  const perSource = item.sources.length > 1;
  const fraction = item.active ? item.progress.fraction : item.outcome === "succeeded" ? 1 : item.progress.fraction ?? 0;
  const cancellable = item.kind === "sync" && item.active && item.state !== "requested" && item.source && !perSource;
  const again = item.kind === "sync" && !item.active && item.source && item.outcome !== "succeeded";

  return (
    <li className={`activity-row activity-row--${tone(item)}`} {...(item.job_id ? itemMark("job", item.job_id) : {})}>
      <div className="activity-row__head">
        {item.job_id ? <PickItem kind="job" id={item.job_id} name={item.label} /> : null}
        <span className={`state-chip state-chip--${tone(item)}`}>{stateLabel(item)}</span>
        <span className="activity-row__label">{item.label}</span>
        <span className="activity-row__meta muted small">
          {[kindLabel, origin ? `from ${origin}` : null, when(item)].filter(Boolean).join(" · ")}
        </span>
      </div>
      {item.active || item.state === "done" ? (
        <ProgressBar fraction={item.state === "waiting" || item.state === "requested" ? null : fraction} active={item.active} stalled={item.state === "stalled"} compact />
      ) : null}
      <div className="activity-row__caption small">{caption(item)}</div>
      {Detail ? <Detail item={item} onChanged={onChanged ?? (() => undefined)} /> : null}

      {item.kind === "sync" && item.outcome === "succeeded" && item.source && !perSource ? <LoadedDetails source={item.source} /> : null}

      {perSource ? (
        <ul className="activity-row__sources">
          {item.sources.map((row) => (
            <li key={row.source} className={`activity-source${row.stalled ? " activity-source--stalled" : ""}`}>
              <span className="activity-source__name">{row.source}</span>
              <span className="muted small">
                {row.active ? row.phase : row.status}
                {row.total ? ` ${row.current ?? 0}/${row.total}` : ""}
              </span>
              {item.kind === "sync" && row.active ? (
                <CancelSyncButton source={row.source} className="btn btn--small btn--quiet" label="Stop" />
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}

      {cancellable || again || item.files.length || item.link || onClear ? (
        <div className="activity-row__actions">
          {cancellable ? <CancelSyncButton source={item.source!} className="btn btn--small" label="Stop" /> : null}
          {again ? (
            <Button size="small"
              data-permission="sources.manage"
              disabled={sync.isPending}
              onClick={() => sync.mutate(item.source!)}
            >
              Sync again
            </Button>
          ) : null}
          {item.files.map((file) => (
            <Button size="small"
              key={file.part}
              onClick={() => void api.downloadJobFile(item.job_id!, file.part, file.filename)}
              title={`${formatBytes(file.bytes)} · ${file.documents} documents`}
            >
              Download {file.filename}
            </Button>
          ))}
          {item.link ? (
            <Link className="btn btn--small" to={item.link}>
              Open
            </Link>
          ) : null}
          {onClear ? (
            <Button variant="plain" type="button" className="btn btn--small btn--quiet" onClick={onClear} disabled={clearing} aria-label={`${item.state === "attention" ? "Dismiss" : "Clear"} ${item.label}`}>
              {item.state === "attention" ? "Dismiss all" : "Clear"}
            </Button>
          ) : null}
          {sync.error ? <span className="error small">{(sync.error as Error).message}</span> : null}
        </div>
      ) : null}
    </li>
  );
}

function when(item: ActivityItem): string | null {
  const at = Date.parse(item.finished_at ?? item.started_at ?? "");
  if (!Number.isFinite(at)) return null;
  const seconds = Math.max(0, Math.round((Date.now() - at) / 1000));
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  return new Date(at).toLocaleDateString();
}

function TransferRow({ transfer }: { transfer: Transfer }) {
  const fraction = transfer.total ? transfer.loaded / transfer.total : null;
  const what = transfer.names.length === 1 ? transfer.names[0] : `${transfer.names.length} files`;
  const failed = transfer.status === "failed";
  return (
    <li className={`activity-row activity-row--${failed ? "error" : "busy"}`}>
      <div className="activity-row__head">
        <span className={`state-chip state-chip--${failed ? "error" : "busy"}`}>
          {transfer.status === "uploading" ? "sending" : transfer.status === "accepted" ? "received" : "failed"}
        </span>
        <span className="activity-row__label">
          Upload {what} to {transfer.source}
        </span>
        <span className="activity-row__meta muted small">from this tab</span>
      </div>
      <ProgressBar fraction={transfer.status === "uploading" ? fraction : 1} active={transfer.status === "uploading"} compact />
      <div className="activity-row__caption small">
        {transfer.error
          ? transfer.error
          : transfer.status === "accepted"
            ? "Received; indexing continues as an item above."
            : `${formatBytes(transfer.loaded)} of ${formatBytes(transfer.total)} · keep this tab open until it is received.`}
      </div>
      {failed ? (
        <div className="activity-row__actions">
          <Button variant="plain" type="button" className="btn btn--small btn--quiet" onClick={() => dismissTransfer(transfer.id)}>
            Dismiss
          </Button>
        </div>
      ) : null}
    </li>
  );
}
