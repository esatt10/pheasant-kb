import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { SourceProgress } from "../api/types";
import { UnreadableItem } from "../activity/UnreadableItem";
import {
  laneCaption,
  phaseLabel,
  queueCaption,
  sourceTask,
  stageSummary,
  unreadableFor,
} from "../activity/syncPhase";
import { useIndexQueue } from "../hooks/useRegion";

export function formatDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "—";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  const remainder = minutes % 60;
  return remainder ? `${hours}h ${remainder}m` : `${hours}h`;
}

export function formatRate(filesPerSecond: number): string {
  if (!Number.isFinite(filesPerSecond) || filesPerSecond <= 0) return "—";
  if (filesPerSecond < 1) return `${(filesPerSecond * 60).toFixed(0)}/min`;
  return `${filesPerSecond.toFixed(1)}/s`;
}

export function formatBytes(bytes: number): string {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const exponent = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
  const value = bytes / 1024 ** exponent;
  return `${value >= 10 || exponent === 0 ? value.toFixed(0) : value.toFixed(1)} ${units[exponent]}`;
}

export function progressCaption(row: SourceProgress): string {
  const parts: string[] = [];
  if (row.stalled) {
    parts.push(`no progress for ${formatDuration(row.seconds_since_progress)}`);
  } else if (row.active && row.seconds_since_progress > 10) {
    parts.push(`last update ${formatDuration(row.seconds_since_progress)} ago`);
  }
  if (row.active && row.files_per_second) parts.push(formatRate(row.files_per_second));
  if (row.active && row.eta_seconds) parts.push(`${formatDuration(row.eta_seconds)} left`);
  if (row.indexed) parts.push(`${row.indexed.toLocaleString()} indexed`);
  if (row.skipped) parts.push(`${row.skipped.toLocaleString()} unchanged`);
  if (row.failed) parts.push(`${row.failed.toLocaleString()} failed`);
  if (row.bytes_done) parts.push(formatBytes(row.bytes_done));
  return parts.join(" · ");
}

export function ProgressBar({
  fraction,
  active = true,
  stalled = false,
  compact = false,
}: {
  fraction: number | null;
  active?: boolean;
  stalled?: boolean;
  compact?: boolean;
}) {
  const indeterminate = active && fraction === null;
  const percent = indeterminate
    ? undefined
    : Math.round((fraction ?? 0) * 100);
  return (
    <div
      className={[
        "job__bar",
        indeterminate ? "job__bar--indeterminate" : "",
        stalled ? "job__bar--stalled" : "",
        compact ? "job__bar--compact" : "",
      ]
        .filter(Boolean)
        .join(" ")}
      role="progressbar"
      aria-valuenow={percent}
      aria-valuemin={0}
      aria-valuemax={100}
    >
      <span
        className="job__bar-fill"
        style={percent === undefined ? undefined : { width: `${percent}%` }}
      />
    </div>
  );
}

export function SourceSyncProgress({ row }: { row: SourceProgress }) {
  const queue = useIndexQueue();
  const monitor = useQuery({
    queryKey: ["ingest-monitor"],
    queryFn: api.ingestMonitor,
    refetchInterval: row.active ? 5000 : false,
    staleTime: 5000,
  });
  const timings = useQuery({
    queryKey: ["indexing-timings", 1, 0],
    queryFn: () => api.indexingTimings(1, 0),
    refetchInterval: row.active ? 15_000 : false,
    staleTime: 15_000,
  });
  const task = row.active ? sourceTask(queue.data, row.source) : null;
  const queued = queueCaption(task);
  const lane = row.active ? laneCaption(monitor.data, row.source) : null;
  const stages = stageSummary(timings.data, row.source);
  const unreadable = unreadableFor(monitor.data, row.source);
  const phase = row.active ? phaseLabel(row.phase) : row.status;
  return (
    <div className={`source-progress${row.stalled ? " source-progress--stalled" : ""}`}>
      <div className="source-progress__head small">
        <span className="source-progress__phase">
          {phase}
          {row.total ? ` ${row.current.toLocaleString()}/${row.total.toLocaleString()}` : null}
        </span>
        {row.stalled ? <span className="badge badge--warn">stalled</span> : null}
      </div>
      <ProgressBar
        fraction={row.active ? row.fraction : row.status === "succeeded" ? 1 : (row.fraction ?? 0)}
        active={row.active}
        stalled={row.stalled}
        compact
      />
      <div className="source-progress__meta muted small">{progressCaption(row)}</div>
      {queued || lane ? (
        <div className="source-progress__meta muted small">{[queued ? `Queue: ${queued}` : null, lane].filter(Boolean).join(" · ")}</div>
      ) : null}
      {stages.length > 0 ? (
        <div className="source-progress__meta muted small" title="Median time per stage over the last hour">
          {stages.map((stage) => `${stage.label} ${stage.p50}`).join(" · ")}
        </div>
      ) : null}
      {unreadable && unreadable.total > 0 ? (
        <ul className="source-progress__failures small">
          {unreadable.items.slice(0, 5).map((entry) => (
            <UnreadableItem key={entry.path} source={row.source} entry={entry} renderer={monitor.data?.renderer ?? false} />
          ))}
        </ul>
      ) : row.failures.length > 0 ? (
        <ul className="source-progress__failures small">
          {row.failures.slice(0, 5).map((failure) => (
            <li key={failure.path}>
              <code>{failure.path}</code> — {failure.error}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
