import type { ChatAnswer, HistoryTurn, VisualResponse } from "../api/types";
import type { Finding } from "../findings/api";
import type { Task, TaskCard, TaskRun } from "../schedules/api";
import type { PreparedItem } from "../watches/api";

export type Tone = "plain" | "note" | "problem";

export interface LogEntry {
  day: string;
  label: string;
  changes: number;
  examples: string[];
  why: string;
}

export type Part =
  | { type: "text"; text: string; tone: Tone }
  | { type: "facts"; title: string; rows: { label: string; value: string }[] }
  | { type: "item"; item: PreparedItem; code: string; usable: boolean }
  | { type: "log"; title: string; lines: LogEntry[] }
  | { type: "task"; task: Task }
  | { type: "card"; ask: string; card: TaskCard }
  | { type: "result"; task: Task; run: TaskRun }
  | { type: "finding"; finding: Finding; code: string; can_review: boolean }
  | { type: "answer"; answer: ChatAnswer }
  | { type: "question"; question: string }
  | { type: "choices"; options: Suggestion[] }
  | { type: "link"; label: string; to: string };

export interface Suggestion {
  label: string;
  say: string;
}

export interface Reply {
  knowledge_base: string;
  intent: string;
  parts: Part[];
  text: string;
  suggestions: Suggestion[];
}

export interface Turn {
  id: string;
  said: string | null;
  parts: Part[];
  pending: boolean;
  step?: string;
  draft?: string;
  answerId?: string;
  answer?: ChatAnswer;
  drawn?: VisualResponse;
  error?: string;
}

const REMEMBERED = 6;

export function historyOf(turns: readonly Turn[]): HistoryTurn[] {
  return turns
    .filter((turn) => turn.said && turn.answer?.answer)
    .slice(-REMEMBERED)
    .map((turn) => ({ question: turn.said!, answer: turn.answer!.answer }));
}

export function shownItems(turns: readonly Turn[]): Set<string> {
  return new Set(turns.flatMap((turn) => turn.parts.flatMap((part) => (part.type === "item" ? [part.item.id] : []))));
}

export function changesState(intent: string): boolean {
  return ["pause", "resume", "on", "off", "use", "not_useful"].includes(intent);
}

export function settledSays(title: string, action: "use" | "not_useful"): string {
  return action === "use" ? `Done: ${title}` : `Closed as not useful: ${title}`;
}

export function settled(turn: Turn, at: number, parts: Part[]): Part[] {
  return turn.parts.flatMap((part, index) => (index === at ? parts : [part]));
}
