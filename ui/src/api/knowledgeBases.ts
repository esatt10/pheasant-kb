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
  /** `configured` (the region's own), `short` (expires), `long`, `composed`, or `task`. */
  kind: "configured" | "short" | "long" | "composed" | "task";
  /** `active`, `archived` (read-only) or `purge_scheduled` (removal pending). */
  lifecycle: "active" | "archived" | "purge_scheduled" | "purged";
  visibility: "everyone" | "owner" | "members";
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
  composition_mode?: "owned" | "reference";
  lifetime_mode?: "managed" | "saved" | "leased";
  scope_revision?: number | null;
  lease_expires_at?: string | null;
  origins?: string[];
  read_only?: boolean;
  activity?: { requests_7d: number; last_request_at: string | null };
  /** Admin overview only (`services/kb_storage.py`): what holding it costs. */
  storage?: KnowledgeBaseStorage;
}

export interface KnowledgeBaseStorage {
  chunks: number;
  vector_bytes: { disk: number; resident: number; dimensions: number | null };
  /** Content tables shared out by chunk count: an estimate, never exact. */
  postgres_bytes: { estimate: number | null; basis: string };
  reused_embeddings_30d: number;
  limit_gb?: number;
  limit_used?: number;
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
    storage?: {
      chunks: number;
      vector_disk_bytes: number;
      vector_resident_bytes: number;
      postgres_content_bytes: number | null;
    };
  };
  knowledge_bases: KnowledgeBaseEntry[];
  expiring_soon: { id: string; expires_at: string }[];
  settings: {
    enabled: boolean;
    default_ttl_days: number;
    purge_grace_hours: number;
    max_pooled: number;
    pooled_limit_gb?: number;
  };
}

/** Local compositions that would stop working if a knowledge base is removed. */
export interface KnowledgeBaseRemovalImpact {
  knowledge_base: string;
  has_dependents: boolean;
  dependents: { id: string; revision: number }[];
  /** A private composition owned by someone else also depends on this KB. */
  other_dependents: boolean;
}

export interface NewKnowledgeBase {
  name: string;
  description?: string;
  /** Days until it is archived: omitted takes the region's default, 0 never. */
  ttl_days?: number | null;
  visibility?: "everyone" | "owner" | "members";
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
  update: (id: string, body: { description?: string; ttl_days?: number; pinned?: boolean; visibility?: "everyone" | "owner" | "members" }) =>
    request<KnowledgeBaseEntry>(path(id), { method: "PATCH", ...json(body) }),
  archive: (id: string) => request<KnowledgeBaseEntry>(`${path(id)}/archive`, { method: "POST", ...unbound }),
  restore: (id: string) => request<KnowledgeBaseEntry>(`${path(id)}/restore`, { method: "POST", ...unbound }),
  removalImpact: (id: string) => request<KnowledgeBaseRemovalImpact>(`${path(id)}/removal-impact`, unbound),
  remove: (id: string, acknowledgeDependents = false) =>
    request<KnowledgeBaseEntry>(`${path(id)}${acknowledgeDependents ? "?acknowledge_dependents=true" : ""}`, { method: "DELETE", ...unbound }),
  cancelRemoval: (id: string) =>
    request<KnowledgeBaseEntry>(`${path(id)}/cancel-removal`, { method: "POST", ...unbound }),
  /** Skip the grace period (Admins only). `confirm` must be the knowledge base's id. */
  removeNow: (id: string, confirm: string, acknowledgeDependents = false) =>
    request<RemovedNow>(`${path(id)}/remove-now`, { method: "POST", ...json({ confirm, acknowledge_dependents: acknowledgeDependents }) }),
  /** Who can open each knowledge base, and (Admin) what each person can open. */
  access: () => request<KnowledgeBaseAccess>("/knowledge-bases/access", unbound),
  /** Visibility, owner and members in one change, all applied or none. */
  setAccess: (id: string, body: AccessChange) =>
    request<KnowledgeBaseAccessEntry | { id: string; hidden_from_you: true }>(`${path(id)}/access`, {
      method: "PUT",
      ...json(body),
    }),
};

export type Visibility = "everyone" | "owner" | "members";

/** One knowledge base in the access map (`services/kb_access.py`). */
export interface KnowledgeBaseAccessEntry {
  id: string;
  name: string;
  kind: "configured" | "pooled";
  lifecycle?: string;
  visibility: Visibility;
  /** The visibility said as people would say it. */
  who_can_open: string;
  owner: string | null;
  members: { member: string; display_name: string; kind: "person" | "group" }[];
  can_change: boolean;
  /** Where a knowledge base this map cannot change is changed instead. */
  change_with: string | null;
  /** Settings that lock out more people than they likely meant to. */
  warnings: string[];
}

export interface KnowledgeBaseAccess {
  knowledge_bases: KnowledgeBaseAccessEntry[];
  /** Admin only: each person or group and what they can open. */
  people:
    | {
        person: string;
        kind: "person" | "group";
        region_role: string | null;
        knowledge_bases: string[];
        needs_region_access: boolean;
      }[]
    | null;
  visibilities: { value: Visibility; who_can_open: string }[];
  warnings: number;
}

export interface AccessChange {
  visibility?: Visibility;
  owner?: string;
  add_members?: string[];
  remove_members?: string[];
}

export interface RemovedNow {
  id: string;
  name: string;
  lifecycle: "purged" | "purge_scheduled";
  removed_sources: string[];
  finished: boolean;
}

export { expiresIn } from "../util/expiresIn";
