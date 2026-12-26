import type { Change, Entry, Product, Products, Session, Turn } from "./types";

export const TABS = [
  { id: "timeline", to: "/ai-history", label: "Timeline" },
  { id: "channels", to: "/ai-history/channels", label: "Channels" },
  { id: "topics", to: "/ai-history/topics", label: "Topics" },
  { id: "products", to: "/ai-history/products", label: "Products" },
  { id: "patterns", to: "/ai-history/patterns", label: "Patterns" },
] as const;
export type HistoryTabId = (typeof TABS)[number]["id"];

export const FILTERS = ["channel", "topic", "session", "conversation", "product", "voice"] as const;
export type Filters = Partial<Record<(typeof FILTERS)[number] | "since" | "until", string>>;

export const VOICES: Readonly<Record<string, string>> = {
  you: "You said",
  assistant: "Assistant said",
  tool: "Tool returned",
  other: "Someone else",
  product: "Product added",
};

export const EXPORT_STEPS: Readonly<Record<string, string>> = {
  chatgpt: "In ChatGPT, open Settings, Data controls, Export data. The emailed link can take up to 7 days and lasts 24 hours.",
  claude: "In Claude, open Settings, Privacy, Export data. The emailed link lasts 24 hours.",
  gemini: "In Google Takeout, choose My Activity, then only Gemini Apps, as JSON. You can repeat it every 2 months for a year.",
};

export function historyTab(pathname: string): HistoryTabId {
  return TABS.find((tab) => tab.id !== "timeline" && pathname === tab.to)?.id ?? "timeline";
}

export function dayKey(at: string): string {
  const day = new Date(at);
  const two = (n: number) => String(n).padStart(2, "0");
  return `${day.getFullYear()}-${two(day.getMonth() + 1)}-${two(day.getDate())}`;
}

export function dayStart(key: string): Date {
  const [year, month, day] = key.split("-").map(Number);
  return new Date(year as number, (month as number) - 1, day);
}

export function shiftDays(key: string, days: number): string {
  const start = dayStart(key);
  return dayKey(new Date(start.getFullYear(), start.getMonth(), start.getDate() + days, 12).toISOString());
}

export function weekOf(first: string): { days: string[]; since: string; until: string } {
  const days = Array.from({ length: 7 }, (_, index) => shiftDays(first, index));
  return { days, since: dayStart(first).toISOString(), until: dayStart(shiftDays(first, 7)).toISOString() };
}

export function validDay(value: string | null): string | null {
  return value && /^\d{4}-\d\d-\d\d$/.test(value) && !Number.isNaN(dayStart(value).getTime()) ? value : null;
}

export function dayTitle(key: string): string {
  return dayStart(key).toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
}

export function clock(at: string): string {
  return new Date(at).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
}

export function plural(count: number, word: string): string {
  return `${count.toLocaleString()} ${count === 1 ? word : `${word}s`}`;
}

export function age(at: string | null, now: number): string {
  if (!at) return "Nothing yet";
  const seconds = Math.max(0, Math.round((now - Date.parse(at)) / 1000));
  if (seconds < 60) return `${plural(seconds, "second")} ago`;
  if (seconds < 3600) return `${plural(Math.round(seconds / 60), "minute")} ago`;
  if (seconds < 172_800) return `${plural(Math.round(seconds / 3600), "hour")} ago`;
  return `${plural(Math.round(seconds / 86_400), "day")} ago`;
}

export interface Sitting {
  kind: "sitting";
  id: string;
  at: string;
  until: string;
  first: Turn;
  turns: Turn[];
  exchanges: number;
}

export interface Day {
  key: string;
  entries: (Sitting | Change)[];
}

export function byDay(items: readonly Entry[]): Day[] {
  const days: Day[] = [];
  for (const item of items) {
    const key = dayKey(item.at);
    let day = days[days.length - 1];
    if (day?.key !== key) {
      day = { key, entries: [] };
      days.push(day);
    }
    if (item.kind === "change") {
      day.entries.push(item);
      continue;
    }
    const open = day.entries.find((entry): entry is Sitting => entry.kind === "sitting" && entry.id === item.session.id);
    if (open) {
      open.turns.push(item);
      open.at = item.at;
      open.first = item;
    } else {
      day.entries.push({ kind: "sitting", id: item.session.id, at: item.at, until: item.at, first: item, turns: [item], exchanges: 0 });
    }
  }
  for (const day of days) {
    for (const entry of day.entries) {
      if (entry.kind === "sitting") entry.exchanges = new Set(entry.turns.map((turn) => turn.exchange)).size;
    }
  }
  return days;
}

export function shownLine(sitting: Sitting): Turn {
  return [...sitting.turns].reverse().find((turn) => turn.voice === "you") ?? sitting.first;
}

export interface Lane {
  id: string;
  name: string;
  bars: { session: Session; left: number; width: number }[];
}

export function lanes(sessions: readonly Session[], since: string, until: string): Lane[] {
  const start = Date.parse(since);
  const span = Date.parse(until) - start;
  const found = new Map<string, Lane>();
  for (const session of sessions) {
    const id = session.channel.id ?? "";
    const lane = found.get(id) ?? { id, name: session.channel.name ?? "No channel", bars: [] };
    found.set(id, lane);
    const from = Math.max(0, Date.parse(session.started_at) - start);
    const to = Math.min(span, Date.parse(session.ended_at) - start);
    const width = Math.max(1.5, ((to - from) / span) * 100);
    lane.bars.push({ session, left: Math.min(100 - width, (from / span) * 100), width });
  }
  return [...found.values()].sort((a, b) => b.bars.length - a.bars.length || a.name.localeCompare(b.name));
}

export function changeText(change: Change): string {
  const before = String(change.before.name ?? change.before.channel ?? "");
  const after = String(change.after.name ?? change.after.channel ?? "");
  const what = change.object === "turn" ? "line" : change.object;
  switch (change.action) {
    case "renamed":
      return `“${before}” is now “${after}”`;
    case "joined":
      return `“${before}” joined “${after}”`;
    case "split":
      return `“${after}” left “${before}”`;
    case "moved":
      return before ? `Moved from “${before}” to “${after}”` : `Moved into “${after}”`;
    case "added":
      return after ? `New ${what}: ${after}` : `New ${what}`;
    default:
      return after || before ? `${after || before}` : what;
  }
}

export function changeTitle(change: Change): string {
  const what = change.object === "turn" ? "line" : change.object;
  const action = change.action.replaceAll("_", " ");
  if (change.action === "added") return `A ${what} appeared`;
  const who = change.made_by === "You" ? "You" : change.made_by === "pheasant" ? "pheasant" : "The product";
  return `${who} ${action} a ${what}`;
}

export function headline(products: Products): string {
  if (products.settings.paused) return "Everything is paused. Nothing new is kept.";
  const on = products.products.filter((product) => product.on);
  if (on.length === 0) return "Your AI history is off. Switch on a product to begin.";
  const gap = on.find((product) => product.gap);
  if (gap) return `${gap.name} has gone quiet.`;
  const due = on.find((product) => product.import_due);
  if (due) return `${due.name} needs a new export.`;
  const live = on.filter((product) => product.way === "live").length;
  return live > 0 ? `${plural(live, "product")} ${live === 1 ? "is" : "are"} live.` : `${plural(on.length, "product")} on, by export.`;
}

export function productState(product: Product): string {
  if (product.state === "off") return "Off";
  if (product.state === "paused") return "Paused";
  if (product.state === "gap") return "Gap";
  return product.way === "live" ? "Live" : "Export";
}

export function removedText(counts: Record<string, number> | undefined): string {
  const parts = [
    [counts?.conversations ?? 0, "conversation"],
    [counts?.turns ?? 0, "line"],
  ] as const;
  return parts.map(([count, word]) => plural(count, word)).join(" and ");
}

export function rangeText(days: readonly string[]): string {
  const show = (key: string) => dayStart(key).toLocaleDateString(undefined, { month: "long", day: "numeric" });
  return `${show(days[0] as string)} to ${show(days[days.length - 1] as string)}`;
}

