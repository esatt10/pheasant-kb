export interface AddedItem {
  address: string;
  source: string;
  source_name: string;
  joined: boolean;
  state: "searchable" | "reading" | "unreadable" | "removed";
  says: string;
}

export interface SessionStep {
  id: string;
  session?: string;
  at: string;
  finished_at: string | null;
  kind: string;
  action: string;
  level: number;
  right: string | null;
  trigger: string | null;
  knowledge_base: string | null;
  state: string;
  approval: { by?: string; how?: string; channel?: string } | null;
  cost: number;
  trace_id: string | null;
  error: string | null;
  can_undo: boolean;
  said?: string;
  replied?: string;
  inputs?: Record<string, unknown> | null;
  used?: Record<string, unknown>[] | null;
  result?: Record<string, unknown> | null;
  added?: AddedItem[];
  settled?: boolean;
}

export interface SessionSummary {
  id: string;
  person: string;
  place: "ask" | "agent";
  channel: string;
  title: string | null;
  started_at: string;
  last_at: string;
  steps: number;
  actions: number;
  cost: number;
}

export interface SessionRecord {
  id: string;
  own: boolean;
  person: string;
  place: "ask" | "agent";
  channel: string;
  title: string | null;
  started_at: string;
  words: "shown" | "hidden" | "deleted";
  steps: SessionStep[];
  opened_by: { viewer: string; reason: string; opened_at: string }[];
}

const KINDS: Record<string, string> = { ask: "You asked", look: "Looked up", action: "Changed", undo: "Undid", setting: "Setting" };
const STATES: Record<string, string> = {
  done: "Done",
  failed: "Did not work",
  started: "Not finished",
  waiting: "Waiting for you",
  undone: "Undone",
  refused: "Refused",
};

export function kindSays(step: Pick<SessionStep, "kind">, own: boolean): string {
  return step.kind === "ask" && !own ? "Asked" : (KINDS[step.kind] ?? step.kind);
}

export function stateSays(state: string): string {
  return STATES[state] ?? state;
}

export function actionSays(action: string): string {
  return action.replace(/_/g, " ");
}

export function approvalSays(step: Pick<SessionStep, "approval">): string | null {
  const held = step.approval;
  if (!held?.by) return null;
  return `Approved by ${held.by}${held.how ? ` (${held.how}${held.channel ? `, ${held.channel}` : ""})` : ""}`;
}

export function costSays(dollars: number): string {
  if (!dollars) return "no cost";
  return dollars < 0.01 ? "under $0.01" : `$${dollars.toFixed(2)}`;
}

export function addedSays(added: readonly AddedItem[]): string {
  const count = (state: AddedItem["state"]) => added.filter((item) => item.state === state).length;
  const parts = [
    [count("searchable"), "searchable"],
    [count("reading"), "being read"],
    [count("unreadable"), "could not be read"],
    [count("removed"), "taken out"],
  ] as const;
  return parts.filter(([n]) => n > 0).map(([n, said]) => `${n} ${said}`).join(", ");
}
