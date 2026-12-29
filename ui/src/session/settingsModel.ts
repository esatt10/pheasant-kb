import type { WebMode } from "../chat/trustModel";

export interface SettingRow {
  name: string;
  label: string;
  says: string;
  choices: string[];
  lockable: boolean;
  value: string;
  origin: "built_in" | "workspace" | "knowledge_base" | "session" | "lock";
  locked: boolean;
}

export interface SessionSettings {
  id?: string;
  settings: SettingRow[];
  session: Record<string, unknown>;
  changed: string[];
  who_can_change: string;
  spent?: number;
}

export type Changes = Record<string, string | string[] | null>;

const ORIGINS: Record<SettingRow["origin"], string> = {
  built_in: "Standard",
  workspace: "Set for the workspace",
  knowledge_base: "Set for this knowledge base",
  session: "Changed for this session",
  lock: "Locked by an Admin",
};

const SAID: Record<string, Record<string, string>> = {
  web: { auto: "Auto (recommended)", on: "On", off: "Off" },
  length: { auto: "Auto length", short: "Short", medium: "Medium", long: "Detailed" },
  reasoning: { auto: "Auto", low: "Quick", medium: "Medium", high: "Thorough" },
  artifacts: { include: "Used", exclude: "Left out", only: "Only these" },
  live: { auto: "Auto", include: "Asked too", exclude: "Left out", only: "Only these" },
  without_asking: { nothing: "Ask me before every change", changes: "Do changes I can undo at once" },
};

export function originSays(row: SettingRow): string {
  return ORIGINS[row.origin];
}

export function choiceSays(name: string, value: string): string {
  return SAID[name]?.[value] ?? value;
}

export function rowOf(held: SessionSettings | undefined, name: string): SettingRow | undefined {
  return held?.settings.find((one) => one.name === name);
}

export function valueOf(held: SessionSettings | undefined, name: string): string | null {
  const value = rowOf(held, name)?.value;
  return value && value !== "auto" ? value : null;
}

export function own(held: SessionSettings | undefined, name: string): string | null {
  const row = rowOf(held, name);
  return row?.origin === "session" ? row.value : null;
}

export function listOf(held: SessionSettings | undefined, name: string): string[] {
  const value = held?.session[name];
  return Array.isArray(value) ? value.map(String) : [];
}

export function textOf(held: SessionSettings | undefined, name: string): string {
  const value = held?.session[name];
  return typeof value === "string" ? value : "";
}

export function webOf(held: SessionSettings | undefined): WebMode {
  const row = rowOf(held, "web");
  if (!row || (row.origin !== "session" && row.value === "auto") || row.origin === "knowledge_base") return "default";
  return ({ auto: "fallback", on: "always", off: "off" } as const)[row.value as "auto" | "on" | "off"] ?? "default";
}

export function applied(held: SessionSettings, changes: Changes, base?: SessionSettings): SessionSettings {
  const settings = held.settings.map((row) => {
    if (!(row.name in changes) || row.locked) return row;
    const value = changes[row.name];
    if (value === null) {
      const back = rowOf(base, row.name);
      return back && back.origin !== "session" ? back : { ...row, origin: "built_in" as const, value: row.choices[0] ?? "auto" };
    }
    return { ...row, value: String(value), origin: "session" as const };
  });
  const session = { ...held.session };
  for (const [name, value] of Object.entries(changes)) {
    if (settings.some((row) => row.name === name)) continue;
    if (value === null || value.length === 0) delete session[name];
    else session[name] = value;
  }
  const changed = [...settings.filter((row) => row.origin === "session").map((row) => row.name), ...Object.keys(session)];
  return { ...held, settings, session, changed: changed.sort() };
}

function some(values: string[]): string[] | null {
  return values.length ? values : null;
}

export function requestOf(held: SessionSettings | undefined) {
  const picked = (name: string) => {
    const value = own(held, name);
    return value && value !== "auto" ? value : null;
  };
  const web = own(held, "web");
  const effort = picked("reasoning");
  return {
    depth: picked("length") as "short" | "medium" | "long" | null,
    web: web ? ({ auto: "fallback", on: "always", off: "off" }[web] ?? null) : null,
    artifacts: picked("artifacts"),
    live: picked("live") as "include" | "exclude" | "only" | null,
    workflow: picked("workflow"),
    decision_model: picked("decision_model"),
    as_of: textOf(held, "as_of") || null,
    source_names: some(listOf(held, "sources")),
    source_types: some(listOf(held, "source_types")),
    exclude_documents: some(listOf(held, "exclude_documents")),
    path_prefix: textOf(held, "path_prefix") || null,
    knowledge_bases: some(listOf(held, "knowledge_bases")),
    ...(effort ? { options: { reasoning_effort: effort } } : {}),
  };
}

export type RequestFields = ReturnType<typeof requestOf>;

export function splitList(text: string): string[] {
  return [...new Set(text.split(/[,\n]/).map((one) => one.trim()).filter(Boolean))];
}

export function spentSays(dollars: number | undefined): string {
  if (!dollars) return "Nothing spent in this session yet.";
  return `Spent in this session: ${dollars < 0.01 ? "under $0.01" : `$${dollars.toFixed(2)}`}.`;
}

export const ONLY_IN_ASK: Record<string, string> = {
  attachments: "A file is added to one knowledge base, so it is attached in that knowledge base's Ask.",
  "@current and @dir": "They mean the file and folder that are open beside Ask.",
};
