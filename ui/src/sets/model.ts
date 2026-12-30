export interface SetStep {
  n: number;
  do: string;
  does: string;
  values: Record<string, unknown>;
  with: { label: string; value: string }[];
  after: number[];
  goes_on: boolean;
  level: number;
  cost: string | null;
  undo: string | null;
  right: string;
  allowed: boolean;
}

export interface Blank {
  name: string;
  label: string;
  from: "page" | "itself";
}

export interface ActionSet {
  id: string;
  slug: string;
  name: string;
  about: string;
  tab: string | null;
  origin: "ready" | "mine" | "shared";
  owner: string | null;
  shared_with: string | null;
  on_card: boolean;
  version: number;
  state: string;
  can_edit: boolean;
  steps: SetStep[];
  blanks: Blank[];
  problem: string | null;
  not_allowed: number[];
  runs: number;
  last_run_at: string | null;
  versions?: { version: number; name: string; about: string; made_by: string; made_at: string; steps: Raw[] }[];
}

export interface SetList {
  sets: ActionSet[];
  most: number;
  steps: number;
  each: number;
  blanks: Blank[];
  tabs: { name: string; label: string }[];
}

export type Raw = Record<string, unknown> & { do: string };

export interface DraftStep {
  key: string;
  do: string;
  fields: Record<string, string>;
  before: Record<string, unknown>;
  after: string[];
  goesOn: boolean;
}

export interface Draft {
  name: string;
  about: string;
  tab: string;
  steps: DraftStep[];
}

const list = new Intl.ListFormat("en", { style: "long", type: "conjunction" });

export const asText = (value: unknown): string => {
  if (typeof value === "string") return value;
  if (Array.isArray(value)) return value.map(asText).join(", ");
  return value === null || value === undefined ? "" : JSON.stringify(value);
};

let made = 0;
const key = () => `s${(made += 1)}`;

export const emptyStep = (action = ""): DraftStep => ({ key: key(), do: action, fields: {}, before: {}, after: [], goesOn: false });

export function draftOf(held: Pick<ActionSet, "name" | "about" | "tab" | "steps"> | null): Draft {
  if (!held) return { name: "", about: "", tab: "", steps: [emptyStep()] };
  const keys = held.steps.map(key);
  return {
    name: held.name,
    about: held.about,
    tab: held.tab ?? "",
    steps: held.steps.map((step, at) => ({
      key: keys[at],
      do: step.do,
      fields: Object.fromEntries(Object.entries(step.values).map(([name, value]) => [name, asText(value)])),
      before: step.values,
      after: step.after.map((n) => keys[n - 1]).filter(Boolean),
      goesOn: step.goes_on,
    })),
  };
}

function valueOf(text: string, before: unknown): unknown {
  if (asText(before) === text && before !== undefined) return before;
  if (Array.isArray(before)) return text.split(",").map((one) => one.trim()).filter(Boolean);
  return text.trim();
}

export function rawOf(draft: Draft): Raw[] {
  const places = new Map(draft.steps.map((step, at) => [step.key, at + 1]));
  return draft.steps.map((step, at) => {
    const values = Object.entries(step.fields)
      .filter(([, text]) => text.trim())
      .map(([name, text]) => [name, valueOf(text, step.before[name])]);
    const after = step.after.map((one) => places.get(one) ?? 0).filter((n) => n > 0 && n <= at).sort((a, b) => a - b);
    return {
      do: step.do,
      ...Object.fromEntries(values),
      ...(after.length ? { after } : {}),
      ...(step.goesOn ? { if_fails: "go on" } : {}),
    };
  });
}

export function moved(steps: DraftStep[], at: number, by: number): DraftStep[] {
  const to = at + by;
  if (to < 0 || to >= steps.length) return steps;
  const next = [...steps];
  [next[at], next[to]] = [next[to], next[at]];
  return next.map((step, place) => ({ ...step, after: step.after.filter((one) => next.findIndex((each) => each.key === one) < place) }));
}

export function without(steps: DraftStep[], gone: string): DraftStep[] {
  return steps.filter((step) => step.key !== gone).map((step) => ({ ...step, after: step.after.filter((one) => one !== gone) }));
}

export function problemOf(draft: Draft): string | null {
  if (!draft.name.trim()) return "Give the set a name.";
  if (!draft.steps.length) return "A set needs at least one step.";
  const bare = draft.steps.findIndex((step) => !step.do);
  return bare < 0 ? null : `Choose what step ${bare + 1} does.`;
}

export const runWords = (held: Pick<ActionSet, "name">) => `Run ${held.name}`;

export function scheduleWords(held: Pick<ActionSet, "name">): string {
  return `Every Monday at 8, run ${held.name}`;
}

export function whoseSays(held: ActionSet): string {
  if (held.origin === "ready") return "Comes with pheasant";
  if (held.origin === "shared") return `Shared by ${held.owner}`;
  return held.shared_with ? `Yours, shared with everyone who can open ${held.shared_with}` : "Yours. Only you see it";
}

export function needsSays(held: ActionSet): string | null {
  const open = held.blanks.filter((one) => one.from === "page").map((one) => one.label);
  const itself = held.blanks.filter((one) => one.from === "itself").map((one) => one.label);
  const said = [
    open.length ? `Fills in the open ${list.format(open)}, or name it after “on”` : "",
    itself.length ? `Finds ${list.format(itself)} by itself` : "",
  ].filter(Boolean);
  return said.length ? `${said.join(". ")}.` : null;
}

export function mayNotSay(held: ActionSet): string | null {
  if (!held.not_allowed.length) return null;
  const steps = held.steps.filter((one) => held.not_allowed.includes(one.n));
  return `You may not do ${steps.length > 1 ? "steps" : "step"} ${list.format(held.not_allowed.map(String))}. ${steps.length > 1 ? "They need" : "It needs"} the right ${list.format([...new Set(steps.map((one) => one.right))])}.`;
}

export function stepSays(step: Pick<SetStep, "does" | "with">): string {
  const said = step.with.map((one) => one.value).join(", ");
  return said ? `${step.does}: ${said}` : step.does;
}

export function stepNotes(step: SetStep): string {
  return [
    step.after.length ? `when ${list.format(step.after.map(String))} ${step.after.length > 1 ? "have" : "has"} finished` : "",
    step.goes_on ? "goes on if that fails" : "",
    step.cost ?? "",
    step.level >= 4 ? "asks for your press" : "",
  ].filter(Boolean).join(" · ");
}
