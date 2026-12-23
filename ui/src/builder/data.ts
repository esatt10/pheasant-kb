import { request } from "../api/client";
import type { InventoryListingPage } from "../api/types";
import { fromExpression, fromRules, setFiles, toExpression, toRules, type Doc, type Links, type Point, type Rule } from "./model";

const unbound = { "x-pheasant-knowledge-base": "" };
const PAGE = 500;
const LAYOUT_VERSION = 3;
const LAYOUT_KEY = "pheasant:layout-version";

export interface SavedModel {
  id: string;
  revision: number;
  expression: Record<string, unknown>;
}

export interface Member {
  id: string;
  origin: string;
  source: string;
  path: string;
}

function post<T>(path: string, body: unknown, knowledgeBase = ""): Promise<T> {
  return request<T>(path, { method: "POST", headers: { "x-pheasant-knowledge-base": knowledgeBase }, body: JSON.stringify(body) });
}

export async function loadDocuments(kb: string): Promise<Doc[]> {
  const page = (offset: number) =>
    request<InventoryListingPage>(`/documents?limit=${PAGE}&offset=${offset}`, { headers: { "x-pheasant-knowledge-base": kb } });
  const first = await page(0);
  const rows = [...(first.documents ?? [])];
  const offsets: number[] = [];
  if (first.pagination.has_more) for (let at = rows.length; rows.length && at < first.total; at += rows.length) offsets.push(at);
  for (let i = 0; i < offsets.length; i += 4) {
    const pages = await Promise.all(offsets.slice(i, i + 4).map(page));
    for (const next of pages) rows.push(...(next.documents ?? []));
  }
  const seen = new Map(rows.map((row) => [`${row.id}\n${row.source}\n${row.path}`, row]));
  return [...seen.values()].map(({ id, source, path, size_bytes }) => ({ id, source, path, ...(size_bytes != null ? { size: size_bytes } : {}) }));
}

export function loadModels(): Promise<{ models: SavedModel[]; shared: boolean }> {
  return request("/builder/models", { headers: unbound });
}

export async function resolveModel(id: string): Promise<Member[]> {
  const found = await request<{ documents: Record<string, Member[]> }>(`/scopes/${encodeURIComponent(id)}/explain`, { headers: unbound });
  return found.documents[id] ?? [];
}

export function removeModel(id: string, revision: number): Promise<unknown> {
  return request(`/builder/models/${encodeURIComponent(id)}?expected=${revision}`, { method: "DELETE", headers: unbound });
}

export async function saveModel(id: string, revision: number, links: Links, groups?: unknown): Promise<{ revision: number; files: number }> {
  const body = { changes: { [id]: toExpression(links, groups) }, expected: { [id]: revision }, idempotency_key: crypto.randomUUID() };
  const plan = await post<{ plan_id: string; token: string; documents: Record<string, Member[]> }>("/scope-plans", body);
  const files = plan.documents[id]?.length ?? 0;
  if (!files) throw new Error("Those picks hold no files right now, so there is nothing to save.");
  const saved = await post<{ revisions: Record<string, number> }>(`/scope-plans/${plan.plan_id}/apply`, { ...body, preview_token: plan.token });
  return { revision: saved.revisions[id], files };
}

export interface MeaningHit {
  source: string;
  path: string;
  snippet: string;
}

export async function searchMeaning(kb: string, query: string): Promise<MeaningHit[]> {
  const found = await post<{ results: Record<string, unknown>[] }>(
    "/search",
    { query, mode: "vector", max_results: 50, live: "exclude" },
    kb,
  );
  const hits = new Map<string, MeaningHit>();
  for (const row of found.results ?? []) {
    const from = (row.provenance ?? {}) as Record<string, unknown>;
    const source = String(row.source_id ?? from.source_id ?? "");
    const path = String(row.relative_path ?? from.relative_path ?? "");
    const key = `${source}\n${path}`;
    if (source && path && !hits.has(key))
      hits.set(key, { source, path, snippet: String(row.summary ?? "").replace(/\s+/g, " ").trim().slice(0, 180) });
  }
  return [...hits.values()];
}

interface StoredLayout {
  positions?: Record<string, Point>;
  name?: string;
  files?: Member[];
  explicit?: Member[] | null;
  rules?: Rule[];
}

export interface Draft {
  revision: number;
  positions: Record<string, Point>;
  name: string;
  links: Links;
}

function storedLinks(layout: StoredLayout): Links {
  const add = (links: Links, files: Member[]) => {
    const next = { ...links };
    for (const file of files) next[file.origin] = setFiles(next[file.origin] ?? {}, [file], true);
    return next;
  };
  const ruled = fromRules(layout.rules ?? []);
  return ruled ? add(ruled, layout.explicit ?? layout.files ?? []) : add({}, layout.files ?? []);
}

export async function loadDraft(): Promise<Draft> {
  const found = await post<{ revision: number; layout?: StoredLayout | null }>("/builder/canvas", { kind: "catalog", kb: "catalog" });
  const layout = found.layout ?? {};
  const { [LAYOUT_KEY]: version, ...positions } = layout.positions ?? {};
  return { revision: found.revision, positions: version?.x === LAYOUT_VERSION ? positions : {}, name: layout.name ?? "", links: storedLinks(layout) };
}

export async function saveDraft(draft: Omit<Draft, "revision">, revision: number): Promise<number> {
  const layout = {
    positions: { ...draft.positions, [LAYOUT_KEY]: { x: LAYOUT_VERSION, y: 0 } },
    name: draft.name.slice(0, 128),
    files: [],
    explicit: [],
    rules: toRules(draft.links),
  };
  return (await post<{ revision: number }>("/builder/canvas", { kind: "catalog", kb: "catalog", layout, expected: revision })).revision;
}

export { fromExpression };
