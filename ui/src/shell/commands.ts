/**
 * The command bar's list and how it is searched.
 *
 * A command is a place to go or an action to run; both come from what already
 * exists (`shell/places.ts`, the api client, an extension's `commands`), so the
 * bar adds no capability of its own. Pure, for `ui/tests/commands.test.mjs`.
 */

export type CommandSection = "Go to" | "Actions" | "Extensions" | "Sources" | "Knowledge";

export interface CommandEntry {
  id: string;
  label: string;
  section: CommandSection;
  /** Shown to the right: a shortcut, a place, a state. */
  hint?: string;
  keywords?: readonly string[];
}

/**
 * How well `query` matches `text`, 0 for not at all.
 *
 * A prefix of the whole label beats a prefix of one of its words, which beats
 * letters found in order ("act" finds "Activity", "sy do" finds "Sync docs").
 * Each space-separated part of the query must match somewhere.
 */
export function score(text: string, query: string): number {
  const haystack = text.toLowerCase();
  const parts = query.toLowerCase().trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return 1;
  let total = 0;
  for (const part of parts) {
    if (haystack.startsWith(part)) total += 100;
    else if (haystack.split(/[\s:/_-]+/).some((word) => word.startsWith(part))) total += 60;
    else if (haystack.includes(part)) total += 30;
    else if (subsequence(haystack, part)) total += 10;
    else return 0;
  }
  return total;
}

function subsequence(haystack: string, needle: string): boolean {
  let at = 0;
  for (const char of needle) {
    at = haystack.indexOf(char, at);
    if (at < 0) return false;
    at += 1;
  }
  return true;
}

/** Commands matching `query`, best first; the list as given when it is empty. */
export function rank<T extends CommandEntry>(commands: readonly T[], query: string, limit = 50): T[] {
  if (!query.trim()) return commands.slice(0, limit);
  return commands
    .map((command, index) => ({
      command,
      index,
      best: Math.max(
        score(command.label, query),
        ...(command.keywords ?? []).map((keyword) => score(keyword, query) * 0.8),
      ),
    }))
    .filter((entry) => entry.best > 0)
    .sort((a, b) => b.best - a.best || a.index - b.index)
    .slice(0, limit)
    .map((entry) => entry.command);
}

/** The next index when a person presses an arrow key, wrapping at the ends. */
export function step(index: number, count: number, delta: number): number {
  if (count <= 0) return -1;
  return (((index + delta) % count) + count) % count;
}

/** Whether a keydown opens the bar: ⌘K on a Mac, Ctrl K elsewhere. */
export function opensBar(event: { key: string; metaKey: boolean; ctrlKey: boolean; altKey: boolean; shiftKey: boolean }): boolean {
  return event.key.toLowerCase() === "k" && (event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey;
}
