import { useSyncExternalStore } from "react";
import { api, onKnowledgeBaseChanged, request } from "../api/client";
import type { VisualResponse } from "../api/types";
import { newAnswerId } from "../chat/pendingAnswer";
import { localZone } from "../schedules/model";
import { historyOf, settled, type Part, type Reply, type Suggestion, type Turn } from "./talkModel";

interface Talk {
  turns: Turn[];
  suggestions: Suggestion[];
  conversation: string;
}

const fresh = (): Talk => ({ turns: [], suggestions: [], conversation: newAnswerId() });
let talk = fresh();
let running: AbortController | null = null;
const listeners = new Set<() => void>();

function set(next: Partial<Talk>): void {
  talk = { ...talk, ...next };
  listeners.forEach((listener) => listener());
}

function change(id: string, next: (turn: Turn) => Partial<Turn>): void {
  set({ turns: talk.turns.map((turn) => (turn.id === id ? { ...turn, ...next(turn) } : turn)) });
}

export function clearTalk(): void {
  running?.abort();
  running = null;
  set(fresh());
}

onKnowledgeBaseChanged(clearTalk);

export function useTalk(): Talk {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => talk,
  );
}

const send = (text: string) =>
  request<Reply>("/agent/talk", {
    method: "POST",
    body: JSON.stringify({ text, tz: localZone(), answer: false, conversation_id: talk.conversation }),
  });

export async function open(): Promise<void> {
  if (!talk.turns.length) await say("");
}

export async function say(text: string, asked = false): Promise<Reply | null> {
  const said = text.trim();
  if (talk.turns.some((turn) => turn.pending)) return null;
  const id = newAnswerId();
  set({ turns: [...talk.turns, { id, said: said || null, parts: [], pending: true }] });
  try {
    if (asked) {
      await answer(id, said);
      return null;
    }
    const reply = await send(said);
    if (!talk.turns.some((turn) => turn.id === id)) return null;
    set({ suggestions: reply.suggestions });
    if (reply.intent === "question") await answer(id, said);
    else change(id, () => ({ parts: reply.parts, pending: false }));
    return reply;
  } catch (failure) {
    change(id, () => ({ error: (failure as Error).message, pending: false }));
    return null;
  }
}

async function answer(id: string, question: string): Promise<void> {
  const controller = new AbortController();
  running = controller;
  const answerId = newAnswerId();
  const history = historyOf(talk.turns);
  change(id, () => ({ answerId, step: "plan" }));
  const done = await api.chatStream(
    { question, answer_id: answerId, conversation_id: talk.conversation, history },
    (step) => change(id, () => ({ step: step.name })),
    controller.signal,
    (found) => change(id, () => ({ answer: found, draft: undefined })),
    (delta) => change(id, (turn) => ({ draft: (turn.draft ?? "") + delta })),
  );
  change(id, () => ({ answer: done, draft: undefined, pending: false }));
  if (running === controller) running = null;
}

export function stop(): void {
  running?.abort();
  running = null;
  set({ turns: talk.turns.map((turn) => (turn.pending ? { ...turn, pending: false, draft: undefined, error: "Stopped." } : turn)) });
}

export function settle(id: string, at: number, parts: Part[]): void {
  change(id, (turn) => ({ parts: settled(turn, at, parts) }));
}

export function drew(id: string, drawn: VisualResponse): void {
  change(id, () => ({ drawn }));
}
