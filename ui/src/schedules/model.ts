import type { RunSummary, StepDid, Task } from "./api";

const TIMING = /\b(when|whenever|as soon as|every|each|hourly|daily|nightly|weekly|monthly|weekdays?|tomorrow|remind me|on the)\b/i;

export function mightBeTask(text: string): boolean {
  return !text.trim().startsWith("@") && TIMING.test(text);
}

export function localZone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
}

export function day(iso: string, zone?: string): string {
  return new Date(iso).toLocaleString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    ...(zone ? { timeZone: zone } : {}),
  });
}

export const DID: Record<StepDid["state"], string> = {
  done: "Done:",
  asked: "Waiting for you:",
  not_done: "Not done:",
  unsure: "Not sure:",
};

const RUNS: Record<RunSummary["state"], string> = {
  waiting: "Waiting to start",
  running: "Running now",
  done: "New result",
  nothing_new: "Nothing changed. No AI model was used.",
  failed: "Failed",
  skipped: "Skipped",
  counted: "Counted only, not run",
};

export function runSays(run: RunSummary): string {
  const marks = [run.late ? "late" : "", run.by_hand ? "run by hand" : ""].filter(Boolean).join(", ");
  return `${RUNS[run.state] ?? run.state}${marks ? ` (${marks})` : ""}`;
}

export type Group = "needs" | "active" | "paused" | "finished";
export const GROUPS: { id: Group; label: string }[] = [
  { id: "needs", label: "Needs you" },
  { id: "active", label: "Active" },
  { id: "paused", label: "Paused" },
  { id: "finished", label: "Finished" },
];

export function groupOf(task: Pick<Task, "state" | "ask_to_keep" | "post_waiting">): Group {
  if (task.state === "proposed" || task.ask_to_keep || task.post_waiting) return "needs";
  return task.state;
}

export function whyHere(task: Task): string | null {
  if (task.state === "proposed") return `${task.made_by} proposed this. It runs only after you save it.`;
  if (task.post_waiting) return `A post to ${task.place ?? "a channel"} is ready for you to read.`;
  if (task.ask_to_keep) return "You have not opened the last 5 results. Keep it, make it rarer, or pause it?";
  return task.why_paused;
}
