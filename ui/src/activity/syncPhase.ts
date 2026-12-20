import type { IndexingTimings, IndexQueueStatus, IngestMonitor, QueueTask, SourceProgress } from "../api/types";

function duration(ms: number | null | undefined): string {
  if (ms == null || Number.isNaN(ms)) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const seconds = ms / 1000;
  if (seconds < 60) return `${seconds.toFixed(seconds < 10 ? 1 : 0)} s`;
  const minutes = seconds / 60;
  if (minutes < 60) return `${minutes.toFixed(1)} min`;
  return `${(minutes / 60).toFixed(1)} h`;
}

export const PHASE_LABELS: Record<string, string> = {
  queued: "Queued",
  starting: "Starting",
  claimed: "Claimed by an indexer",
  waiting_for_indexer: "Waiting for an indexer",
  fetching: "Checking the remote",
  listing: "Scanning",
  preparing: "Parsing and chunking",
  loading_graph: "Loading the graph",
  indexing: "Indexing",
  committing: "Committing",
  embedding: "Embedding",
  enriching: "Linking the graph",
  saving: "Saving the graph and index",
  snapshotting: "Snapshotting the graph",
  cancelling: "Stopping",
  failed: "Failed",
};

export const QUEUE_LABELS: Record<QueueTask["state"], string> = {
  awaiting_claim: "awaiting an indexer",
  retry_scheduled: "retry scheduled",
  claimed: "claimed by an indexer",
  claim_lapsed: "claim lapsed",
  dead: "dead-lettered",
};

export function phaseLabel(phase: string | null | undefined): string | null {
  if (!phase) return null;
  return PHASE_LABELS[phase] ?? phase.replace(/_/g, " ");
}

export function sourceTask(queue: IndexQueueStatus | undefined, source: string): QueueTask | null {
  if (!queue?.enabled) return null;
  return queue.tasks.find((task) => task.source === source) ?? null;
}

export function queueCaption(task: QueueTask | null): string | null {
  if (!task) return null;
  const parts = [QUEUE_LABELS[task.state] ?? task.state];
  if (task.position != null) parts.push(`position ${task.position}`);
  if (task.waiting_seconds != null && task.waiting_seconds >= 1) parts.push(`${Math.round(task.waiting_seconds)}s waiting`);
  if (task.attempts > 1) parts.push(`attempt ${task.attempts} of ${task.max_attempts}`);
  return parts.join(" · ");
}

export function laneCaption(monitor: IngestMonitor | undefined, source: string): string | null {
  const entry = monitor?.sources.find((item) => item.source === source);
  if (!entry) return null;
  const partition = `partition ${String(entry.lane.partition).padStart(3, "0")}`;
  return entry.lane.owner ? `${partition} · owner ${shortOwner(entry.lane.owner)}` : partition;
}

export function shortOwner(owner: string): string {
  return owner.length > 18 ? `${owner.slice(0, 8)}…${owner.slice(-6)}` : owner;
}

export function unreadableFor(monitor: IngestMonitor | undefined, source: string) {
  return monitor?.sources.find((item) => item.source === source)?.unreadable ?? null;
}

export function stageSummary(timings: IndexingTimings | undefined, source: string): { key: string; label: string; p50: string }[] {
  const entry = timings?.sources.find((item) => item.source === source);
  if (!timings || !entry) return [];
  return timings.stage_order
    .map((key) => ({ key, stage: entry.stages[key] }))
    .filter(({ stage }) => stage && stage.count > 0 && stage.p50 != null)
    .map(({ key, stage }) => ({ key, label: stage.label, p50: duration(stage.p50) }));
}

export function phaseSeconds(row: SourceProgress): { phase: string; label: string; seconds: number }[] {
  return Object.entries(row.phase_seconds ?? {})
    .filter(([, seconds]) => seconds >= 1)
    .map(([phase, seconds]) => ({ phase, label: phaseLabel(phase) ?? phase, seconds }));
}
