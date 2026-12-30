export interface WikiEntry {
  slug: string;
  title: string;
  kind: string;
  state: "published" | "held";
  documents: number;
  summary?: string;
  updated_at: string;
}

export interface WikiStatus {
  enabled: boolean;
  state: "idle" | "waiting" | "running" | "paused" | "hidden" | "off";
  waiting: boolean;
  first_built_at: string | null;
  pages: number;
  held: number;
  set_aside?: number;
  progress: {
    done?: number;
    total?: number;
    now?: string;
    left?: number;
    why?: string;
    stopped?: string;
    finished_at?: string;
  };
  can_edit: boolean;
  can_manage: boolean;
}

export interface WikiIndex {
  knowledge_base: string;
  wiki: WikiStatus;
  pages: WikiEntry[];
  set_aside?: { slug: string; title: string }[];
  total?: number;
}

export interface WikiSentence {
  id: string;
  text: string;
  citations: number[];
  state: string;
  cells?: string[];
  edited?: boolean;
  note?: string;
}

export interface WikiBlock {
  type?: string;
  head?: string[];
  sentences: WikiSentence[];
}

export interface WikiSource {
  index: number;
  source: string;
  path: string;
  section?: string;
  url?: string;
  chunk_id?: string;
  text?: string;
}

export interface WikiLog {
  at: string;
  did: string;
  by: string;
  why?: string;
  sections?: number;
  sources?: string[];
  superseded?: string[];
}

export interface WikiPageData extends WikiEntry {
  id: string;
  written_by: string;
  revision: number;
  sections: { id: string; heading: string; blocks: WikiBlock[] }[];
  sources: WikiSource[];
  withheld: number;
  related: { title: string; slug?: string; company?: string }[];
  log: WikiLog[];
  can_undo: boolean;
}

export interface HeldPage {
  slug: string;
  title: string;
  why: string;
  revision: number;
  new_page: boolean;
  added: string[];
  removed: string[];
}

export interface BuildEstimate {
  status: "estimate" | "queued" | "nothing";
  pages: number;
  cost: number | null;
  each: number | null;
  first_build_limit: number;
  says?: string;
}

const counted = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;

export function money(value: number): string {
  if (value === 0) return "nothing";
  if (value < 0.01) return "under 1 cent";
  return `about $${value.toFixed(2)}`;
}

export function statusSays(wiki: WikiStatus): string {
  if (!wiki.enabled || wiki.state === "off" || wiki.state === "hidden") return "The wiki is off here. An Admin can turn it on.";
  const { progress } = wiki;
  if (wiki.state === "running") {
    const place = progress.total ? ` ${Math.min((progress.done ?? 0) + 1, progress.total)} of ${progress.total}` : "";
    return progress.now ? `Writing page${place}: ${progress.now}` : "Checking what changed…";
  }
  if (wiki.state === "paused") return "Paused. Pages stay as they are until somebody resumes it.";
  if (progress.why) return progress.left ? `${progress.why} ${counted(progress.left, "page")} not written yet.` : progress.why;
  if (wiki.waiting) return "It starts in a few seconds.";
  if (!wiki.first_built_at && !wiki.pages) return "No pages yet. They are written after the next sync.";
  if (progress.left) return `Up to date. ${counted(progress.left, "more topic")} could have a page.`;
  return "Up to date.";
}

export function asideSays(count: number): string {
  return `${counted(count, "page")} set aside`;
}

export function estimateSays(told: BuildEstimate): string {
  if (!told.pages) return "The most relevant topics already have their pages.";
  const pages = counted(told.pages, "page");
  if (told.cost === null) return `${pages} to write. The model has no stated price, so a limit can't be held.`;
  return `${pages} to write, for ${money(told.cost)}.`;
}

export function roomFor(told: BuildEstimate): number {
  return Math.max(0.05, Math.ceil(Math.round((told.cost ?? 0) * 150_000) / 1000) / 100);
}

const MARKS: Record<string, { label: string; says: string }> = {
  stale: { label: "source changed", says: "A document this rests on has changed since it was written." },
  partly: { label: "partly backed", says: "The cited documents state only part of this." },
  not_backed: { label: "not backed", says: "The cited documents don't say this." },
  unchecked: { label: "not checked", says: "This has not been checked against its documents yet." },
  added: { label: "added by a person", says: "A person wrote this without a document." },
};

export function markOf(unit: WikiSentence): { label: string; says: string } | null {
  if (unit.state === "backed") return null;
  const mark = MARKS[unit.state] ?? MARKS.unchecked;
  return unit.note ? { ...mark, says: unit.note } : mark;
}

const DID: Record<string, string> = {
  written: "Written",
  rewritten: "Rewritten",
  held: "A rewrite waits for a steward",
  published: "Published by a steward",
  "turned down": "A steward turned the page down",
  "kept as it was": "A steward kept the old version",
  edited: "A sentence was edited",
  "sentence removed": "A sentence was removed",
  "taken back": "The last change was taken back",
};

export function logSays(entry: WikiLog): string {
  const did = DID[entry.did] ?? entry.did;
  const from = entry.sources?.length
    ? ` because ${entry.sources[0].split("/").pop()}${entry.sources.length > 1 ? ` and ${entry.sources.length - 1} more` : ""} changed`
    : "";
  return `${did}${from}.`;
}

export function kindSays(kind: string): string {
  if (kind === "entity") return "Name";
  return kind === "type" ? "Concept type" : "Topic";
}
