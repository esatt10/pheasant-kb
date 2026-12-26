import type { QuotedValidity } from "../api/types";
export type SentenceState = "backed" | "partly" | "not_backed" | "no_citation" | "added" | "stale" | "unchecked";
export type Origin = "source" | "person" | "added";
export type Latitude = "strict" | "minimal" | "moderate" | "creative";

export interface DraftClaim {
  claim: string;
  verdict: "supported" | "partly" | "unsupported" | "contradicted";
  passage: number | null;
  quote?: string;
  span?: [number, number];
}

export interface DraftSentence {
  id: string;
  text: string;
  cells?: string[];
  origin: Origin;
  state: SentenceState;
  citations: number[];
  edited?: boolean;
  stale_note?: string;
  check?: { state: string; note?: string | null; by?: string; claims: DraftClaim[] };
}

export interface DraftBlock {
  type: "paragraph" | "list" | "steps" | "table" | "code";
  columns?: string[];
  language?: string;
  sentences: DraftSentence[];
}

export interface DraftSection {
  id: string;
  role: string;
  title: string;
  heading: string;
  job: string;
  shape: string;
  critical: boolean;
  passages: number[];
  support: "none" | "thin" | "good";
  gap: string | null;
  markdown: string;
  blocks: DraftBlock[];
}

export interface DraftSource {
  index: number;
  source: string;
  path: string;
  section?: string | null;
  chunk_id?: string | null;
  text: string;
  status: "current" | "changed" | "gone";
  availability: "captured" | "withheld";
  origin?: "served";
  served_by?: string;
  validity?: { state: QuotedValidity["state"]; checked_at: string; note: string };
}

export interface DraftSupport {
  total: number;
  cited: number;
  backed: number;
  partly: number;
  not_backed: number;
  no_citation: number;
  added: number;
  stale: number;
  unchecked: number;
  backed_percent: number;
  added_percent: number;
}

export interface DraftQuestion {
  id: string;
  text: string;
  options: { value: string; label: string }[];
  selected: string;
  free_text: boolean;
  setting: boolean;
}

export interface FollowUp {
  section: string;
  sentence?: string;
  action: "find_support" | "trim" | "write_section" | "raise_latitude";
  text: string;
}

export interface Draft {
  id: string;
  title: string;
  revision: number;
  status: "shaping" | "writing" | "ready";
  problem?: string;
  writing?: { sections: string[]; done: number };
  knowledge_base: string;
  request: string;
  form: { id: string; name: string; label: string; outcome: string };
  brief: Record<string, unknown>;
  assumptions: { id: string; label: string; value: string; by: "person" | "request" | "assumed" }[];
  questions: DraftQuestion[];
  sections: DraftSection[];
  sources: DraftSource[];
  support: DraftSupport;
  ready: { id: string; kind: string; text: string; section: string | null; met: boolean }[];
  follow_ups: FollowUp[];
  conflicts: { between: number[]; kind: string; text: string }[];
  removed: { text: string; reason: string }[];
  undo: string | null;
  saved: { revision: number; at: string; files: { format: string; error?: string }[] } | null;
  applied?: boolean;
  would_remove?: { id: string; text: string }[];
  proposals?: { section: string; title: string }[];
}

export interface DraftCatalog {
  intents: { id: string; label: string; name: string; outcome: string }[];
  latitude: { id: Latitude; label: string; cap: number; summary: string }[];
}

export const OWN_WORDS = "own_words";
export const YOU_CHOOSE = "you_choose";
export const ADDED_LABEL = "Added, not cited";

export const STATE_LABELS: Record<SentenceState, string> = {
  backed: "Backed by its source",
  partly: "Partly backed",
  not_backed: "Cited but not backed",
  no_citation: "Your own view, no citation",
  added: ADDED_LABEL,
  stale: "Source changed since checked",
  unchecked: "Not checked yet",
};

export const VERDICT_LABELS: Record<DraftClaim["verdict"], string> = {
  supported: "In the source",
  partly: "Partly in the source",
  unsupported: "Not in the source",
  contradicted: "The source says the opposite",
};

export const SUPPORT_LABELS: Record<DraftSection["support"], string> = {
  none: "no passages",
  thin: "thin",
  good: "",
};

export const EXPORTS: { format: string; label: string }[] = [
  { format: "pdf", label: "PDF" },
  { format: "docx", label: "Word" },
  { format: "pptx", label: "PowerPoint" },
  { format: "html", label: "HTML page" },
  { format: "md", label: "Markdown" },
  { format: "json", label: "JSON" },
  { format: "zip", label: "All six (.zip)" },
];

export interface MeterPart {
  key: string;
  label: string;
  count: number;
  percent: number;
}

export function meterParts(support: DraftSupport): MeterPart[] {
  const weak = support.partly + support.not_backed + support.stale;
  const rows: [string, string, number][] = [
    ["backed", "backed", support.backed],
    ["weak", "to fix", weak],
    ["own", "your own", support.no_citation],
    ["added", "added, not cited", support.added],
    ["unchecked", "not checked", support.unchecked],
  ];
  return rows
    .filter(([, , count]) => count > 0)
    .map(([key, label, count]) => ({ key, label, count, percent: support.total ? (100 * count) / support.total : 0 }));
}

export function meterText(support: DraftSupport): string {
  if (!support.total) return "Nothing written yet";
  const rest = meterParts(support)
    .filter((part) => part.key !== "backed")
    .map((part) => `${part.count} ${part.label}`);
  return [`${support.backed} of ${support.total} sentences backed`, ...rest].join(", ");
}

export function briefValue(draft: Draft, id: string): string {
  const entry = draft.brief[id];
  const value = entry && typeof entry === "object" && "value" in entry ? (entry as { value: unknown }).value : entry;
  return typeof value === "string" ? value : "";
}

export function sentencesOf(draft: Draft): DraftSentence[] {
  return draft.sections.flatMap((section) => section.blocks.flatMap((block) => block.sentences));
}

export interface PassagePart {
  text: string;
  match: boolean;
}

export function passageParts(source: DraftSource, sentence: DraftSentence): PassagePart[] {
  const spans = (sentence.check?.claims ?? [])
    .filter((claim) => claim.passage === source.index && claim.span && claim.span[1] <= source.text.length)
    .map((claim) => claim.span as [number, number])
    .sort((a, b) => a[0] - b[0]);
  const parts: PassagePart[] = [];
  let at = 0;
  for (const [from, to] of spans) {
    if (to <= at) continue;
    const start = Math.max(from, at);
    if (start > at) parts.push({ text: source.text.slice(at, start), match: false });
    parts.push({ text: source.text.slice(start, to), match: true });
    at = to;
  }
  if (at < source.text.length) parts.push({ text: source.text.slice(at), match: false });
  return parts;
}

export function passageTarget(source: DraftSource, sentence: DraftSentence): { chunkId?: string; passage: string } {
  const claim = sentence.check?.claims.find((c) => c.passage === source.index && c.quote);
  return claim?.quote ? { passage: claim.quote } : { chunkId: source.chunk_id ?? undefined, passage: source.text.slice(0, 200) };
}

export type FixAction = "trim" | "find_support" | "mine" | "remove" | "rewrite" | "edit";

export function fixesFor(sentence: DraftSentence): { action: FixAction; label: string }[] {
  const row = Boolean(sentence.cells);
  const cited = sentence.citations.length > 0;
  const found: { action: FixAction; label: string }[] = [];
  if (cited && !row && sentence.state !== "backed") found.push({ action: "trim", label: "Trim to source" });
  if (sentence.state !== "backed") found.push({ action: "find_support", label: "Find support" });
  if (sentence.origin !== "person") {
    found.push({ action: "mine", label: sentence.origin === "added" ? "Keep as mine" : "Mark as mine" });
  }
  found.push({ action: "edit", label: "Edit" });
  found.push({ action: "remove", label: "Remove" });
  return found;
}

export const LONG_ANSWER = 1200;

export function isLongAnswer(answer: { answer?: string; route?: { depth?: string | null } | null }): boolean {
  const text = answer.answer ?? "";
  return answer.route?.depth === "long" || text.length >= LONG_ANSWER || (text.match(/^#{2,4} /gm) ?? []).length >= 3;
}

export interface ChosenScope {
  sourceFilter: string | null;
  alsoSources: readonly string[];
  pathScope: { source: string; path: string } | null;
}

export function draftScope(scope: ChosenScope): { source_names?: string[]; path_prefix?: string } {
  if (scope.pathScope) return { source_names: [scope.pathScope.source], path_prefix: scope.pathScope.path };
  if (!scope.sourceFilter) return {};
  return { source_names: [scope.sourceFilter, ...scope.alsoSources] };
}

export interface OutlineRow {
  id?: string;
  title: string;
  job?: string;
}

export function sectionText(draft: Draft, id: string): string | undefined {
  return draft.sections.find((section) => section.id === id)?.markdown;
}

export function sentenceText(draft: Draft, id: string): string | undefined {
  const found = sentencesOf(draft).find((sentence) => sentence.id === id);
  return found && `${(found.cells ?? [found.text]).join(" | ")} ${found.citations.join(",")}`;
}

export async function onLatest<T>(
  held: Draft,
  run: (revision: number) => Promise<T>,
  reread: () => Promise<Draft>,
  unchanged: (latest: Draft) => boolean,
  otherwise: string,
): Promise<T> {
  try {
    return await run(held.revision);
  } catch (error) {
    if ((error as { code?: unknown } | null)?.code !== "DRAFT_CHANGED") throw error;
    const latest = await reread();
    if (!unchanged(latest)) throw new Error(otherwise);
    return run(latest.revision);
  }
}

export function moved<T>(rows: readonly T[], from: number, by: -1 | 1): T[] {
  const to = from + by;
  if (to < 0 || to >= rows.length) return [...rows];
  const next = [...rows];
  [next[from], next[to]] = [next[to], next[from]];
  return next;
}

export function outlineChanged(sections: readonly DraftSection[], rows: readonly OutlineRow[]): boolean {
  return (
    sections.length !== rows.length ||
    rows.some((row, at) => row.id !== sections[at].id || row.title.trim() !== sections[at].title)
  );
}

export function changedBrief(draft: Draft, edits: Readonly<Record<string, string>>): Record<string, string> {
  const answers: Record<string, string> = {};
  for (const entry of draft.assumptions) {
    const text = edits[entry.id]?.trim();
    if (text && text !== entry.value) answers[entry.id] = text;
  }
  return answers;
}

export function answersToSend(
  questions: readonly DraftQuestion[],
  picked: Readonly<Record<string, string>>,
  own: Readonly<Record<string, string>>,
): Record<string, string> {
  const answers: Record<string, string> = {};
  for (const question of questions) {
    const value = picked[question.id];
    if (!value || value === YOU_CHOOSE) continue;
    if (value === OWN_WORDS) {
      const text = own[question.id]?.trim();
      if (text) answers[question.id] = text;
    } else {
      answers[question.id] = value;
    }
  }
  return answers;
}
