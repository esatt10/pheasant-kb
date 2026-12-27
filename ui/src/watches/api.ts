import { request } from "../api/client";
import type { FindingPage } from "../findings/api";

export interface PreparedEdit {
  sentence: string;
  before: string;
  text: string;
  sources?: FindingPage[];
}

export interface PreparedItem {
  id: string;
  version: number;
  digest: string;
  kind: string;
  label: string;
  title: string;
  summary: string;
  why: string;
  edits: PreparedEdit[];
  text: string | null;
  destination: { label: string } | null;
  sources: FindingPage[];
  deadline: string | null;
  created_at: string;
}

export interface LogLine {
  day: string;
  kind: string;
  label: string;
  changes: number;
  examples: { item: string; title: string }[];
  reasons: string[];
}

export interface PreparedView {
  person: string;
  available: boolean;
  on: boolean;
  mode: "off" | "counting" | "running";
  paused: boolean;
  paused_for_everyone: boolean;
  still_running: { id: string; kind: string }[];
  ready: PreparedItem[];
  digest: PreparedItem[];
  digest_lines: LogLine[];
  quiet: { events: number; lines: LogLine[] };
  week: { used: number; ready: number; held_back: number; spent: number; limit: number };
}

const send = <T,>(method: string, url: string, body: object) => request<T>(url, { method, body: JSON.stringify(body) });

export const preparedApi = {
  view: () => request<PreparedView>("/prepared"),
  turn: (on: boolean) => send<PreparedView>("PUT", "/agent/me", { on }),
  pause: (paused: boolean) => send<{ paused: boolean }>("POST", "/agent/pause", { paused }),
  act: (item: PreparedItem, action: "use" | "not_useful", edits?: Record<string, string>, text?: string) =>
    send<{ state: string; error: string | null }>("POST", `/prepared/${encodeURIComponent(item.id)}`, {
      action,
      version: item.version,
      digest: item.digest,
      ...(edits ? { edits } : {}),
      ...(text !== undefined ? { text } : {}),
    }),
};
