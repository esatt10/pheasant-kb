import type { ChatAnswer } from "../api/types";
import type { CorrectionField, PageRef, UseDay } from "./api";

export function pagesOf(answer: ChatAnswer): PageRef[] {
  const seen = new Set<string>();
  return answer.citations.flatMap((citation) => {
    if (!citation.used || !citation.source_id || !citation.relative_path) return [];
    const key = `${citation.source_id}\n${citation.relative_path}`;
    if (seen.has(key)) return [];
    seen.add(key);
    return [{ source: citation.source_id, path: citation.relative_path }];
  });
}

export function valueSays(value: unknown): string {
  if (value === null || value === undefined || value === "") return "nothing yet";
  if (Array.isArray(value)) return value.map(valueSays).join(", ");
  if (typeof value === "number") return value.toLocaleString();
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return String(value);
}

export function choicesOf(field: CorrectionField): string[] {
  if (field.multiple) return [];
  return field.type === "boolean" ? ["true", "false"] : field.options;
}

export function everyDay(trend: readonly UseDay[], since: string, today: string): UseDay[] {
  const held = new Map(trend.map((row) => [row.day, row]));
  const days: UseDay[] = [];
  const last = Date.parse(`${today.slice(0, 10)}T00:00:00Z`);
  for (let at = Date.parse(`${since.slice(0, 10)}T00:00:00Z`); at <= last; at += 86_400_000) {
    const day = new Date(at).toISOString().slice(0, 10);
    days.push(held.get(day) ?? { day, found: 0, cited: 0, opened: 0 });
  }
  return days;
}

export function markedSays(leftOut: number): string {
  if (!leftOut) return "Marked unanswered.";
  return `Marked unanswered. ${leftOut === 1 ? "One web page" : `${leftOut} web pages`} found for it ${leftOut === 1 ? "is" : "are"} not kept.`;
}

export function endOfDay(day: string): string | undefined {
  return day ? new Date(`${day}T23:59:59`).toISOString() : undefined;
}
