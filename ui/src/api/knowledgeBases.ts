import { request } from "./client";

/**
 * Knowledge bases that share this region (`services/knowledge_bases.py`): the
 * one the region was configured with, and any created in its pool since.
 * Kept out of `types.ts` and `client.ts` so the switcher and the Admin tab
 * read one small module.
 */
export interface KnowledgeBaseEntry {
  id: string;
  name: string;
  description: string | null;
  /** `configured` (the region's own), `short` (expires) or `long`. */
  kind: "configured" | "short" | "long";
  /** `active`, `archived` (read-only) or `purge_scheduled` (removal pending). */
  lifecycle: "active" | "archived" | "purge_scheduled" | "purged";
  visibility: "everyone" | "owner";
  owner: string | null;
  expires_at: string | null;
  purge_after: string | null;
  pinned: boolean;
  source_count: number;
  documents: number;
  bytes: number;
  status: string;
  last_indexed_at: string | null;
  created_at: string | null;
  copied_from: string | null;
  activity?: { requests_7d: number; last_request_at: string | null };
}

export interface KnowledgeBaseList {
  knowledge_bases: KnowledgeBaseEntry[];
  configured: string;
}

export interface KnowledgeBaseOverview {
  configured: string;
  totals: {
    knowledge_bases: number;
    pooled: number;
    short_lived: number;
    archived: number;
    documents: number;
    bytes: number;
  };
  knowledge_bases: KnowledgeBaseEntry[];
  expiring_soon: { id: string; expires_at: string }[];
  settings: {
    enabled: boolean;
    default_ttl_days: number;
    purge_grace_hours: number;
    max_pooled: number;
  };
}

export interface NewKnowledgeBase {
  name: string;
  description?: string;
  /** Days until it is archived: omitted takes the region's default, 0 never. */
  ttl_days?: number | null;
  visibility?: "everyone" | "owner";
  template?: "empty" | "copy";
  copy_from?: string;
  /** Anything the Add box takes: a folder, a URL, a repository. */
  sources?: string[];
}

// Lists are asked of the region itself (an empty header binds nothing), so a
// knowledge base this browser had selected cannot hide the others.
const unbound = { headers: { "x-pheasant-knowledge-base": "" } };
const json = (body: unknown) => ({ ...unbound, body: JSON.stringify(body) });
const path = (id: string) => `/knowledge-bases/${encodeURIComponent(id)}`;

export const knowledgeBases = {
  list: () => request<KnowledgeBaseList>("/knowledge-bases", unbound),
  overview: () => request<KnowledgeBaseOverview>("/knowledge-bases/overview", unbound),
  create: (body: NewKnowledgeBase) =>
    request<KnowledgeBaseEntry>("/knowledge-bases", { method: "POST", ...json(body) }),
  update: (id: string, body: { description?: string; ttl_days?: number; pinned?: boolean }) =>
    request<KnowledgeBaseEntry>(path(id), { method: "PATCH", ...json(body) }),
  archive: (id: string) => request<KnowledgeBaseEntry>(`${path(id)}/archive`, { method: "POST", ...unbound }),
  restore: (id: string) => request<KnowledgeBaseEntry>(`${path(id)}/restore`, { method: "POST", ...unbound }),
  remove: (id: string) => request<KnowledgeBaseEntry>(path(id), { method: "DELETE", ...unbound }),
  cancelRemoval: (id: string) =>
    request<KnowledgeBaseEntry>(`${path(id)}/cancel-removal`, { method: "POST", ...unbound }),
};

export { expiresIn } from "../util/expiresIn";
