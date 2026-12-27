import type { CheckedAddress, LoadCoverage, LoadingSource, LoadReceipt, LoadStage, LoadWait } from "../api/types";

export interface LoadItem {
  source: string;
  coverage: LoadCoverage;
  waiting_for: LoadWait | null;
}

export function span(seconds: number): string {
  if (seconds < 90) return `${Math.max(1, Math.round(seconds))} s`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} min`;
  return `${(seconds / 3600).toFixed(1)} h`;
}

export function range(value: { low: number; high: number } | null | undefined): string | null {
  if (!value) return null;
  const [low, high] = [span(value.low), span(value.high)];
  if (low === high) return `about ${low}`;
  const [from, unit] = low.split(" ");
  return high.endsWith(` ${unit}`) ? `${from}–${high}` : `${low} – ${high}`;
}

export function loadItems(
  items: readonly { source: string | null; coverage?: LoadCoverage | null; waiting_for?: LoadWait | null }[],
): LoadItem[] {
  const seen = new Map<string, LoadItem>();
  for (const item of items) {
    if (!item.source || !item.coverage || seen.has(item.source)) continue;
    seen.set(item.source, { source: item.source, coverage: item.coverage, waiting_for: item.waiting_for ?? null });
  }
  return [...seen.values()].filter((item) => !finished(item.coverage));
}

export function finished(coverage: LoadCoverage): boolean {
  return coverage.words.state === "ready" && ["ready", "off"].includes(coverage.meaning.state) && coverage.links.state === "ready";
}

export function askable(coverage: LoadCoverage): boolean {
  return coverage.words.state === "ready" && ["ready", "off"].includes(coverage.meaning.state);
}

export function stillDismissed(dismissed: string[], loading: readonly LoadItem[]): string[] {
  const kept = dismissed.filter((name) => loading.some((item) => item.source === name));
  return kept.length === dismissed.length ? dismissed : kept;
}

export function barText(loading: readonly LoadItem[]): string {
  if (loading.length === 1) return headline(loading[0]);
  return `${loading.length} sources are still loading. You can ask about what has been read so far.`;
}

export function headline(item: LoadItem): string {
  const { words, meaning, links } = item.coverage;
  if (words.state !== "ready") {
    if (words.documents) return `You can ask about the ${words.documents.toLocaleString("en-US")} documents read so far.`;
    return item.waiting_for ? `Nothing to ask about yet: ${item.waiting_for.detail}.` : "Nothing to ask about yet. The first documents are being read.";
  }
  if (meaning.state === "paused") return "You can ask about all of it by words. Matching by meaning is paused.";
  if (meaning.state === "loading") return "You can ask about all of it by words now. Matching by meaning is catching up.";
  if (links.state !== "ready") return "You can ask about all of it. Links to your other sources are still being drawn.";
  return "Everything is ready to ask about.";
}

export function stageText(stage: LoadStage): string {
  if (stage.state === "ready") return "Ready";
  if (stage.state === "off") return "Off";
  if (stage.state === "paused") return "Paused";
  if (stage.state === "waiting") return "Waiting";
  const left = stage.slow ? "longer than usual" : range(stage.remaining_seconds);
  return [stage.percent === null ? "In progress" : `${stage.percent}%`, stage.slow ? left : left && `${left} left`].filter(Boolean).join(" · ");
}

export function waitText(wait: LoadWait | null): string | null {
  if (!wait) return null;
  const named = wait.source ? `waiting for ${wait.source} to finish` : wait.detail;
  return `${named[0].toUpperCase()}${named.slice(1)}.${wait.fix ? ` ${wait.fix}` : ""}`;
}

export function loadingLabel(loading: LoadingSource[]): string {
  const words = Math.min(...loading.map((item) => item.coverage.words.percent ?? 0));
  const meanings = loading.map((item) => item.coverage.meaning).filter((stage) => stage.state !== "off");
  const parts = [words >= 100 ? "all by words" : `${words}% by words`];
  if (meanings.length) parts.push(`${Math.min(...meanings.map((stage) => stage.percent ?? 0))}% by meaning`);
  return `Still loading: ${parts.join(", ")}`;
}

export function money(value: number | null | undefined): string | null {
  if (value === null || value === undefined) return null;
  if (value === 0) return "no cost";
  return value < 0.01 ? "under $0.01" : `about $${value.toFixed(2)}`;
}

export function addressText(one: CheckedAddress): string {
  if (!one.readable || one.unchecked) return one.message ?? "It could not be read.";
  if (one.files === null) return "Readable. Its size is not known until it is read.";
  const parts = [`${one.files.toLocaleString("en-US")} ${one.files === 1 ? "file" : "files"}`];
  if (one.estimate) {
    parts.push(`by words in ${range(one.estimate.words_seconds)}`);
    if (one.estimate.meaning_seconds) {
      parts.push(`by meaning in ${range(one.estimate.meaning_seconds)}`);
      const cost = money(one.estimate.cost.meaning);
      if (cost) parts.push(cost);
    }
  }
  return parts.join(" · ");
}

export function receiptText(receipt: LoadReceipt): string {
  const parts = [`${receipt.documents.toLocaleString("en-US")} documents, ${receipt.passages.toLocaleString("en-US")} passages`];
  if (receipt.words_seconds !== null) parts.push(`words in ${span(receipt.words_seconds)}`);
  if (receipt.meaning_seconds !== null) parts.push(`meaning in ${span(receipt.meaning_seconds)}`);
  if (receipt.cost_at_most) parts.push(`at most $${receipt.cost_at_most < 0.01 ? "0.01" : receipt.cost_at_most.toFixed(2)}`);
  parts.push(receipt.left_out ? `${receipt.left_out} left out` : "nothing left out");
  return parts.join(" · ");
}
