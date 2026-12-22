import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { IngestMonitor as Monitor } from "../api/types";
import { useActivity } from "./ActivityProvider";
import { caption, type ActivityItem } from "./model";
import { ProgressBar } from "../components/SyncProgress";
import { UnreadableItem } from "./UnreadableItem";
import { Button, serviceErrorMessage } from "../components/form";
import { pollWhile } from "../api/polling";

type Source = Monitor["sources"][number];

export function IngestMonitor() {
  const { items } = useActivity();
  const monitor = useQuery({
    queryKey: ["ingest-monitor"],
    queryFn: api.ingestMonitor,
    refetchInterval: pollWhile<Monitor>(() => 10_000),
  });
  if (monitor.isLoading) return <span className="spinner" />;
  if (monitor.error) return <p className="error small" role="alert">{serviceErrorMessage(monitor.error)}</p>;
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

function Target({ freshness }: { freshness: Source["freshness"] }) {
  const { target, measured } = freshness;
  if (!target) return null;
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
            <Button variant="plain" className="link-button small" aria-expanded={open} onClick={() => setOpen(!open)}>
              {unreadable.total} {open ? "▴" : "▾"}
            </Button>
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

function short(owner: string): string {
  return owner.length > 18 ? `${owner.slice(0, 8)}…${owner.slice(-6)}` : owner;
}

function age(seconds: number): string {
  if (seconds < 60) return `${Math.round(seconds)} s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} min`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)} h`;
  return `${Math.round(seconds / 86400)} d`;
}
