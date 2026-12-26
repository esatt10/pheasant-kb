import type { AgentFilters, CaptureGuide, CaptureOrigin, GuideStep, TrailEvent, TrailSchedule, TrailSession, TrailSettings } from "./types";

export const PRESET_LABELS: Readonly<Record<string, string>> = {
  banking: "Banking",
  health: "Health",
  mail: "Mail",
  private: "Private sites",
  sign_in: "Sign-in pages",
};

export const COLLECTOR_LABELS: Readonly<Record<string, string>> = {
  extension: "Pages I read in the browser",
  folder: "Work folders on this computer",
  agent: "Pages my agents read",
};

export type CaptureFilter = "all" | "added";

export const HUB_TABS = [
  { id: "captures", to: "/captures", label: "Captures" },
  { id: "trail", to: "/trail", label: "Trail" },
  { id: "agents", to: "/agent-research", label: "Agent research" },
  { id: "history", to: "/ai-history", label: "AI history" },
] as const;
export type HubTab = (typeof HUB_TABS)[number]["id"];

export function hubTab(pathname: string, capture: string | null): HubTab {
  if (capture) return "captures";
  return HUB_TABS.find((tab) => pathname === tab.to || pathname.startsWith(`${tab.to}/`))?.id ?? "captures";
}

export function guideOpen(guide: Pick<CaptureGuide, "used">, stored: string | null): boolean {
  if (stored === "open") return true;
  if (stored === "closed") return false;
  return !guide.used;
}

export function stepOpen(step: GuideStep, tab: HubTab, steps: readonly GuideStep[]): boolean {
  return steps.find((entry) => entry.area === tab && entry.available && !entry.done)?.id === step.id;
}

export function stepBadge(step: GuideStep): string {
  if (step.done) return "Done";
  return step.available ? "To do" : "Off here";
}

export function queryString(values: Readonly<Record<string, string | number | boolean | null | undefined>>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    if (value === null || value === undefined || value === "" || value === false) continue;
    params.set(key, String(value));
  }
  const text = params.toString();
  return text ? `?${text}` : "";
}

export function capturesQuery(filter: CaptureFilter, limit = 50): string {
  return queryString({ origin: filter === "added" ? "added" : null, limit });
}

export function originLabel(origin: CaptureOrigin | string): string {
  switch (origin) {
    case "added":
      return "You added this";
    case "trail":
      return "From your trail";
    case "agent":
      return "An agent read this";
    default:
      return "You saved this";
  }
}

export function markChange(isPrivate: boolean): { private: boolean; label: string } {
  return isPrivate
    ? { private: false, label: "Make shared" }
    : { private: true, label: "Make private" };
}

export function privacyLabel(isPrivate: boolean): string {
  return isPrivate ? "Private, only you" : "Shared with the region";
}

export function normalizeHost(value: string): string | null {
  const host = value.trim().toLowerCase().replace(/^https?:\/\//, "").split(/[/?#]/)[0] ?? "";
  return /^(\*\.)?[a-z0-9-]+(\.[a-z0-9-]+)*$/.test(host) ? host : null;
}

export function safeHref(url: string): string | undefined {
  return /^https?:\/\//i.test(url) ? url : undefined;
}

export function hostOf(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}

export function withEntry(list: readonly string[], entry: string): string[] {
  return [...new Set([...list, entry])].sort();
}

export function withoutEntry(list: readonly string[], entry: string): string[] {
  return list.filter((item) => item !== entry);
}

export function withPreset(presets: readonly string[], preset: string, on: boolean): string[] {
  const set = new Set(presets);
  if (on) set.add(preset);
  else set.delete(preset);
  return [...set];
}

export function linesToList(text: string): string[] {
  return [...new Set(text.split(/\r?\n/).map((line) => line.trim()).filter(Boolean))];
}

export function listToLines(list: readonly string[]): string {
  return list.join("\n");
}

export function reasonText(reason: string): string {
  if (!reason) return "";
  if (reason.startsWith("preset:")) {
    const preset = reason.slice("preset:".length);
    return `Left out by the ${PRESET_LABELS[preset] ?? preset.replace(/_/g, " ")} rule`;
  }
  if (reason === "removed") return "You marked this as not work";
  return reason.replace(/_/g, " ");
}

export function decisionText(event: Pick<TrailEvent, "decision" | "capture_id">): string {
  if (event.decision === "kept") return event.capture_id ? "Captured" : "Uploaded";
  if (event.decision === "noise") return "Not work";
  if (event.decision === "candidate") return "Waiting for a decision";
  return "Seen";
}

export function eventActions(event: Pick<TrailEvent, "decision" | "capture_id" | "uploaded">): {
  remove: boolean;
  makePrivate: boolean;
  notWork: boolean;
} {
  return {
    remove: Boolean(event.capture_id) && event.decision === "kept",
    makePrivate: Boolean(event.capture_id),
    notWork: event.decision !== "noise",
  };
}

export function dayLabel(iso: string | null | undefined): string {
  if (!iso) return "";
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "";
  return at.toLocaleDateString(undefined, { weekday: "long", month: "short", day: "numeric" });
}

export function agentQuery(filters: AgentFilters): string {
  return queryString({ ...filters, limit: filters.limit ?? 50 });
}

export function hasAgentFilters(filters: AgentFilters): boolean {
  return Object.entries(filters).some(([key, value]) => key !== "limit" && Boolean(value));
}

export function settingsPatch(settings: TrailSettings, change: Partial<Pick<TrailSettings, "collectors" | "never_collect" | "presets" | "paused" | "retention_days" | "folders">>): Partial<TrailSettings> {
  return { ...change, collectors: { ...settings.collectors, ...(change.collectors ?? {}) } };
}

export const DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"] as const;
export const DEFAULT_SCHEDULE: TrailSchedule = { days: [0, 1, 2, 3, 4], start: "09:00", end: "17:00" };
const CLOCK = /^([01]\d|2[0-3]):[0-5]\d$/;

export function scheduleOf(value: unknown): TrailSchedule | null {
  if (!value || typeof value !== "object") return null;
  const raw = value as Partial<Record<keyof TrailSchedule, unknown>>;
  const days = Array.isArray(raw.days)
    ? raw.days.filter((day): day is number => Number.isInteger(day) && day >= 0 && day <= 6)
    : [0, 1, 2, 3, 4, 5, 6];
  return {
    days: [...new Set(days)].sort((a, b) => a - b),
    start: typeof raw.start === "string" ? raw.start : "00:00",
    end: typeof raw.end === "string" ? raw.end : "24:00",
  };
}

export function scheduleProblem(schedule: TrailSchedule): string | null {
  if (!schedule.days.length) return "Choose at least one day.";
  if (!CLOCK.test(schedule.start) || !CLOCK.test(schedule.end)) return "Times are HH:MM.";
  if (schedule.start === schedule.end) return "The start and end times must differ.";
  return null;
}

export function scheduleText(schedule: TrailSchedule | null): string {
  if (!schedule) return "Any time";
  const days = schedule.days.length === 7 ? "every day" : schedule.days.map((day) => DAY_NAMES[day].slice(0, 3)).join(", ");
  return `${days}, ${schedule.start} to ${schedule.end}`;
}

export function seenIn(sessions: readonly TrailSession[], captureId: string): string[] {
  const labels: string[] = [];
  for (const session of sessions) {
    if (!session.events.some((event) => event.capture_id === captureId)) continue;
    const topic = session.topic.slice(0, 3).join(", ") || "Untitled session";
    labels.push(`${topic} · ${dayLabel(session.started_at)}`);
  }
  return labels;
}
