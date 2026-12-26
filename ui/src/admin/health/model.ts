import type { HealthDisk, RegionStatus } from "../../api/types";

const MINUTE = 60_000;

export type HealthTone = "ok" | "busy" | "warn" | "bad";

export function badge(status: RegionStatus | null | undefined, reachable: boolean): { label: string; tone: HealthTone } {
  if (!reachable) return { label: "Offline", tone: "bad" };
  if (status?.health === "needs_you") return { label: "Needs you", tone: "warn" };
  if (status?.health === "tidying") return { label: "Tidying", tone: "busy" };
  return { label: status?.health_label ?? "Connected", tone: "ok" };
}

export function gigabytes(bytes: number | null | undefined): string {
  const value = Math.max(0, Number(bytes ?? 0));
  if (value >= 1024 ** 3) {
    const size = value / 1024 ** 3;
    return `${size >= 100 ? Math.round(size) : size.toFixed(1)} GB`;
  }
  if (value >= 1024 ** 2) return `${Math.round(value / 1024 ** 2)} MB`;
  return `${Math.round(value / 1024)} KB`;
}

export function days(count: number): string {
  if (count >= 60) return `about ${Math.round(count / 30)} months`;
  const whole = Math.max(1, Math.round(count));
  return whole === 1 ? "about a day" : `about ${whole} days`;
}

export function leaves(at: string | null | undefined, now = Date.now()): string {
  const left = Date.parse(at ?? "") - now;
  if (!Number.isFinite(left)) return "";
  if (left <= 0) return "leaves at the next tidy";
  const whole = Math.ceil(left / (24 * 60 * MINUTE));
  return whole === 1 ? "leaves within a day" : `leaves in ${whole} days`;
}

export function diskSentence(disk: HealthDisk): string | null {
  if (disk.level === "refuse") return "Almost full. New content waits.";
  if (disk.level === "pause") return "Filling up. Large loads and exports wait.";
  if (disk.days_to_tidy_level != null && disk.days_to_tidy_level < 730) {
    return `At this pace, it reaches 80% in ${days(disk.days_to_tidy_level)}.`;
  }
  return disk.level === "tidy" ? "Getting full. Pheasant is tidying now." : null;
}

export function runLabel(now: number, later: number, days: number): string {
  if (now > 0 && later > 0) return `Free ${gigabytes(now)} and hold ${gigabytes(later)}`;
  if (later > 0) return `Hold ${gigabytes(later)} for ${days} days`;
  return `Free ${gigabytes(now)}`;
}

export function settingsText(settings: Record<string, string>): string {
  return Object.entries(settings).map(([name, value]) => `${name}=${value}`).join("\n");
}
