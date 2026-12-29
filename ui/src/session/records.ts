import { request } from "../api/client";
import type { AgentAction, AgentCosts, SessionRecord, SessionStep, SessionSummary } from "./recordsModel";

const one = (id: string) => `/agent/sessions/${encodeURIComponent(id)}`;

export const sessionsApi = {
  list: (everyone: boolean, before?: string) =>
    request<{ sessions: SessionSummary[]; next: string | null }>(
      `/agent/sessions?everyone=${everyone}${before ? `&before=${encodeURIComponent(before)}` : ""}`,
    ),
  costs: (by: string, everyone: boolean) => request<AgentCosts>(`/agent/costs?by=${by}&everyone=${everyone}`),
  actions: () => request<{ levels: { level: number; says: string }[]; actions: AgentAction[] }>("/agent/actions"),
  read: (id: string) => request<SessionRecord>(one(id)),
  open: (id: string, reason: string) =>
    request<SessionRecord>(`${one(id)}/open`, { method: "POST", body: JSON.stringify({ reason }) }),
  forget: (id: string) => request<{ deleted: number; kept: string }>(`${one(id)}/words`, { method: "DELETE" }),
  step: (id: string) => request<SessionStep>(`/agent/steps/${encodeURIComponent(id)}`),
  undo: (id: string) => request<{ says: string }>(`/agent/steps/${encodeURIComponent(id)}/undo`, { method: "POST" }),
  exportPath: (format: string, everyone: boolean) => `/agent/sessions/export?format=${format}&everyone=${everyone}`,
};
