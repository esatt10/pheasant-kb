import type { Mode } from "./settingsApi";

export const MODES: Record<Mode, string> = { off: "switched off", counting: "counting only", running: "running" };

export const MAY: readonly (readonly [string, string])[] = [
  ["Read and search", "By itself"],
  ["Prepare new wording for a draft", "By itself"],
  ["Change anything", "Waits for you"],
  ["Post in Slack", "Asks each time"],
  ["Send outside, delete", "Never"],
];

export const LIMITS: readonly { name: string; label: string }[] = [
  { name: "item_limit", label: "Dollars for one prepared item" },
  { name: "scheduled_run_limit", label: "Dollars for one scheduled run" },
  { name: "person_daily_limit", label: "Dollars a day for one person" },
  { name: "person_weekly_limit", label: "Dollars a week for one person" },
  { name: "monthly_limit", label: "Dollars a month for all of it" },
  { name: "jobs_per_person_per_hour", label: "Jobs an hour for one person" },
  { name: "schedules_per_person", label: "Schedules one person can hold" },
  { name: "max_running", label: "Jobs at the same time" },
  { name: "max_jobs_per_change", label: "Jobs from one change" },
  { name: "max_documents_per_sync", label: "Changed documents in one sync before it makes no jobs" },
  { name: "ready_items_per_day", label: "Ready items a day for one person" },
];

const SAID: Record<string, string> = {
  used: "used",
  edited: "used after a change",
  not_useful: "not useful",
  ignored: "ignored",
  did_it_themselves: "done by the person first",
  too_late: "too late",
  not_sure: "not sure if sent",
};

export function outcomeSays(outcomes: Record<string, number>): string {
  const parts = Object.entries(outcomes).map(([name, count]) => `${count} ${SAID[name] ?? name.replace(/_/g, " ")}`);
  return parts.length ? parts.join(", ") : "No outcome yet";
}

export function share(part: number, whole: number): string {
  return whole ? `${Math.round((100 * part) / whole)}%` : "none yet";
}
