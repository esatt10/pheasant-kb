import type { ChatAnswer } from "../api/types";
import type { ActionPart } from "../learning/ActionCard";
import type { Correction, CorrectionDraft } from "../learning/api";
import type { Finding } from "../findings/api";
import type { Task, TaskCard, TaskRun } from "../schedules/api";
import type { PreparedItem } from "../watches/api";
import type { ChatTurn } from "../state/session";
import type { PageLooks } from "./pageModel";
import { pagesOf } from "../learning/model";
import type { ActionSet } from "../sets/model";
import { fromPart, isList, listSays } from "./listModel";

const LONGEST = 4_000;
const FOR_AGENT = /^@agent\b/i;
const RECENT = 4;
const REPLIED = 400;

export type Tone = "plain" | "note" | "problem";

export interface LogEntry {
  day: string;
  label: string;
  changes: number;
  examples: string[];
  why: string;
}

export type Part = { knowledge_base?: string; knowledge_base_name?: string } & (
  | { type: "text"; text: string; tone: Tone }
  | { type: "facts"; title: string; rows: { label: string; value: string }[] }
  | { type: "item"; item: PreparedItem; code: string; usable: boolean }
  | { type: "log"; title: string; lines: LogEntry[] }
  | { type: "task"; task: Task }
  | { type: "card"; ask: string; card: TaskCard; workspace?: boolean }
  | { type: "result"; task: Task; run: TaskRun }
  | { type: "finding"; finding: Finding; code: string; can_review: boolean }
  | { type: "answer"; answer: ChatAnswer }
  | { type: "question"; question: string; with?: Record<string, unknown>; looked_in?: string[]; wider?: string }
  | { type: "sets"; sets: ActionSet[] }
  | { type: "done"; title: string; says?: string; step?: string; can_undo?: boolean; open?: string }
  | { type: "choices"; options: Suggestion[] }
  | ActionPart
  | ({ type: "correction" } & CorrectionDraft)
  | { type: "corrected"; made: Correction }
  | { type: "open_kb"; id: string }
  | { type: "link"; label: string; to: string }
);

export interface Suggestion {
  label: string;
  say: string;
}

export interface Reply {
  scope: "knowledge_base" | "workspace";
  knowledge_base: string | null;
  intent: string;
  parts: Part[];
  text: string;
  suggestions: Suggestion[];
  page?: PageLooks;
  early?: boolean;
}

export interface Talked {
  intent: string;
  parts: Part[];
}

export function changesState(intent: string): boolean {
  return ["pause", "resume", "on", "off", "use", "not_useful"].includes(intent);
}

export function settledSays(title: string, action: "use" | "not_useful"): string {
  return action === "use" ? `Done: ${title}` : `Closed as not useful: ${title}`;
}

export function settled(held: readonly Part[], at: number, parts: Part[]): Part[] {
  return held.flatMap((part, index) => (index === at ? parts : [part]));
}

export function onlyAQuestion(text: string): boolean {
  return (text.startsWith("@") && !FOR_AGENT.test(text)) || text.length > LONGEST;
}

export function toldToAgent(text: string, turns: readonly ChatTurn[]): boolean {
  if (text.length > LONGEST) return false;
  if (FOR_AGENT.test(text)) return true;
  return !text.startsWith("@") && turns[turns.length - 1]?.talk?.intent === "ask";
}

export function previousOf(turns: readonly ChatTurn[]) {
  const last = [...turns].reverse().find((turn) => turn.answer);
  if (!last?.answer) return null;
  return {
    question: last.answer.question || last.question,
    answer: last.answer.answer,
    answer_id: last.answerId ?? null,
    documents: pagesOf(last.answer),
  };
}

export function recentOf(turns: readonly ChatTurn[]) {
  return turns.slice(-RECENT).map((turn) => ({
    said: turn.question,
    replied: (turn.talk ? turn.talk.parts.map(partSays).filter(Boolean).join(". ") : (turn.answer?.answer ?? "")).slice(0, REPLIED),
    asked: turn.talk?.intent === "ask",
  }));
}

function partSays(part: Part): string {
  if (part.type === "text") return part.text;
  if (part.type === "done") return part.says ?? part.title;
  if (part.type === "action" && isList(part)) return listSays(fromPart(part));
  if (part.type === "action") return `Card, not confirmed: ${part.title}`;
  return part.type === "choices" ? part.options.map((option) => option.label).join(" / ") : "";
}
