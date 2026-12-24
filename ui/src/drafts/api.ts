import { api, request } from "../api/client";
import { atHome } from "../api/home";
import type { Draft, DraftCatalog, FixAction, OutlineRow } from "./model";

const path = (id: string, rest = "") => `/drafts/${encodeURIComponent(id)}${rest}`;
const send = <T,>(method: string, url: string, body: object = {}) =>
  request<T>(url, { method, body: JSON.stringify(body) });

export interface StartDraft {
  request?: string;
  text?: string;
  answer_id?: string;
  conversation_id?: string;
  session_id?: string | null;
  source_names?: string[];
  path_prefix?: string;
}

export interface FixResult {
  changed: boolean;
  note?: string;
  revision: number;
}

export interface Who {
  session_id?: string | null;
}

export const drafts = {
  catalog: () => request<DraftCatalog>("/drafts/forms"),
  get: (id: string, again = false) => request<Draft>(path(id), again ? { headers: { "x-pheasant-poll": "1" } } : undefined),
  start: (body: StartDraft) => atHome((headers) => request<Draft>("/drafts", { method: "POST", headers, body: JSON.stringify(body) })),
  answer: (id: string, answers: Record<string, string>, confirm: boolean, who: Who) =>
    send<Draft>("POST", path(id, "/brief"), { answers, confirm, ...who }),
  outline: (id: string, sections: OutlineRow[], who: Who) =>
    send<Draft>("PUT", path(id, "/outline"), { sections, ...who }),
  write: (id: string, body: { sections?: string[]; additions_only?: boolean } & Who) =>
    send<Draft>("POST", path(id, "/write"), body),
  check: (id: string, who: Who) => send<{ revision: number }>("POST", path(id, "/check"), who),
  fix: (
    id: string,
    sentence: string,
    body: { action: FixAction; text?: string; instruction?: string; expected_revision: number } & Who,
  ) => send<FixResult>("POST", path(id, `/sentences/${encodeURIComponent(sentence)}/fix`), body),
  section: (id: string, section: string, markdown: string, expected_revision: number, who: Who) =>
    send<Draft>("PATCH", path(id), { section, markdown, expected_revision, ...who }),
  retitle: (id: string, title: string) => send<Draft>("PATCH", path(id), { title }),
  undo: (id: string) => send<Draft>("POST", path(id, "/undo")),
  save: (id: string) => send<Draft>("POST", path(id, "/versions")),
  download: (id: string, format: string) => api.downloadArtifact(id, { format }),
};

