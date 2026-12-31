import type { AnswerTimings, ChatAnswer, LateChecks, SpeedReport, SpeedStage, TimedStage } from "../api/types";

const SAYS: Record<string, string> = {
  admit: "Checks before it starts",
  wait_for_a_slot: "Waiting for a free slot",
  prepare: "Getting ready",
  choose_model: "Choosing the model",
  live_sources: "Live sources",
  kept_answer: "Looking for a kept answer",
  read_question: "Reading the question",
  classify: "Choosing the length",
  plan: "Planning the search",
  retrieve: "Finding passages",
  grade: "Judging the passages",
  broaden: "Searching again",
  expand: "Adding neighbouring passages",
  verified_answers: "Verified answers",
  links: "Following links",
  read: "Reading the documents",
  write: "Writing the answer",
  rewrite: "Writing it again",
  check: "Checking the answer",
  recheck: "Checking it again",
  verify: "Checking the citations",
  details: "Adding details",
  web_research: "Reading the web",
  conflicts: "Checking for disagreements",
  keep: "Saving",
  receipt: "Totals",
  coverage: "What was searched",
  search: "Search",
  judge: "Reading what you want",
  look: "Looking things up",
  names: "Matching names",
  card: "Making the card",
  answer: "Answering",
  total: "Everything",
  unnamed: "Not named",
  first_passages: "First passages shown",
  first_words: "First words shown",
};

export function stageSays(name: string): string {
  if (name.startsWith("search:")) return `Search, ${name.slice(7)}`;
  if (name.startsWith("ext:")) return `Extension ${name.slice(4)}`;
  return SAYS[name] ?? name.replace(/_/g, " ");
}

export function timeSays(ms: number | null | undefined): string {
  if (ms == null) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)} s`;
}

export interface LedgerRow {
  name: string;
  says: string;
  ms: number;
  start: number;
  share: number;
  from: number;
  model: string;
  tokens: string;
  inner: boolean;
  cut: boolean;
}

export function ledgerRows(timings: AnswerTimings): LedgerRow[] {
  const total = Math.max(timings.total_ms, 1);
  return timings.stages.map((one: TimedStage) => ({
    name: one.stage,
    says: stageSays(one.stage),
    ms: one.ms,
    start: one.start_ms,
    share: Math.min(100, (100 * one.ms) / total),
    from: Math.min(100, (100 * one.start_ms) / total),
    model: one.model ?? "",
    tokens: one.model_calls
      ? `${(one.uncached_input_tokens ?? 0).toLocaleString("en-US")} new, ${(one.cached_input_tokens ?? 0).toLocaleString("en-US")} cached`
      : "",
    inner: Boolean(one.within),
    cut: one.outcome === "cut_off",
  }));
}

export function ledgerSays(timings: AnswerTimings): string {
  const parts = [`${timeSays(timings.total_ms)} in all`];
  if (timings.first_passages_ms != null) parts.push(`passages after ${timeSays(timings.first_passages_ms)}`);
  if (timings.first_words_ms != null) parts.push(`first words after ${timeSays(timings.first_words_ms)}`);
  return parts.join(" · ");
}

export function withLate(answer: ChatAnswer, told: LateChecks): ChatAnswer {
  return {
    ...answer,
    late: told,
    ...(told.conflicts ? { conflicts: told.conflicts } : {}),
    ...(told.steps?.length ? { steps: [...(answer.steps ?? []), ...told.steps] } : {}),
    ...(told.note ? { answer: `${answer.answer}\n\n${told.note}` } : {}),
  };
}

export function stagesOf(report: SpeedReport, kind: string): { stage: string; bySurface: Record<string, SpeedStage> }[] {
  const held = new Map<string, Record<string, SpeedStage>>();
  for (const one of report.stages) {
    if (one.kind !== kind) continue;
    held.set(one.stage, { ...held.get(one.stage), [one.surface]: one });
  }
  const slowest = (row: Record<string, SpeedStage>) => Math.max(...Object.values(row).map((one) => one.p50_ms ?? 0));
  const first = (stage: string) => ["total", "first_passages", "first_words"].indexOf(stage);
  return [...held]
    .map(([stage, bySurface]) => ({ stage, bySurface }))
    .sort((a, b) => {
      const [left, right] = [first(a.stage), first(b.stage)];
      if (left >= 0 || right >= 0) return (left < 0 ? 9 : left) - (right < 0 ? 9 : right);
      return slowest(b.bySurface) - slowest(a.bySurface);
    });
}

export function surfacesOf(report: SpeedReport, kind: string): string[] {
  const order = ["ui", "api", "mcp", "a2a", "cli"];
  const seen = [...new Set(report.stages.filter((one) => one.kind === kind).map((one) => one.surface))];
  const at = (name: string) => (order.includes(name) ? order.indexOf(name) : order.length);
  return seen.sort((a, b) => at(a) - at(b) || a.localeCompare(b));
}
