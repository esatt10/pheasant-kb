import { ApiError, request } from "../api/client";
import { mightBeTask, localZone } from "../schedules/model";
import type { ChatTurn } from "../state/session";
import { previousOf, type Reply, type Talked } from "./talkModel";

const PATIENCE = 4_000;
const PLANNING = 25_000;

export async function hear(
  text: string,
  turns: readonly ChatTurn[],
  sources: readonly string[],
  conversation: string,
): Promise<Talked | null> {
  const patience = new AbortController();
  const timer = setTimeout(() => patience.abort(), mightBeTask(text) ? PLANNING : PATIENCE);
  try {
    const reply = await request<Reply>("/agent/talk", {
      method: "POST",
      signal: patience.signal,
      body: JSON.stringify({
        text,
        tz: localZone(),
        answer: false,
        conversation_id: conversation,
        previous: previousOf(turns),
        sources: sources.length ? sources : undefined,
      }),
    });
    return reply.intent === "question" ? null : { intent: reply.intent, parts: reply.parts };
  } catch (failure) {
    if (failure instanceof ApiError && failure.status >= 400 && failure.status < 500 && ![404, 422, 429].includes(failure.status)) {
      return { intent: "problem", parts: [{ type: "text", text: failure.message, tone: "problem" }] };
    }
    return null;
  } finally {
    clearTimeout(timer);
  }
}
