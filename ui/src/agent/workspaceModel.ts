import type { ChatAnswer, Citation, ModelRoutingPolicy } from "../api/types";
import type { ChatTurn } from "../state/session";
import type { Part } from "./talkModel";

export const KEPT_TURNS = 30;

export interface Conversation {
  id: string;
  turns: ChatTurn[];
  draft: string;
  routing?: ModelRoutingPolicy | null;
}

export function baseOf(source: string | null | undefined, configured: string): string {
  const cut = (source ?? "").indexOf("~");
  return cut > 0 ? source!.slice(0, cut) : configured;
}

export function localName(source: string): string {
  const cut = source.indexOf("~");
  return cut > 0 ? source.slice(cut + 1) : source;
}

export interface CitedBase {
  id: string;
  name: string;
  citations: Citation[];
}

export function citedBases(answer: ChatAnswer, names: Record<string, string>, configured: string): CitedBase[] {
  const cited = answer.citations.some((one) => one.used) ? answer.citations.filter((one) => one.used) : answer.citations;
  const found = new Map<string, CitedBase>();
  for (const citation of cited) {
    const web = citation.type === "web_page";
    const id = web ? "" : baseOf(citation.source_id, configured);
    const held = found.get(id) ?? { id, name: web ? "The web" : (names[id] ?? id), citations: [] };
    held.citations.push(citation);
    found.set(id, held);
  }
  return [...found.values()];
}

export function unfinished(turn: ChatTurn | undefined): boolean {
  return Boolean(turn && !turn.answer && !turn.talk && !turn.error);
}

export function keep(held: unknown): Conversation | null {
  const found = held as Partial<Conversation> | null;
  if (!found || typeof found.id !== "string" || !Array.isArray(found.turns)) return null;
  const turns = found.turns.filter((turn) => turn && typeof turn.id === "string" && typeof turn.question === "string");
  return { id: found.id, turns: turns.slice(-KEPT_TURNS), draft: typeof found.draft === "string" ? found.draft : "", routing: found.routing ?? null };
}

export function tagged(part: Part, made: Part[]): Part[] {
  if (!part.knowledge_base) return made;
  const { knowledge_base, knowledge_base_name } = part;
  return made.map((one) => ({ knowledge_base, knowledge_base_name, ...one }));
}

const LABELLED = new Set(["item", "task", "card", "result", "finding", "action", "correction", "corrected", "done"]);

export function whereOf(part: Part): string | null {
  return LABELLED.has(part.type) ? (part.knowledge_base_name ?? null) : null;
}
