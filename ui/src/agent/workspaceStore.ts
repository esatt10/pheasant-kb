import { useSyncExternalStore } from "react";
import { api, collectAnswer, inBase } from "../api/client";
import { PERSON_CHANGED_EVENT } from "../api/person";
import type { FoundPassages, WorkflowStep } from "../api/types";
import { newAnswerId } from "../chat/pendingAnswer";
import { historyFor, type ChatTurn, type Told } from "../state/session";
import { hearReply } from "./hear";
import { onlyAQuestion, settled, type Part } from "./talkModel";
import type { RequestFields } from "../session/settingsModel";
import { KEPT_TURNS, keep, unfinished, type Conversation } from "./workspaceModel";

const KEY = "pheasant.agent.v1";
const EVERY = ["*"];
let given: Partial<RequestFields> = {};
let keyed: string | null = null;

export interface AgentState extends Conversation {
  busy: string | null;
  steps: WorkflowStep[];
  planned: string[];
  preview: string;
  found: FoundPassages | null;
}

function fresh(): Conversation {
  return { id: crypto.randomUUID?.() ?? newAnswerId(), turns: [], draft: "", routing: null };
}

function stored(): Conversation {
  try {
    return keep(JSON.parse(sessionStorage.getItem(KEY) ?? "null")) ?? fresh();
  } catch {
    return fresh();
  }
}

let state: AgentState = { ...stored(), busy: null, steps: [], planned: [], preview: "", found: null };
let running: AbortController | null = null;
const watching = new Set<() => void>();

function set(change: Partial<AgentState>): void {
  const kept = change.turns || change.draft !== undefined || change.id || change.routing !== undefined;
  state = { ...state, ...change };
  if (kept) {
    try {
      const { id, turns, draft, routing } = state;
      sessionStorage.setItem(KEY, JSON.stringify({ id, turns: turns.slice(-KEPT_TURNS), draft, routing }));
    } catch {
    }
  }
  watching.forEach((tell) => tell());
}

if (typeof window !== "undefined") {
  window.addEventListener(PERSON_CHANGED_EVENT, () => set({ ...fresh(), busy: null, steps: [], planned: [], preview: "", found: null }));
}

export function useAgent(): AgentState {
  return useSyncExternalStore(
    (tell) => {
      watching.add(tell);
      return () => watching.delete(tell);
    },
    () => state,
  );
}

function change(id: string, turn: Partial<ChatTurn>): void {
  set({ turns: state.turns.map((one) => (one.id === id ? { ...one, ...turn } : one)) });
}

async function run(id: string, work: (signal: AbortSignal) => Promise<Partial<ChatTurn>>): Promise<void> {
  const mine = new AbortController();
  running = mine;
  set({ busy: id, steps: [], planned: [], preview: "", found: null });
  let done: Partial<ChatTurn>;
  try {
    done = await work(mine.signal);
  } catch (failure) {
    done = { error: (failure as Error).message || "That did not work. Say it again." };
  }
  if (running !== mine) return;
  running = null;
  set({ busy: null, steps: [], planned: [], preview: "", found: null });
  change(id, done);
}

export const agent = {
  draft: (draft: string) => set({ draft }),
  route: (routing: Conversation["routing"]) => set({ routing }),
  carry: (fields: Partial<RequestFields>, session: string | null) => {
    given = fields;
    keyed = session;
  },
  settle: (id: string, at: number, parts: Part[]) => {
    const turn = state.turns.find((one) => one.id === id);
    if (turn?.talk) change(id, { talk: { ...turn.talk, parts: settled(turn.talk.parts, at, parts) } });
  },
  stop: () => {
    if (!state.busy) return;
    const id = state.busy;
    running?.abort();
    running = null;
    set({ busy: null, steps: [], planned: [], preview: "", found: null });
    change(id, { error: "Stopped." });
  },
  clear: () => {
    agent.stop();
    set(fresh());
  },
  resume: () => {
    const last = state.turns[state.turns.length - 1];
    if (state.busy || !unfinished(last)) return;
    if (!last.answerId) return change(last.id, { error: "This was not finished. Say it again." });
    const answerId = last.answerId;
    void run(last.id, async (signal) => ({
      answer: await inBase("", () => collectAnswer(answerId, { signal, onStep: (step) => set({ steps: [...state.steps, step] }) })),
    }));
  },
  say: (text: string, told: Told = {}, about?: string) => {
    const said = text.trim();
    if (!said || state.busy) return;
    const before = state.turns;
    const id = `${Date.now()}-${before.length}`;
    const answerId = newAnswerId();
    set({ draft: "", turns: [...before, { id, question: said, answerId, about, told }] });
    void run(id, async (signal) => {
      let question = said;
      let knowledgeBase = told.only;
      let asked: Partial<RequestFields> = {};
      let narrowed: ChatTurn["narrowed"];
      if (told.steps || told.set || (!told.straight && !onlyAQuestion(said))) {
        const reply = await inBase("", () => hearReply(said, before, [], state.id, "workspace", signal, told, (says, n) => set({ planned: [...state.planned.slice(0, n - 1), says] })));
        const part = reply?.parts.find((one) => one.type === "question");
        if (reply && reply.intent !== "question") return { talk: reply };
        if (part?.type === "question") {
          question = part.question;
          knowledgeBase = part.knowledge_base;
          asked = (part.with ?? {}) as Partial<RequestFields>;
          if (part.looked_in?.length && part.wider) narrowed = { names: part.looked_in, wider: part.wider };
        }
      }
      knowledgeBase ??= told.page?.knowledge_base;
      if (signal.aborted) throw new Error("Stopped.");
      const answer = await inBase(knowledgeBase ?? "", () =>
        api.chatStream(
          {
            ...given,
            ...asked,
            question,
            session_id: keyed,
            model_routing: state.routing ?? null,
            knowledge_bases: knowledgeBase ? null : (asked.knowledge_bases ?? given.knowledge_bases ?? EVERY),
            composition_v1: true,
            conversation_id: state.id,
            history: historyFor({ turns: before, contextFrom: 0 }),
            answer_id: answerId,
          },
          (step) => set({ steps: [...state.steps, step] }),
          signal,
          undefined,
          (delta) => set({ preview: state.preview + delta }),
          (found) => set({ found }),
        ),
      );
      return { answer, narrowed };
    });
  },
};
