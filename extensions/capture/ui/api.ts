import { request } from "@pheasant/ui/api/client";
import { agentQuery, queryString } from "./model";
import type { AgentFilters, AgentSearch, CaptureDetail, CaptureGuide, CaptureSummary, TrailEvent, TrailSession, TrailSettings } from "./types";

const enc = encodeURIComponent;

export const captureApi = {
  guide: () => request<CaptureGuide>("/capture-guide"),
  dropPages: (source: string, site?: string) =>
    request<{ pages: number }>("/browser-jobs/dismiss", {
      method: "POST",
      body: JSON.stringify({ source, site: site ?? null, drop_pages: true }),
    }),
  askAgain: (source: string) =>
    request<{ reopened: number }>("/browser-jobs/reopen", { method: "POST", body: JSON.stringify({ source }) }),
  captures: (query: string) =>
    request<{ captures: CaptureSummary[]; count: number }>(`/captures${query}`),
  capture: (id: string) => request<CaptureDetail>(`/captures/${enc(id)}`),
  setPrivate: (id: string, isPrivate: boolean) =>
    request<CaptureSummary>(`/captures/${enc(id)}`, { method: "PATCH", body: JSON.stringify({ private: isPrivate }) }),
  remove: (id: string) => request<unknown>(`/captures/${enc(id)}`, { method: "DELETE" }),
  trailSessions: (limit = 50) =>
    request<{ sessions: TrailSession[]; count: number }>(`/trail/sessions${queryString({ limit })}`),
  trail: (limit = 500) => request<{ events: TrailEvent[]; count: number }>(`/trail${queryString({ limit })}`),
  notWork: (eventId: string) =>
    request<TrailEvent>(`/trail/${enc(eventId)}/remove`, { method: "POST" }),
  forgetTrail: (filters: { site?: string; since?: string; until?: string; url?: string; all?: boolean }) =>
    request<unknown>(`/trail${queryString({ ...filters })}`, { method: "DELETE" }),
  trailSettings: () => request<TrailSettings>("/trail/settings"),
  putTrailSettings: (patch: Partial<TrailSettings>) =>
    request<TrailSettings>("/trail/settings", { method: "PUT", body: JSON.stringify(patch) }),
  agentSearches: (filters: AgentFilters) =>
    request<{ searches: AgentSearch[]; count: number }>(`/agent-searches${agentQuery(filters)}`),
  deleteAgentSearch: (eventId: string) =>
    request<{ deleted: number }>(`/agent-searches${queryString({ event_id: eventId })}`, { method: "DELETE" }),
  deleteAgentSearches: (filters: AgentFilters) =>
    request<{ deleted: number }>(`/agent-searches${queryString({ ...filters, limit: undefined })}`, { method: "DELETE" }),
};
