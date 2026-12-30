import { API_BASE, ApiError, requestHeaders, signalApiAuthRequired } from "../api/client";
import { framesOf } from "./earlyModel";
import type { Reply } from "./talkModel";

export async function streamed(body: string, onStep: (says: string, n: number) => void, signal: AbortSignal): Promise<Reply> {
  const response = await fetch(`${API_BASE}/agent/talk/stream`, { method: "POST", headers: requestHeaders(), body, signal });
  if (response.status === 401) signalApiAuthRequired();
  if (!response.ok || !response.body) throw new ApiError("That did not work. Say it again.", response.status);
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let held = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) throw new Error("That did not work. Say it again.");
    const { rest, events } = framesOf(held + decoder.decode(value, { stream: true }));
    held = rest;
    for (const event of events) {
      if (event.type === "step") onStep(String(event.says), Number(event.n));
      if (event.type === "reply") return event.reply as Reply;
      if (event.type === "error") throw new ApiError(String(event.detail), Number(event.status), String(event.code));
    }
  }
}
