import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { IngestFix, IngestMonitor as Monitor } from "../api/types";
import { useActivity } from "./ActivityProvider";
import { caption, type ActivityItem } from "./model";
import { ProgressBar } from "../components/SyncProgress";
import { UploadDrop } from "../components/UploadDrop";
import { usePermissions } from "../state/permissions";

type Source = Monitor["sources"][number];
type Item = Source["unreadable"]["items"][number];

/**
 * Activity's ingest monitor: every source as a lane (its index partition and
 * the indexer that owns it), what it is doing now (Activity's own item, no
 * second poll for it), how fresh what a search reads is, whether its links to
 * other sources are still being drawn, and what could not be read, each with
 * the fixes that can work (`GET /ingest/monitor`, `services/ingest_monitor.py`).
 */
export function IngestMonitor() {
  const { items } = useActivity();
  const monitor = useQuery({
    queryKey: ["ingest-monitor"],
    queryFn: api.ingestMonitor,
    refetchInterval: 10_000,
  });
  if (monitor.isLoading) return <span className="spinner" />;
  if (monitor.error) return <p className="error small">{(monitor.error as Error).message}</p>;
  const view = monitor.data;
  if (!view) return null;
  const { indexers, links } = view;
  return (
    <section className="ingest" aria-label="Ingest monitor">
      <p className="muted small ingest__summary">
        {indexers.members.length
          ? `${indexers.active} indexer${indexers.active === 1 ? "" : "s"} owning ${indexers.partitions.owned} of ${indexers.partitions.total} partitions` +
            (indexers.standby ? ` · ${indexers.standby} on standby` : "")
          : "One writer, unpartitioned"}
        {links.pending
          ? ` · cross-source links catching up for ${links.pending} commit${links.pending === 1 ? "" : "s"}${
              links.oldest_seconds != null ? ` (oldest ${age(links.oldest_seconds)})` : ""
            }`
          : ""}
      </p>
      <table className="ingest__table">
        <thead>
          <tr>
            <th>Source</th>
            <th>Lane</th>
            <th>Now</th>
            <th>Searchable as of</th>
            <th>Unreadable</th>
          </tr>
        </thead>
        <tbody>
          {view.sources.map((source) => (
            <SourceRow key={source.source} source={source} item={latest(items, source.source)} renderer={view.renderer} />
          ))}
        </tbody>
      </table>
      {!view.sources.length ? <p className="muted small">No sources yet.</p> : null}
    </section>
  );
}

/** The source's freshness target, and the last day's median beside it. */
function Target({ freshness }: { freshness: Source["freshness"] }) {
  const { target, measured } = freshness;
  if (!target) return null; // a server from before targets
  const median = measured?.p50_seconds;
  const missed = target.seconds != null && median != null && median > target.seconds;
  return (
    <div
      className="muted small ingest__target"
      title={
        measured
          ? measured.documents === 1
            ? `Change to sync end over the last day: ${median ?? "–"} s for 1 document`
            : `Change to sync end over the last day: p50 ${median ?? "–"} s, p95 ${measured.p95_seconds ?? "–"} s, ${measured.documents} documents`
          : "Nothing committed in the last day"
      }
    >
      {target.seconds != null ? "Target " : ""}{target.label}
      {median != null ? (
        <span className={missed ? "state-chip state-chip--warn ingest__chip" : "ingest__measured"}>
          {missed ? "" : " · "}
          Sync time {measured?.documents === 1 ? `${median} s for 1 document` : `p50 ${median} s`}
        </span>
      ) : null}
    </div>
  );
}

function latest(items: readonly ActivityItem[], source: string): ActivityItem | undefined {
  return items.find((item) => item.kind === "sync" && item.active && (item.source === source || item.targets.includes(source)));
}

function SourceRow({ source, item, renderer }: { source: Source; item?: ActivityItem; renderer: boolean }) {
  const [open, setOpen] = useState(false);
  const unreadable = source.unreadable;
  return (
    <>
      <tr className="ingest__row" data-source={source.source}>
        <td className="ingest__source">
          {source.source}
          {source.type ? <span className="muted small"> · {source.type}</span> : null}
        </td>
        <td className="muted small" title={source.lane.owner ?? "no partition owner: one writer"}>
          p{String(source.lane.partition).padStart(3, "0")}
          {source.lane.owner ? ` · ${short(source.lane.owner)}` : ""}
        </td>
        <td className="ingest__now">
          {item ? (
            <>
              <ProgressBar fraction={item.state === "waiting" ? null : item.progress.fraction} active stalled={item.state === "stalled"} compact />
              <span className="small">{caption(item)}</span>
            </>
          ) : (
            <span className="muted small">idle</span>
          )}
        </td>
        <td className="small">
          {source.freshness.seconds != null ? `${age(source.freshness.seconds)} ago` : <span className="muted">not yet</span>}
          <Target freshness={source.freshness} />
          {source.links.catching_up ? (
            <span className="state-chip state-chip--busy ingest__chip" title="Searchable; links to other sources are still being drawn">
              links catching up
            </span>
          ) : null}
        </td>
        <td>
          {unreadable.total ? (
            <button type="button" className="link-button small" aria-expanded={open} onClick={() => setOpen(!open)}>
              {unreadable.total} {open ? "▴" : "▾"}
            </button>
          ) : (
            <span className="muted small">none</span>
          )}
        </td>
      </tr>
      {open ? (
        <tr className="ingest__detail">
          <td colSpan={5}>
            <ul className="ingest__items">
              {unreadable.items.map((entry) => (
                <UnreadableItem key={entry.path} source={source.source} entry={entry} renderer={renderer} />
              ))}
            </ul>
            {unreadable.total > unreadable.items.length ? (
              <p className="muted small">
                {unreadable.total - unreadable.items.length} more; the source's pipeline lists every document.
              </p>
            ) : null}
          </td>
        </tr>
      ) : null}
    </>
  );
}

function UnreadableItem({ source, entry, renderer }: { source: string; entry: Item; renderer: boolean }) {
  const client = useQueryClient();
  const { can } = usePermissions();
  const [note, setNote] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const fix = useMutation({
    mutationFn: async (action: IngestFix["action"]) => {
      if (action === "retry_now") {
        await api.recheckDocuments(source, [entry.path], "now");
        return "Retrying now; Activity shows the sync.";
      }
      if (action === "retry_tonight") {
        const answer = await api.recheckDocuments(source, [entry.path], "tonight");
        const at = answer.due_at ? new Date(answer.due_at).toLocaleString() : "tonight";
        return `Due again at ${at}; the next scheduled sync after that reads it.`;
      }
      if (action === "use_rendered") {
        await api.configurePipeline(source, { fetch: "rendered" });
        await api.recheckDocuments(source, [entry.path], "now");
        return "This source now reads script-only pages through the renderer; retrying now.";
      }
      setUploading(true);
      return null;
    },
    onSuccess: (message) => {
      if (message) setNote(message);
      void client.invalidateQueries({ queryKey: ["ingest-monitor"] });
    },
  });
  const manage = can("sources.manage");
  return (
    <li className="ingest__item">
      <div className="ingest__item-head">
        <span className={`state-chip state-chip--${entry.reason === "script_shell" ? "warn" : "error"}`}>
          {entry.reason === "script_shell" ? "script only" : "unreadable"}
        </span>
        <span className="ingest__path" title={entry.path}>
          {entry.path}
        </span>
      </div>
      {entry.error ? <div className="muted small">{entry.error}</div> : null}
      <div className="activity-row__actions">
        {entry.fixes
          .filter((option) => option.action !== "use_rendered" || renderer)
          .map((option) => (
            <button
              key={option.action}
              type="button"
              className="btn btn--small"
              data-permission={option.action === "upload_as_files" ? undefined : "sources.manage"}
              disabled={fix.isPending || (!manage && option.action !== "upload_as_files")}
              onClick={() => fix.mutate(option.action)}
            >
              {option.label}
            </button>
          ))}
      </div>
      {note ? <div className="small">{note}</div> : null}
      {fix.error ? <div className="error small">{(fix.error as Error).message}</div> : null}
      {uploading ? (
        <div className="ingest__upload">
          <p className="muted small">
            Save the page or file where you can read it, then drop it here: it is indexed as an upload, beside{" "}
            {source}.
          </p>
          <UploadDrop onUploaded={() => setUploading(false)} />
        </div>
      ) : null}
    </li>
  );
}

function short(owner: string): string {
  return owner.length > 18 ? `${owner.slice(0, 8)}…${owner.slice(-6)}` : owner;
}

function age(seconds: number): string {
  if (seconds < 60) return `${Math.round(seconds)} s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} min`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)} h`;
  return `${Math.round(seconds / 86400)} d`;
}
