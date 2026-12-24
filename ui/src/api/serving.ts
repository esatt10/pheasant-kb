import type { LeftOut, NextStep } from "../packs/words";
import { request } from "./client";

export type ServeMode = "passages" | "answers";

export interface ServeChoice {
  source: string;
  type: string;
  part: string | null;
  allowed: boolean;
  waiting: boolean;
  code?: string;
  reason?: string;
  owner?: string;
}

export interface ServePreview {
  knowledge_base: string;
  name: string;
  sources: ServeChoice[];
  left_out: LeftOut[];
  limits: { per_minute: number; share: number };
  answers_available: boolean;
  stops_with_this_computer: boolean;
  you_can_confirm: boolean;
}

export interface GrantOptions {
  sources?: string[];
  mode?: ServeMode;
  per_minute?: number;
  share?: number;
  ends_at?: string;
  person?: string;
  keep_words?: boolean;
}

export interface Grant {
  grant: string;
  knowledge_base: string;
  name: string;
  status: "draft" | "invited" | "expired" | "accepted" | "active" | "paused" | "ended";
  why?: string;
  who: { kind: "company" | "colleague"; name: string | null; tenant: string | null; accepted_by: string | null; confirmed_by: string | null };
  mode: ServeMode;
  limits: { per_minute: number; share: number };
  ends_at: string | null;
  sources: string[];
  not_served_now: string[];
  parts: { knowledge_base: string; sources: string[]; limit: number; passages: number; near: boolean }[];
  asked: { questions: number; passages: number; last_at: string | null };
  next: NextStep | null;
  invitation?: string;
  invitation_expires?: string;
}

export interface Invitation {
  name: string;
  from: { name: string; tenant: string | null };
  mode: ServeMode;
  limits: { per_minute: number; passages: string };
  ends_at: string | null;
  expires_at: string;
  you_can_accept: boolean;
  next: NextStep;
}

export interface PartRequest {
  source: string;
  knowledge_base: string;
  status: string;
  requested_by: string | null;
  grant: string;
  company: string;
  mode: ServeMode;
  ends_at: string | null;
}

const unbound = { headers: { "x-pheasant-knowledge-base": "" } };
const send = (method: string, body?: unknown) => ({ method, ...unbound, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
const base = (kb: string) => `/knowledge-bases/${encodeURIComponent(kb)}/grants`;

export const serving = {
  preview: (kb: string) => request<ServePreview>(base(kb), send("POST", { preview: true })),
  grants: (kb: string) => request<{ grants: Grant[] }>(base(kb), unbound),
  serve: (kb: string, options: GrantOptions) => request<Grant>(base(kb), send("POST", options)),
  confirm: (kb: string, grant: string) => request<Grant>(`${base(kb)}/${encodeURIComponent(grant)}/confirm`, send("POST")),
  change: (kb: string, grant: string, options: GrantOptions) => request<Grant>(`${base(kb)}/${encodeURIComponent(grant)}`, send("PATCH", options)),
  end: (kb: string, grant: string) => request<Grant>(`${base(kb)}/${encodeURIComponent(grant)}`, send("DELETE")),
  inspect: (invitation: string) => request<Invitation>("/knowledge-bases/grants/inspect", send("POST", { invitation })),
  accept: (invitation: string, name?: string) => request<{ id: string }>("/knowledge-bases/grants/accept", send("POST", { invitation, name })),
  requests: () => request<{ to_decide: PartRequest[]; asked: PartRequest[] }>("/knowledge-bases/grants/requests", unbound),
  decide: (grant: string, source: string, agree: boolean) => request<unknown>("/knowledge-bases/grants/requests", send("POST", { grant, source, agree })),
  settings: (kb: string, change: { in_workspace_search?: boolean; keep_words?: boolean }) =>
    request<unknown>(`/knowledge-bases/${encodeURIComponent(kb)}/served`, send("PATCH", change)),
  leave: (kb: string) => request<unknown>(`/knowledge-bases/${encodeURIComponent(kb)}/served`, send("DELETE")),
};
