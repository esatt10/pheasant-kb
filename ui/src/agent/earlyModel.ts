import type { Reply } from "./talkModel";

export const early = {
  on: false,
  seen: (reply: Reply): Reply => {
    early.on = Boolean(reply.early);
    return reply;
  },
};

export interface Frames {
  rest: string;
  events: Record<string, unknown>[];
}

export function framesOf(buffer: string): Frames {
  const parts = buffer.split("\n\n");
  const rest = parts.pop() ?? "";
  const lines = parts.map((part) => part.split("\n").find((line) => line.startsWith("data:")));
  return { rest, events: lines.flatMap((line) => (line ? [JSON.parse(line.slice(5).trim())] : [])) };
}
