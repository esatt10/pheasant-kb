/**
 * Activity as the UI reads it: `GET /activity`'s items, the event stream that
 * carries them, and the few decisions made over them.
 *
 * Pure (type imports only), so `ui/tests/activity.test.mjs` runs it in Node.
 */

export const STATES = ["requested", "waiting", "claimed", "running", "stalled", "done"] as const;
export type ActivityState = (typeof STATES)[number];
export type ActivityOutcome = "succeeded" | "failed" | "cancelled" | "dead" | "published" | "partial";

export interface ActivityItem {
  id: string;
  kind: string;
  label: string;
  source: string | null;
  targets: string[];
  state: ActivityState;
  outcome: ActivityOutcome | null;
  active: boolean;
  retry: boolean;
  lapsed: boolean;
  claimed_by: string | null;
  origin: string | null;
  mode: string | null;
  position: number | null;
  waiting_seconds: number | null;
  progress: {
    phase: string | null;
    current: number | null;
    total: number | null;
    fraction: number | null;
    detail: string | null;
    files_per_second: number | null;
    eta_seconds: number | null;
    seconds_since_progress: number | null;
  };
  sources: {
    source: string;
    phase: string | null;
    status: string | null;
    current: number | null;
    total: number | null;
    fraction: number | null;
    active: boolean;
    stalled: boolean;
  }[];
  files: { part: number; filename: string; bytes: number; documents: number }[];
  failed_files: number;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
  job_id: string | null;
  task_id: string | null;
  request_id: string | null;
  extension?: string | null;
  clearable?: boolean;
  link?: string | null;
  attempts?: number | null;
  max_attempts?: number | null;
}

export interface ActivityListing {
  knowledge_base: string;
  states: ActivityState[];
  items: ActivityItem[];
  counts: Record<ActivityState, number>;
  active_count: number;
  queue: { enabled: boolean; backend: string | null; listing: string; unlisted_waiting: number };
  unavailable?: string[];
  version: string;
}

/** A press the server has not answered yet: shown at once as `requested`. */
export interface PendingRequest {
  id: string;
  label: string;
  source: string | null;
  at: number;
}

export interface StreamEvent {
  id: string | null;
  event: string;
  data: string;
}

/**
 * Split server-sent events out of `buffer`. Returns the complete events and
 * the unfinished tail, which the reader keeps for the next chunk. Comment
 * lines (`: ping`) and `retry:` produce no event.
 */
export function parseEvents(buffer: string): { events: StreamEvent[]; rest: string } {
  const normalized = buffer.replace(/\r\n?/g, "\n");
  const blocks = normalized.split("\n\n");
  const rest = blocks.pop() ?? "";
  const events: StreamEvent[] = [];
  for (const block of blocks) {
    let id: string | null = null;
    let event = "message";
    const data: string[] = [];
    for (const line of block.split("\n")) {
      if (!line || line.startsWith(":")) continue;
      const colon = line.indexOf(":");
      const field = colon < 0 ? line : line.slice(0, colon);
      const value = colon < 0 ? "" : line.slice(colon + 1).replace(/^ /, "");
      if (field === "id") id = value;
      else if (field === "event") event = value;
      else if (field === "data") data.push(value);
    }
    if (data.length) events.push({ id, event, data: data.join("\n") });
  }
  return { events, rest };
}

/**
 * The listing with presses not yet answered shown first, as `requested`.
 *
 * A request stands down once the listing shows active work for its source
 * started after it, or after `timeoutMs`: by then the server's own item is
 * the truth, and two rows for one sync would be the confusion this replaces.
 */
export function withRequested(
  items: readonly ActivityItem[],
  pending: readonly PendingRequest[],
  now: number,
  timeoutMs = 15000,
): { items: ActivityItem[]; pending: PendingRequest[] } {
  const live = pending.filter((request) => {
    if (now - request.at > timeoutMs) return false;
    return !items.some(
      (item) =>
        item.active &&
        request.source !== null &&
        item.source === request.source &&
        Date.parse(item.started_at ?? "") >= request.at - 2000,
    );
  });
  const requested: ActivityItem[] = live.map((request) => ({
    ...EMPTY_ITEM,
    id: request.id,
    kind: "sync",
    label: request.label,
    source: request.source,
    targets: request.source ? [request.source] : [],
    state: "requested",
    active: true,
    origin: "ui",
    started_at: new Date(request.at).toISOString(),
  }));
  return { items: [...requested, ...items], pending: live };
}

const EMPTY_ITEM: ActivityItem = {
  id: "",
  kind: "",
  label: "",
  source: null,
  targets: [],
  state: "requested",
  outcome: null,
  active: true,
  retry: false,
  lapsed: false,
  claimed_by: null,
  origin: null,
  mode: null,
  position: null,
  waiting_seconds: null,
  progress: {
    phase: null,
    current: null,
    total: null,
    fraction: null,
    detail: null,
    files_per_second: null,
    eta_seconds: null,
    seconds_since_progress: null,
  },
  sources: [],
  files: [],
  failed_files: 0,
  error: null,
  started_at: null,
  finished_at: null,
  job_id: null,
  task_id: null,
  request_id: null,
};

/** What the navigation's Activity badge says: a count and how it should look. */
export function badge(items: readonly ActivityItem[]): { count: number; tone: "none" | "busy" | "warn" | "error" } {
  const active = items.filter((item) => item.active);
  const recentFailure = items.some(
    (item) => !item.active && (item.outcome === "failed" || item.outcome === "dead") && finishedWithin(item, 10 * 60_000),
  );
  if (active.some((item) => item.state === "stalled" || item.lapsed)) return { count: active.length, tone: "warn" };
  if (active.length) return { count: active.length, tone: "busy" };
  return { count: 0, tone: recentFailure ? "error" : "none" };
}

function finishedWithin(item: ActivityItem, ms: number): boolean {
  const at = Date.parse(item.finished_at ?? "");
  return Number.isFinite(at) && Date.now() - at < ms;
}

/** One line under an item's label: what is happening, in words. */
export function caption(item: ActivityItem): string {
  const { progress } = item;
  switch (item.state) {
    case "requested":
      return "Sent to the server…";
    case "waiting":
      if (item.lapsed) return "Its indexer stopped responding; it will be handed to another one.";
      if (item.retry) {
        const attempt = item.attempts && item.max_attempts ? ` (attempt ${item.attempts} of ${item.max_attempts})` : "";
        return `Waiting to retry${attempt}${item.error ? ` · ${item.error}` : ""}.`;
      }
      if (progress.detail) return progress.detail;
      return `Waiting for an indexer${item.position ? ` · position ${item.position}` : ""}.`;
    case "claimed":
      return `Claimed${item.claimed_by ? ` by ${item.claimed_by}` : ""}; starting.`;
    case "running":
    case "stalled": {
      const count = progress.total ? `${progress.current ?? 0} / ${progress.total}` : progress.current ? `${progress.current}` : "";
      const parts = [progress.phase, count, progress.detail].filter(Boolean);
      if (item.state === "stalled") parts.unshift("No progress lately");
      return parts.join(" · ");
    }
    case "done":
      if (item.error) return item.error;
      if (item.outcome === "dead") return "Ran out of attempts.";
      if (item.outcome === "cancelled") return "Cancelled; what it finished is kept.";
      if (item.failed_files) return `${item.failed_files} file${item.failed_files === 1 ? "" : "s"} could not be read.`;
      return item.files.length ? `${item.files.length} file${item.files.length === 1 ? "" : "s"} ready.` : "";
  }
}

/** The short word on an item's chip. */
export function stateLabel(item: ActivityItem): string {
  if (item.state === "done") return item.outcome ?? "done";
  if (item.state === "waiting" && item.retry) return "retrying";
  return item.state;
}

/** Finished exports this tab asked for, to save once each. */
export function exportsReady(items: readonly ActivityItem[], wanted: (jobId: string) => boolean): ActivityItem[] {
  return items.filter(
    (item) => item.kind === "export" && item.outcome === "succeeded" && item.job_id && item.files.length && wanted(item.job_id),
  );
}

/**
 * Whether anything a page shows from `/sources` or `/overview` may have
 * changed: an item started, finished or changed state. Progress ticks inside
 * a state do not count; pages that show progress poll while it runs.
 */
export function transitions(previous: readonly ActivityItem[], next: readonly ActivityItem[]): boolean {
  const before = new Map(previous.map((item) => [item.id, item.state]));
  if (before.size !== next.length) return true;
  return next.some((item) => before.get(item.id) !== item.state);
}

/** Who started it, said the way a person would. */
export const ORIGIN_LABEL: Record<string, string> = {
  ui: "web",
  api: "API",
  mcp: "agent",
  cli: "CLI",
  a2a: "agent",
  internal: "scheduled",
  harness: "harness",
  gtm: "GTM",
  indexing: "indexer",
};
