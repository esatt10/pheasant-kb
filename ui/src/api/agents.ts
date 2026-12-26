import { request, type SettingScope } from "./client";

export interface AgentEndpoints {
  card: string;
  jsonrpc: string;
  http_json: string;
}

export interface AgentPublication {
  knowledge_base: string;
  enabled: boolean;
  published: boolean;
  can_change: boolean;
  not_publishable: string | null;
  who_may_call: string;
  card_is_public: boolean;
  name: string;
  description: string;
  skills: { id: string; name: string; description: string; tags?: string[]; examples?: string[] }[];
  published_by: string | null;
  published_at: string | null;
  endpoints: AgentEndpoints;
  workspace_endpoints: AgentEndpoints;
  signed: boolean;
  last_7_days: {
    tasks: number;
    completed?: number;
    refused: number;
    p95_ms: number | null;
    cost_micros?: number | null;
  } | null;
}

export interface AgentCardState {
  status: "trusted" | "quarantined";
  name: string | null;
  card_url: string;
  findings: { check: string; detail: string }[];
  judged: boolean;
  signed: boolean;
  decided_by: string | null;
  checked_at: string;
  skills?: { name: string; description: string }[];
}

export interface AskedAgent {
  name: string;
  key: string;
  mode: "live" | "keep_cited" | "sync_selected";
  endpoint: string | null;
  connection: string | null;
  description: string | null;
  agent: AgentCardState | null;
  calls?: { calls_24h: number; outcomes_24h: Record<string, number>; mean_ms_24h: number | null };
}

export interface AgentQuestion {
  id: string;
  source: string;
  agent: string;
  kind: "input_required" | "auth_required";
  question: string;
  asked: string;
}

export interface AgentsPage {
  published: AgentPublication;
  agents: AskedAgent[];
  questions: AgentQuestion[];
}

export interface AgentTask {
  task_id: string;
  principal: string;
  client: string | null;
  binding: string;
  endpoint: string;
  state: string;
  question: string;
  tokens: number | null;
  duration_ms: number | null;
  cost_micros?: number | null;
  created_at: string;
}

function init(scope: SettingScope, method?: string, body?: object): RequestInit {
  return {
    ...(method ? { method } : {}),
    ...(scope ? { headers: { "x-pheasant-knowledge-base": scope.knowledgeBase ?? "" } } : {}),
    ...(body ? { body: JSON.stringify(body) } : {}),
  };
}

const named = (name: string) => `/agents/${encodeURIComponent(name)}`;

export const agents = {
  page: (scope?: SettingScope) => request<AgentsPage>("/agents", init(scope)),
  tasks: (scope?: SettingScope) =>
    request<{ tasks: AgentTask[]; total: number }>("/agents/tasks?limit=20", init(scope)),
  publish: (body: { name?: string; description?: string }, scope?: SettingScope) =>
    request<AgentPublication>("/agents/publication", init(scope, "PUT", body)),
  unpublish: (scope?: SettingScope) =>
    request<AgentPublication>("/agents/publication", init(scope, "DELETE")),
  add: (
    body: { name: string; address: string; mode: AskedAgent["mode"]; connection?: string | null },
    scope?: SettingScope,
  ) => request<AskedAgent>("/agents", init(scope, "POST", body)),
  remove: (name: string, scope?: SettingScope) =>
    request<Record<string, unknown>>(named(name), init(scope, "DELETE")),
  review: (name: string, decision: "approve" | "reject" | "recheck", scope?: SettingScope) =>
    request<AskedAgent>(`${named(name)}/review`, init(scope, "POST", { decision })),
  answer: (id: string, answer: string) =>
    request<{ answer: string; agent: string }>(`/agents/questions/${encodeURIComponent(id)}`, {
      method: "POST",
      body: JSON.stringify({ answer }),
    }),
};
