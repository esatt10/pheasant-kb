import { request } from "../api/client";
import type { Proposal, ProposalStatus } from "./model";

export interface ProposalListing {
  candidates: Proposal[];
  counts: Partial<Record<ProposalStatus, number>>;
  learning: boolean;
  can_review: boolean;
}

export interface ProposalEvidence {
  interactions: { id: string; query_text: string | null; started_at: string; result_count: number | null }[];
  named: number;
  found: number;
}

const one = (id: string) => `/artifacts/candidates/${encodeURIComponent(id)}`;

export const proposalsApi = {
  list: (status: ProposalStatus) => request<ProposalListing>(`/artifacts/candidates?status=${status}&limit=200`),
  evidence: (id: string) => request<ProposalEvidence>(`${one(id)}/evidence`),
  accept: (id: string) => request<{ record_id: string }>(`${one(id)}/promote`, { method: "POST" }),
  reject: (id: string) => request<{ rejected: boolean }>(`${one(id)}/reject`, { method: "POST" }),
};
