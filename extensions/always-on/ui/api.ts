import { request } from "@pheasant/ui/api/client";

export type Mode = "off" | "counting" | "running";

export interface AgentRules {
  enabled: boolean;
  schedules_enabled: boolean;
  mode: Mode;
  paused: boolean;
  ready_at: string | null;
  settings: Record<string, number | number[]>;
  changed: string[];
  trial: { jobs: number; in_digest: number; at_most_cost: number; model_calls: number; kinds: { kind: string; jobs: number; people: number; at_most_cost: number }[] } | null;
}

export interface Comparison {
  days: number;
  kinds: { kind: string; label: string; shown: number; shown_done: number; held_back: number; held_back_done: number; outcomes: Record<string, number> }[];
}

const send = <T,>(method: string, url: string, body: object) => request<T>(url, { method, body: JSON.stringify(body) });

export const agentApi = {
  rules: () => request<AgentRules>("/agent/settings"),
  change: (settings: Record<string, number | number[]>) => send<AgentRules>("PUT", "/agent/settings", { settings }),
  mode: (mode: Mode) => send<AgentRules>("PUT", "/agent/settings", { mode }),
  pauseAll: (paused: boolean) => send<{ paused: boolean }>("POST", "/agent/pause", { paused, everyone: true }),
  comparison: () => request<Comparison>("/agent/comparison"),
};
