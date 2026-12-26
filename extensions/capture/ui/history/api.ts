import { ApiError, apiBase, request, requestHeaders, saveDownload } from "@pheasant/ui/api/client";
import { queryString } from "../model";
import type { Filters } from "./model";
import type {
  Channel, Conversation, Entry, Import, Page, Patterns, Products, Removed, Session, Settings, Topic,
} from "./types";

const ROOT = "/ai-history";
const enc = encodeURIComponent;
const post = (body?: unknown) => ({ method: "POST", ...(body === undefined ? {} : { body: JSON.stringify(body) }) });

export interface Edit {
  action: "rename" | "join" | "split" | "move" | "confirm";
  revision: number;
  name?: string;
  into?: string;
  channel?: string;
  conversation?: string;
  groups?: string[];
  conversations?: string[];
  first?: number;
  last?: number;
}

export const historyApi = {
  products: () => request<Products>(ROOT),
  settings: (patch: Partial<Settings>) => request<Settings>(`${ROOT}/settings`, { method: "PUT", body: JSON.stringify(patch) }),
  timeline: (filters: Filters, cursor: string | null) =>
    request<Page<Entry>>(`${ROOT}/timeline${queryString({ ...filters, cursor, limit: 100 })}`),
  sessions: (filters: Filters) => request<Page<Session>>(`${ROOT}/sessions${queryString({ ...filters, limit: 200 })}`),
  channels: (filters: Filters = {}) => request<Page<Channel>>(`${ROOT}/channels${queryString({ ...filters, limit: 200 })}`),
  topics: (filters: Filters = {}) => request<Page<Topic>>(`${ROOT}/topics${queryString({ ...filters, limit: 200 })}`),
  conversation: (id: string, cursor: string | null) =>
    request<Conversation>(`${ROOT}/conversations/${enc(id)}${queryString({ cursor })}`),
  patterns: () => request<Patterns>(`${ROOT}/patterns`),
  edit: (kind: "channels" | "conversations" | "topics", id: string, body: Edit) =>
    request<{ id: string; name: string }>(`${ROOT}/${kind}/${enc(id)}`, { method: "PATCH", body: JSON.stringify(body) }),
  undo: (change: string) => request<unknown>(`${ROOT}/changes/${enc(change)}/undo`, post()),
  keepApart: (id: string) => request<unknown>(`${ROOT}/suggestions/dismiss`, post({ id })),
  mark: (turn: string, mark: "confirm" | "wrong" | "clear") => request<unknown>(`${ROOT}/turns/${enc(turn)}/mark`, post({ mark })),
  forget: (filters: Filters, preview: boolean, everything = false) =>
    request<Removed>(`${ROOT}${queryString({ ...filters, preview, everything })}`, { method: "DELETE" }),
  imports: () => request<{ imports: Import[] }>(`${ROOT}/imports`),
  storeImport: (id: string, takeNames: boolean) =>
    request<Import>(`${ROOT}/imports/${enc(id)}/store${queryString({ take_names: takeNames })}`, post()),
  discardImport: (id: string) => request<unknown>(`${ROOT}/imports/${enc(id)}`, { method: "DELETE" }),
  takeOut: () => saveDownload(`${ROOT}/bundle`, "ai-history.zip"),
  parquet: () => saveDownload(`${ROOT}/parquet`, "ai-history.parquet"),
  sendExport: async (file: File, product: string | null): Promise<Import> => {
    const response = await fetch(`${apiBase()}${ROOT}/imports${queryString({ name: file.name, product })}`, {
      method: "POST",
      headers: { ...requestHeaders(undefined, false), "Content-Type": "application/octet-stream" },
      body: file,
    });
    const body = await response.json().catch(() => null);
    if (!response.ok) throw new ApiError(String(body?.detail ?? `${response.status} ${response.statusText}`), response.status);
    return body as Import;
  },
};
