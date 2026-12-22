import type { ActivityItem } from "../activity/model";

export type SyncState = "idle" | "queued" | "running" | "done" | "failed" | "cancelled" | "unconfirmed";

export interface SyncView {
  state: SyncState;
  label: string;
  fraction: number | null;
  detail: string | null;
  finishedAt: string | null;
}

export interface SyncFacts {
  source: string;
  syncing?: boolean;
  syncError?: string | null;
  lastStatus?: string | null;
  items: readonly ActivityItem[];
  receipt?: { item?: ActivityItem; pending: boolean; error?: string };
}

const UNREAD = /missing|denied|error|fail|refused/;
const WAITING = new Set(["requested", "waiting"]);

function view(state: SyncState, label: string, rest: Partial<SyncView> = {}): SyncView {
  return { state, label, fraction: null, detail: null, finishedAt: null, ...rest };
}

export function syncView({ source, syncing, syncError, lastStatus, items, receipt }: SyncFacts): SyncView {
  const covers = (item: ActivityItem) =>
    item.active && (item.source === source || item.sources.some((row) => row.source === source && row.active));
  const active = items.filter(covers);
  const running = active.find((item) => !WAITING.has(item.state));
  if (running || syncing) {
    const row = running?.sources.find((entry) => entry.source === source);
    const fraction = row?.fraction ?? (running?.source === source ? (running.progress.fraction ?? null) : null);
    const current = row?.current ?? running?.progress.current;
    const total = row?.total ?? running?.progress.total;
    return view("running", fraction === null ? "syncing…" : `syncing ${Math.round(fraction * 100)}%`, {
      fraction,
      detail: total ? `${(current ?? 0).toLocaleString()} of ${total.toLocaleString()}` : null,
    });
  }
  if (receipt?.error) return view("unconfirmed", "unconfirmed", { detail: receipt.error });
  if (active.length || receipt?.pending) {
    const position = active[0]?.position;
    return view("queued", "queued", { detail: position ? `position ${position}` : null });
  }
  const finished = receipt?.item;
  if (finished?.outcome === "failed" || finished?.outcome === "dead") {
    return view("failed", "sync failed", { detail: finished.error, finishedAt: finished.finished_at });
  }
  if (syncError) return view("failed", "sync failed", { detail: syncError });
  if (finished?.outcome === "cancelled") return view("cancelled", "sync stopped", { finishedAt: finished.finished_at });
  if (finished && lastStatus && UNREAD.test(lastStatus)) {
    return view("failed", "sync failed", { detail: lastStatus.replace(/_/g, " "), finishedAt: finished.finished_at });
  }
  if (finished?.outcome === "succeeded" || finished?.outcome === "partial") {
    return view("done", "synced", { finishedAt: finished.finished_at });
  }
  return view("idle", "", {});
}
