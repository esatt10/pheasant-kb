import { request } from "../api/client";
import type { FindingPage } from "../findings/api";

export interface Rule {
  every: "hours" | "day" | "week" | "month" | "once" | "event";
  time: string;
  tz: string;
  hours: number;
  days: number[];
  day: number;
  date: string;
  on?: string;
  about?: string;
  unless?: string;
}

export type SavedStep = { do: string } & Record<string, unknown>;

export interface StepSays {
  says: string;
  level: number;
  asks_first: boolean;
  undo: string | null;
}

export interface StepDid {
  state: "done" | "asked" | "not_done" | "unsure";
  says: string;
  step?: string;
  approval?: string;
}

export interface TaskCard {
  task: string;
  rule: Rule;
  when: string;
  hour_picked: boolean;
  next: string[];
  looks_at: string[];
  looks_at_says: string;
  if_nothing_changed: string;
  may_do_alone: string;
  posting: { place: string; says: string } | null;
  cost: string;
  problem: string | null;
  steps: SavedStep[];
  does: StepSays[];
  ends: string;
  runs_as?: string | null;
  confirm: string;
}

export type RunState = "waiting" | "running" | "done" | "nothing_new" | "failed" | "skipped" | "counted";

export interface RunSummary {
  id: string;
  due_at: string;
  state: RunState;
  late: boolean;
  by_hand: boolean;
  finished_at: string | null;
  opened: boolean;
  error: string | null;
}

export interface TaskCitation {
  index: number | null;
  source_id: string | null;
  relative_path: string | null;
  title: string | null;
  url: string | null;
}

export interface TaskRun extends RunSummary {
  answer: string | null;
  citations: TaskCitation[];
  changed: { added?: unknown[]; modified?: unknown[]; removed?: unknown[] };
  post: string | null;
  did?: StepDid[];
  outcome?: string | null;
  session?: string | null;
  started_by?: number | null;
}

export interface Task {
  id: string;
  version: number;
  task: string;
  when: string;
  rule: Rule;
  sources: string[];
  place: string | null;
  steps?: SavedStep[];
  ends?: string | null;
  state: "active" | "paused" | "proposed" | "finished";
  why_paused: string | null;
  made_by: string;
  next: string | null;
  unopened: number;
  ask_to_keep: boolean;
  post_waiting: string | null;
  last_run: RunSummary | null;
}

export interface TaskListing {
  available: boolean;
  mode: "off" | "counting" | "running";
  paused_for_everyone: boolean;
  used?: number;
  most?: number;
  schedules: Task[];
  places: { id: string; label: string }[];
  ready_made: { title: string; ask: string; about: string; from: string }[];
}

export interface TaskAsk {
  text?: string;
  task?: string;
  rule?: Partial<Rule>;
  tz: string;
  sources?: string[];
  place?: string | null;
  steps?: SavedStep[];
  workspace?: boolean;
  confirm?: string;
}

export type Made = { saved: false; card: TaskCard } | { saved: true; schedule: Task };
export type TaskAction = "pause" | "resume" | "approve" | "renew" | "keep";

export interface WorkspaceAgent {
  on: boolean;
  name: string;
  may: string[];
  knowledge_bases: string[];
  people: { person: string; answers: boolean }[];
  you_answer: boolean;
  can_change: boolean;
  used: number;
  most: number;
  actions: { do: string; does: string; area: string; asks_first: boolean }[];
  bases: { id: string; name: string }[];
}

const send = <T,>(method: string, url: string, body?: object) =>
  request<T>(url, { method, ...(body ? { body: JSON.stringify(body) } : {}) });
const at = (id: string) => `/schedules/${encodeURIComponent(id)}`;

export const schedulesApi = {
  list: (workspace = false) => request<TaskListing>(`/schedules${workspace ? "?workspace=true" : ""}`),
  agent: () => request<WorkspaceAgent>("/agent/workspace"),
  changeAgent: (changes: Partial<{ name: string; may: string[]; knowledge_bases: string[]; answer: boolean }>) =>
    send<WorkspaceAgent>("PUT", "/agent/workspace", changes),
  make: (ask: TaskAsk) => send<Made>("POST", "/schedules", ask),
  edit: (task: Task, ask: TaskAsk) => send<Made>("PUT", at(task.id), { version: task.version, ask }),
  act: (task: Task, action: TaskAction) => send<Made>("PUT", at(task.id), { version: task.version, action }),
  run: (id: string) => send<{ run: string }>("POST", `${at(id)}/run`),
  remove: (id: string) => send<{ deleted: string }>("DELETE", at(id)),
  results: (id: string) => request<{ schedule: Task; results: TaskRun[] }>(`${at(id)}/results`),
  attempt: (ask: TaskAsk) => send<{ answer: string; citations: TaskCitation[] }>("POST", "/schedules/try", ask),
  asks: (text: string) => request<{ schedule: boolean }>(`/schedules/asks?text=${encodeURIComponent(text)}`),
};

export function citedPages(citations: TaskCitation[]): FindingPage[] {
  const pages = new Map<string, FindingPage>();
  for (const cite of citations) {
    if (cite.source_id && cite.relative_path) {
      pages.set(`${cite.source_id}/${cite.relative_path}`, { source: cite.source_id, path: cite.relative_path });
    }
  }
  return [...pages.values()];
}
