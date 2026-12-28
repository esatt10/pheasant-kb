import { request } from "../api/client";

export interface FindingPage {
  source: string;
  path: string;
  quote?: string | null;
}

export type FindingState = "proposed" | "shared" | "needs_a_look" | "expired" | "rejected";

export interface Finding {
  id: string;
  state: FindingState;
  state_reason: string | null;
  version: number;
  kind: string;
  text: string;
  reason: string | null;
  evidence: FindingPage[];
  written_by: string | null;
  agent: string | null;
  session: string | null;
  times_left: number;
  created_at: string;
  decided_by: string | null;
  decided_at: string | null;
}

export interface FindingListing {
  findings: Finding[];
  count: number;
  can_review: boolean;
}

export interface BriefItem {
  id: string;
  type: string;
  text: string;
  why: string | null;
  cites: FindingPage[];
}

export interface Brief {
  sections: { title: string; items: BriefItem[] }[];
  items: number;
  left_out: number;
  reason: string | null;
  note: string | null;
  text: string;
  ms: number;
}

export interface AgentJob {
  job: string;
  task: string;
  agent: string;
  created_at: string;
  closed_at: string | null;
  closed_reason: string | null;
  parts: number;
  done: number;
}

export interface AgentJobDetail {
  job: string;
  state: "open" | "closed";
  parts: { part: number; title: string; state: string; agent: string | null; result: string | null }[];
  findings: Finding[];
}

const post = <T,>(url: string, body: object) => request<T>(url, { method: "POST", body: JSON.stringify(body) });

export const findingsApi = {
  list: (state: FindingState) => request<FindingListing>(`/artifacts/findings?state=${state}&limit=200`),
  review: (id: string, body: { action: "confirm" | "reject"; version: number; reason?: string; text?: string }) =>
    post<Finding>(`/artifacts/records/${encodeURIComponent(id)}/review`, body),
  flag: (id: string, reason: string) => post<Finding>(`/artifacts/findings/${encodeURIComponent(id)}/flag`, { reason }),
  brief: (task: string) => post<Brief>("/briefs", { task }),
  jobs: () => request<{ jobs: AgentJob[] }>("/agent-jobs"),
  job: (id: string) => request<AgentJobDetail>(`/agent-jobs/${encodeURIComponent(id)}`),
  closeJob: (id: string) => post<AgentJobDetail>(`/agent-jobs/${encodeURIComponent(id)}/close`, {}),
};
