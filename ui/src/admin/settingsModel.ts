import { choiceSays } from "../session/settingsModel";

export interface AdminSetting {
  name: string;
  label: string;
  says: string;
  area: string;
  page: string;
  kind: "switch" | "choice" | "number" | "text" | "many" | "object";
  choices: string[];
  labels?: Record<string, string>;
  unit: string;
  value: unknown;
  default: unknown;
  origin: "built_in" | "workspace" | "knowledge_base" | "lock";
  changed: boolean;
  locked?: boolean;
  lockable?: boolean;
  per_knowledge_base: boolean;
  can_change: boolean;
  who: string;
  warns: string;
}

export interface AdminArea {
  id: string;
  label: string;
  says: string;
  pages: { id: string; label: string }[];
}

export interface AdminSettings {
  knowledge_base: string;
  agents_paused: boolean;
  areas: AdminArea[];
  settings: AdminSetting[];
}

const MOVED: Record<string, string> = { "web-search": "web", spend: "limits" };

const SAID: Record<string, Record<string, string>> = {
  "web_research.mode": {
    off: "Never",
    fallback: "When the knowledge base falls short",
    always: "On every answer",
    agentic: "Inside every search of an answer",
  },
  "web_research.effort": { low: "Low", medium: "Medium", high: "High" },
  "web_research.exa_type": { lite: "Lite", auto: "Auto", "deep-lite": "Deep, light", deep: "Deep" },
  "web_research.exa_over_cap": { fallback: "Go on with SearXNG", refuse: "Refuse the web" },
  "media.pages": { off: "Off", auto: "Where text is missing", every: "Every page" },
  "media.recordings": { off: "Off", words: "Words only", words_and_picture: "Words and picture" },
  "media.online_video": { allowed_files: "Files that may be read", google: "And Google reads YouTube" },
  "media.page_videos": { list: "List them, then ask", read_allowed: "Read allowed files" },
  "media.sponsors": { keep: "Keep", mark: "Mark only", skip: "Leave out of answers" },
  "media.speech_service": { mai: "Microsoft MAI-Transcribe", scribe: "ElevenLabs Scribe" },
  "answer_reuse.mode": { off: "Never", auto: "When the evidence is the same" },
  "live_sources.default": { include: "Ask them too", exclude: "Leave them out" },
};
const WORDS: Record<string, string> = {
  searxng: "SearXNG",
  exa: "Exa",
  answers: "Answers",
  gtm: "GTM research",
  websets: "Web tables",
  auto: "Automatic",
  files: "Files",
  report: "Reports",
  thread: "Conversations",
  draft: "Drafts",
  question: "Watched questions",
};

export function settle(areas: AdminArea[], asked: string | null, extra: { id: string }[]): { area: string; page: string } | null {
  const page = asked === null ? undefined : (MOVED[asked] ?? asked);
  if (extra.some((tab) => tab.id === page)) return { area: "apps", page: page as string };
  const area = areas.find((one) => one.pages.some((entry) => entry.id === page)) ?? areas.find((one) => one.id === page && one.pages.length) ?? areas.find((one) => one.pages.length);
  if (!area) return extra[0] ? { area: "apps", page: extra[0].id } : null;
  return { area: area.id, page: area.pages.some((entry) => entry.id === page) ? (page as string) : area.pages[0].id };
}

export function choiceLabel(setting: AdminSetting, value: string): string {
  const session = setting.name.startsWith("agent_session.") ? choiceSays(setting.name.slice("agent_session.".length), value) : value;
  if (session !== value) return session;
  return setting.labels?.[value] ?? SAID[setting.name]?.[value] ?? WORDS[value] ?? value.replace(/_/g, " ");
}

export function isOrder(setting: AdminSetting): boolean {
  return setting.name === "web_research.providers";
}

export function orders(choices: string[]): string[][] {
  return choices.flatMap((one) => [[one], ...orders(choices.filter((other) => other !== one)).map((rest) => [one, ...rest])]);
}

const SPANS: [number, string][] = [[86_400, "day"], [3_600, "hour"], [60, "minute"]];

export function spanSays(seconds: number): string {
  for (const [size, word] of SPANS) {
    if (seconds >= size && seconds % size === 0) {
      const count = seconds / size;
      return `${count.toLocaleString("en-US")} ${word}${count === 1 ? "" : "s"}`;
    }
  }
  return "";
}

export function valueSays(setting: AdminSetting, value: unknown): string {
  if (value === null || value === undefined || value === "") return "Not set";
  if (setting.kind === "switch") return value ? "On" : "Off";
  if (Array.isArray(value)) return value.length ? value.map((one) => (typeof one === "string" ? choiceLabel(setting, one) : JSON.stringify(one))).join(", ") : "None";
  if (typeof value === "object") {
    const parts = Object.entries(value as Record<string, unknown>).map(([key, held]) => `${key}: ${String(held)}`);
    return parts.length ? parts.join(", ") : "None";
  }
  if (setting.kind === "number") {
    const amount = Number(value);
    if (setting.unit === "dollars") return `$${amount.toLocaleString("en-US")}`;
    const span = setting.unit === "seconds" ? spanSays(amount) : "";
    return span || `${amount.toLocaleString("en-US")}${setting.unit ? ` ${setting.unit}` : ""}`;
  }
  return choiceLabel(setting, String(value));
}

export function originSays(setting: AdminSetting): string {
  if (setting.origin === "lock") return "Locked by an Admin";
  if (setting.origin === "knowledge_base") return "Set for this knowledge base";
  if (setting.origin === "workspace") return `Changed. Standard is ${valueSays(setting, setting.default)}`;
  return "Standard";
}

export function readNumber(text: string): number | null | undefined {
  const trimmed = text.trim();
  if (trimmed === "") return null;
  const amount = Number(trimmed);
  return Number.isFinite(amount) ? amount : undefined;
}

export function readMany(setting: AdminSetting, text: string): (string | number)[] {
  const parts = text.split(",").map((one) => one.trim()).filter(Boolean);
  const numbers = Array.isArray(setting.default) && setting.default.length > 0 && setting.default.every((one) => typeof one === "number");
  return numbers ? parts.map(Number) : parts;
}

export function pageLabel(areas: AdminArea[], page: string): string {
  for (const area of areas) {
    const found = area.pages.find((one) => one.id === page);
    if (found) return `${area.label}, ${found.label}`;
  }
  return "";
}

export function lookable(settings: AdminSetting[], areas: AdminArea[]): AdminSetting[] {
  const open = new Set(areas.flatMap((area) => area.pages.map((page) => page.id)));
  return settings.filter((one) => open.has(one.page));
}

export function same(left: unknown, right: unknown): boolean {
  return JSON.stringify(left) === JSON.stringify(right);
}
