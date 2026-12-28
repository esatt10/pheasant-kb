import type { LogLine, PreparedItem, PreparedView } from "./api";

export function doLabel(item: Pick<PreparedItem, "edits" | "destination">): string {
  if (item.destination) return `Post to ${item.destination.label}`;
  if (item.edits.length === 1) return "Use this change";
  return item.edits.length === 2 ? "Use both changes" : `Use all ${item.edits.length} changes`;
}

export function logSays(line: Pick<LogLine, "day" | "label" | "changes" | "examples" | "reasons">): string {
  const names = line.examples.map((example) => example.title).filter(Boolean).slice(0, 3);
  const some = names.length ? `: ${names.join(", ")}${line.changes > names.length ? " and more" : ""}` : "";
  return `${line.day}, ${line.label} (${line.changes})${some}. ${line.reasons.join(" ")}`.trim();
}

export function usedSays(week: PreparedView["week"]): string {
  const held = week.held_back ? ` ${week.held_back} held back to compare.` : "";
  if (!week.ready) return `Nothing was ready this week.${held}`;
  return `This week: used ${week.used} of ${week.ready}.${held}`;
}

export function spentSays(week: PreparedView["week"]): string {
  return `Spent $${week.spent.toFixed(2)} of $${week.limit}.`;
}

export function runningSays(view: Pick<PreparedView, "still_running">): string {
  const count = view.still_running.length;
  return count ? `${count} ${count === 1 ? "job is" : "jobs are"} still running.` : "Nothing is running.";
}
