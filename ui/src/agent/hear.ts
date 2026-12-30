import { ApiError, request } from "../api/client";
import { localZone } from "../schedules/model";
import type { ChatTurn, Told } from "../state/session";
import type { AgentScope } from "./aim";
import { streamed } from "./early";
import { early } from "./earlyModel";
import { previousOf, recentOf, type Reply, type Talked } from "./talkModel";

const PATIENCE = 75_000;

export async function hearReply(
  text: string,
  turns: readonly ChatTurn[],
  sources: readonly string[],
  conversation: string,
  scope: AgentScope,
  signal?: AbortSignal,
  told: Told = {},
  onStep?: (says: string, n: number) => void,
): Promise<Talked | null> {
  const patience = new AbortController();
  const stop = () => patience.abort();
  const timer = setTimeout(stop, PATIENCE);
  signal?.addEventListener("abort", stop);
  try {
    const body = JSON.stringify({
      text,
      scope,
      tz: localZone(),
      answer: false,
      conversation_id: conversation,
      previous: previousOf(turns),
      recent: recentOf(turns),
      sources: sources.length ? sources : undefined,
      page: told.page,
      steps: told.steps,
      set: told.set,
    });
    if (onStep && early.on && !told.steps && !told.set) return early.seen(await streamed(body, onStep, patience.signal));
    return early.seen(await request<Reply>("/agent/talk", { method: "POST", signal: patience.signal, body }));
  } catch (failure) {
    const exact = Boolean(told.steps || told.set);
    const refused = failure instanceof ApiError && failure.status >= 400 && failure.status < 500;
    if (refused && (exact || failure.code === "PAGE_ITEM_NOT_FOUND" || ![404, 422, 429].includes(failure.status))) {
      return { intent: "problem", parts: [{ type: "text", text: failure.message, tone: "problem" }] };
    }
    if (exact) throw failure;
    return null;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", stop);
  }
}

export async function hear(
  text: string,
  turns: readonly ChatTurn[],
  sources: readonly string[],
  conversation: string,
): Promise<Talked | null> {
  const reply = await hearReply(text, turns, sources, conversation, "knowledge_base");
  return reply && reply.intent !== "question" ? { intent: reply.intent, parts: reply.parts } : null;
}
