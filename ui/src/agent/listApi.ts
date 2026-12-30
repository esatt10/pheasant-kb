import { request } from "../api/client";
import type { StepList } from "./listModel";

export interface Undone extends StepList {
  undone?: { n: number; title: string }[];
  not_undone?: { n: number; title: string; why: string }[];
}

export type Change =
  | { do: "press"; steps?: number[]; approval?: string | null }
  | { do: "decline" | "stop" | "undo" }
  | { do: "go_on"; steps?: number[]; skip?: number[] }
  | { do: "fix"; step: number; values: Record<string, unknown> };

const one = (id: string) => `/agent/lists/${encodeURIComponent(id)}`;

export const listsApi = {
  read: (id: string) => request<StepList>(one(id)),
  change: (id: string, body: Change) => request<Undone>(one(id), { method: "POST", body: JSON.stringify(body) }),
};
