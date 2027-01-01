export type StepState = "ready" | "running" | "following" | "done" | "failed" | "skipped" | "undone" | "unsure" | "unclear" | "refused";
export type ListState = "waiting" | "working" | "done" | "stopped" | "ended";

export interface ListStep {
  n: number;
  do: string;
  title: string;
  rows: { label: string; value: string }[];
  warnings: string[];
  confirm: string;
  danger: boolean;
  level: number;
  undo?: string | null;
  cost?: string | null;
  place?: string;
  knowledge_base_name?: string;
  items?: { address: string; title?: string; why?: string }[];
  total?: number;
  problem?: string;
  options?: { label: string; values: Record<string, unknown> }[];
  later?: string;
  changed?: string;
  after: number[];
  touches?: { kind: string; id: string }[];
  goes_on: boolean;
  press: "plain" | "second" | "own";
  pressed: boolean;
  state: StepState;
  says?: string | null;
  error?: string | null;
  share?: string | null;
  step?: string | null;
  can_undo: boolean;
  started_at?: string | null;
  finished_at?: string | null;
  ms?: number;
}

export interface StepList {
  id: string;
  title: string;
  state: ListState;
  set?: string | null;
  says?: string;
  steps: ListStep[];
  can_stop: boolean;
  can_go_on: boolean;
  can_undo: boolean;
  presses: number[];
  press_says: string | null;
  approval?: string | null;
  code?: string | null;
}

export interface ListFields {
  list?: string;
  list_title?: string;
  list_state?: ListState;
  set?: string | null;
  presses?: number[];
  press_says?: string | null;
  steps?: ListStep[];
}

const OVER = new Set<StepState>(["done", "failed", "skipped", "undone", "unsure", "refused"]);
const BAD = new Set<StepState>(["failed", "unsure", "refused"]);

export const STATE_SAYS: Record<StepState, string> = {
  ready: "Not started",
  running: "Under way",
  following: "Under way",
  done: "Done",
  failed: "Did not work",
  skipped: "Left out",
  undone: "Undone",
  unsure: "Check this one yourself",
  unclear: "Needs a word from you",
  refused: "You may not do this",
};

export function fromPart(part: ListFields & { code?: string | null; approval?: string }): StepList {
  const steps = part.steps ?? [];
  const state = part.list_state ?? "waiting";
  return {
    id: part.list ?? "",
    title: part.list_title ?? "",
    state,
    set: part.set,
    steps,
    can_stop: state === "working" || state === "waiting",
    can_go_on: (state === "stopped" || state === "ended") && steps.some((one) => ["ready", "failed", "unsure"].includes(one.state)),
    can_undo: steps.some((one) => one.can_undo),
    presses: part.presses ?? [],
    press_says: part.press_says ?? null,
    approval: part.approval ?? null,
    code: part.code,
  };
}

export function movedTo(list: StepList): ListFields & { approval?: string; code: string | null } {
  return {
    list: list.id,
    list_title: list.title,
    list_state: list.state,
    set: list.set,
    presses: list.presses,
    press_says: list.press_says,
    steps: list.steps,
    approval: list.approval ?? undefined,
    code: list.code ?? null,
  };
}

export function isList(part: ListFields): boolean {
  return Boolean(part.list && part.steps?.length);
}

const said = (numbers: readonly number[]) =>
  numbers.length < 2 ? String(numbers[0] ?? "") : `${numbers.slice(0, -1).join(", ")} and ${numbers[numbers.length - 1]}`;

export const waits = (step: ListStep) => step.state === "ready" && !step.pressed;

export interface Presses {
  main: number[];
  label: string;
  apart: ListStep[];
}

export function pressesOf(list: StepList): Presses {
  const by = new Map(list.steps.map((one) => [one.n, one]));
  const main = list.presses.filter((n) => by.get(n)?.press !== "own" && waits(by.get(n)!));
  const apart = list.steps.filter((one) => waits(one) && !main.includes(one.n) && one.press === "own");
  const only = main.length === 1 ? by.get(main[0]) : undefined;
  const label = only ? only.confirm || "Do it" : `Do ${main.length} steps`;
  return { main, label, apart };
}

export function pressNote(list: StepList): string {
  const { main } = pressesOf(list);
  const left = list.steps.filter((one) => waits(one) && !main.includes(one.n));
  const second = left.filter((one) => one.press === "second").map((one) => one.n);
  const plain = left.filter((one) => one.press === "plain").map((one) => one.n);
  const notes = [];
  if (main.length && second.length) {
    notes.push(`I ask you again before step ${said(second)}, because ${second.length > 1 ? "they reach" : "it reaches"} someone or can cost money.`);
  }
  if (main.length && plain.length) notes.push(`Step ${said(plain)} waits for the ones before.`);
  return notes.join(" ");
}

export function notesOf(step: ListStep): string[] {
  const notes = [];
  if (step.after.length && !OVER.has(step.state)) notes.push(`after ${said(step.after)}`);
  if (step.goes_on && !OVER.has(step.state)) notes.push("goes on if that fails");
  if (step.cost) notes.push(step.cost);
  if (step.undo && !OVER.has(step.state)) notes.push("can be undone");
  return notes;
}

export function markOf(step: ListStep): string {
  if (step.state === "done") return "✓";
  if (BAD.has(step.state)) return "!";
  if (step.state === "unclear") return "?";
  if (step.state === "undone") return "↩";
  if (step.state === "skipped") return "–";
  return String(step.n);
}

export const isBad = (step: ListStep) => BAD.has(step.state);
export const isGoing = (step: ListStep) => step.state === "running" || step.state === "following";

export function progressSays(list: StepList): string {
  const done = list.steps.filter((one) => one.state === "done" || one.state === "undone").length;
  const going = list.steps.filter(isGoing).length;
  if (list.state === "working") return `${done} of ${list.steps.length} done${going ? `, ${going} under way` : ""}`;
  const failed = list.steps.filter(isBad).length;
  if (list.state === "done") return "All done";
  if (list.state === "stopped") return `Stopped. ${done} of ${list.steps.length} done`;
  if (failed) return `${done} of ${list.steps.length} done, ${failed} did not work`;
  return done ? `${done} of ${list.steps.length} done` : "";
}

export function againSays(list: StepList): string {
  const failed = list.steps.filter((one) => one.state === "failed").map((one) => one.n);
  return failed.length ? `Try step ${said(failed)} again` : "Go on";
}

export const settledSteps = (list: StepList) => list.steps.filter((one) => OVER.has(one.state)).length;

export function touchedIn(before: StepList | null, now: StepList): { kind: string; id: string }[] {
  const over = new Set((before?.steps ?? []).filter((one) => OVER.has(one.state)).map((one) => one.n));
  return now.steps.filter((one) => ["done", "undone"].includes(one.state) && !over.has(one.n)).flatMap((one) => one.touches ?? []);
}

export function listSays(list: StepList): string {
  const steps = list.steps.map((one) => `${one.n}. ${one.title}: ${(one.says ?? one.error ?? STATE_SAYS[one.state]).slice(0, 120)}`);
  return `${list.title} (${progressSays(list) || "card, not confirmed"}). ${steps.join(" ")}`;
}
