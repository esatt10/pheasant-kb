import { request } from "../api/client";
import type { ActionSet, Raw, SetList } from "./model";

const one = (id: string) => `/agent/sets/${encodeURIComponent(id)}`;
const send = <T,>(url: string, method: string, body: object = {}) => request<T>(url, { method, body: JSON.stringify(body) });

export const setsApi = {
  list: (away = false) => request<SetList>(`/agent/sets${away ? "?away=true" : ""}`),
  read: (id: string) => request<ActionSet>(one(id)),
  save: (body: { name: string; about?: string; tab?: string; steps?: Raw[]; from_list?: string }) => send<ActionSet>("/agent/sets", "POST", body),
  edit: (id: string, body: { version?: number; name?: string; about?: string; tab?: string; steps?: Raw[]; on_card?: boolean }) => send<ActionSet>(one(id), "PUT", body),
  share: (id: string, knowledge_base: string | null) => send<ActionSet>(`${one(id)}/share`, "POST", { knowledge_base }),
  putAway: (id: string) => request<{ id: string }>(one(id), { method: "DELETE" }),
  bringBack: (id: string) => send<ActionSet>(`${one(id)}/bring-back`, "POST"),
};
