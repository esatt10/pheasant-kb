import type { ActivityItem } from "../activity/model";

export function queuedSyncs(items: readonly ActivityItem[]): ActivityItem[] {
  return items.filter((item) =>
    item.kind === "sync" && item.active && item.state === "waiting" && !item.retry,
  );
}

export function longestWait(items: readonly ActivityItem[]): number | null {
  const waits = items.flatMap((item) => (item.waiting_seconds && item.waiting_seconds > 0 ? [item.waiting_seconds] : []));
  return waits.length ? Math.max(...waits) : null;
}

export function noticeKey(items: readonly ActivityItem[]): string {
  return items.map((item) => item.id).sort().join("\n");
}

export function dismissedStill(dismissed: string | null, items: readonly ActivityItem[]): boolean {
  if (dismissed === null) return false;
  const known = new Set(dismissed.split("\n"));
  return items.every((item) => known.has(item.id));
}
