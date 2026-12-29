import { loadingLabel } from "../activity/loadModel";
import type { AnswerReceipt, ChatAnswer, Citation } from "../api/types";

export type TrustTone = "plain" | "ok" | "warn" | "gap";

export interface TrustChip {
  key: "evidence" | "freshness" | "as_of" | "verified" | "disagreements" | "gap" | "index" | "coverage" | "loading";
  label: string;
  title: string;
  tone: TrustTone;
}

export const MOBILE_TRUST_CHIPS = 4;

export function captureLabel(citation: Citation): string | null {
  if (citation.attribution) return citation.attribution.label;
  if (citation.highlight) return "your highlight";
  if (citation.origin === "added") return "you added this";
  if (citation.origin === "trail" && citation.capture?.captured_at) {
    const day = new Date(citation.capture.captured_at);
    if (!Number.isNaN(day.getTime())) {
      return `you read this on ${day.toLocaleDateString(undefined, { weekday: "long", month: "short", day: "numeric" })}`;
    }
    return "you read this";
  }
  if (citation.origin === "capture") return "you saved this";
  if (citation.origin === "agent") return "an agent read this";
  return null;
}

export function ago(iso: string | null | undefined, now: number): string | null {
  if (!iso) return null;
  const at = Date.parse(iso);
  if (Number.isNaN(at)) return null;
  const seconds = Math.round((now - at) / 1000);
  if (seconds < 5) return "just now";
  if (seconds < 60) return `${seconds} s ago`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 48) return `${hours} h ago`;
  return `${Math.round(hours / 24)} d ago`;
}

export function dayLabel(instant: string | null | undefined): string {
  if (!instant) return "";
  const day = new Date(/^\d{4}-\d{2}-\d{2}$/.test(instant) ? `${instant}T00:00:00Z` : instant);
  if (Number.isNaN(day.getTime())) return instant;
  return day.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
}

export function today(now: number = Date.now()): string {
  return new Date(now).toISOString().slice(0, 10);
}

function plural(n: number, word: string): string {
  const many = /(s|sh|ch|x)$/.test(word) ? `${word}es` : `${word}s`;
  return `${n} ${n === 1 ? word : many}`;
}

export function evidence(citations: Citation[]): Citation[] {
  const used = citations.filter((citation) => citation.used);
  return used.length ? used : citations;
}

export function documentCount(citations: Citation[]): number {
  return new Set(
    citations.map((c) => `${c.source_id ?? ""}\u0000${c.relative_path ?? c.title ?? c.node_id ?? c.index}`),
  ).size;
}

const ANSWERED_BY_RETRIEVAL = new Set(["llm", "extractive", "search"]);

export function trustChips(answer: ChatAnswer, now: number): TrustChip[] {
  const chips: TrustChip[] = [];
  const used = evidence(answer.citations ?? []);
  if (answer.mode === "inventory") {
    chips.push({
      key: "index",
      label: "From the index",
      title: "Answered from what the knowledge base holds, without searching",
      tone: "plain",
    });
  } else if (used.length) {
    const documents = documentCount(used);
    chips.push({
      key: "evidence",
      label: `${plural(used.length, "passage")} · ${plural(documents, "source")}`,
      title: "The passages this answer cites, and how many documents they come from",
      tone: "plain",
    });
  } else if (ANSWERED_BY_RETRIEVAL.has(answer.mode)) {
    chips.push({
      key: "gap",
      label: "No passages found",
      title: "Retrieval returned nothing for this question: the knowledge base may not cover it",
      tone: "gap",
    });
  }
  const insufficient = answer.insufficient_evidence || answer.counts?.insufficient_evidence ||
    answer.termination_reason === "insufficient_evidence";
  if (insufficient && !chips.some((chip) => chip.key === "gap")) {
    chips.push({
      key: "gap",
      label: "Insufficient evidence",
      title: "The available evidence does not fully answer this question",
      tone: "gap",
    });
  }
  if (answer.loading?.length) {
    chips.push({
      key: "loading",
      label: loadingLabel(answer.loading),
      title: `${answer.loading.map((item) => item.source).join(", ")} had not finished loading when this was answered. Ask again for a fuller answer.`,
      tone: "warn",
    });
  }
  const behind = answer.coverage?.parts ?? [];
  if (behind.length) {
    chips.push({
      key: "coverage",
      label: answer.coverage?.meaning === "none" ? "Keyword search only" : "Partly searched",
      title: behind.map((part) => `${part.knowledge_base}: ${part.note}`).join(". "),
      tone: "warn",
    });
  }
  const missing = (answer.origins ?? []).filter((origin) => !origin.answered);
  if (missing.length) {
    chips.push({
      key: "coverage",
      label: missing.length === 1 ? `Without ${missing[0].knowledge_base}` : `Without ${missing.length} knowledge bases`,
      title: missing.map((origin) => `${origin.knowledge_base}: ${origin.detail ?? "did not answer"}`).join(". "),
      tone: "warn",
    });
  }
  const fresh = answer.freshness;
  const when = ago(fresh?.newest_visible_at, now);
  if (answer.as_of) {
    chips.push({
      key: "as_of",
      label: `As of ${dayLabel(answer.as_of.instant)}`,
      title: `Answered from what was held then, not from today's versions. ${answer.as_of.notes.join(". ")}.`,
      tone: answer.as_of.complete ? "plain" : "warn",
    });
  } else if (fresh && when) {
    chips.push({
      key: "freshness",
      label: `Indexed ${when}`,
      title: `The newest cited document${fresh.newest_path ? ` (${fresh.newest_path})` : ""} became searchable ${when}`,
      tone: "plain",
    });
  } else if (fresh || chips.length) {
    chips.push(
      fresh?.live
        ? { key: "freshness", label: "Read live", title: `${plural(fresh.live, "passage")} read from the web as asked, not yet indexed`, tone: "plain" }
        : { key: "freshness", label: "Index time unknown", title: "No cited document has a recorded index time", tone: "plain" },
    );
  }
  const verification = answer.verification;
  if (verification) {
    chips.push(
      verification.state === "verified"
        ? {
            key: "verified",
            label: `Verified by ${verification.by}`,
            title: `${verification.by} vouched for this answer`,
            tone: "ok",
          }
        : {
            key: "verified",
            label: verification.state === "expired" ? "Verification expired" : "Needs recheck",
            title: verification.reason ?? "The documents behind the vouched answer changed",
            tone: "warn",
          },
    );
  }
  const disagreements = answer.conflicts?.pairs?.length ?? 0;
  if (disagreements) {
    chips.push({
      key: "disagreements",
      label: plural(disagreements, "disagreement"),
      title: "Cited sources say different things; see below",
      tone: "warn",
    });
  }
  if (chips.length > MOBILE_TRUST_CHIPS) {
    const verified = chips.findIndex((chip) => chip.key === "verified");
    if (verified >= 0) chips.push(...chips.splice(verified, 1));
  }
  return chips;
}

export interface SettingsState {
  depth: string | null;
  sources: string[];
  path?: string | null;
  web: string;
  asOf?: string | null;
}

const DEPTH_LABELS: Record<string, string> = {
  short: "Short",
  medium: "Medium",
  long: "Detailed",
};

export type WebMode = "default" | "off" | "fallback" | "always" | "agentic";

export const WEB_CHOICES: { value: "off" | "fallback" | "always"; label: string; hint: string }[] = [
  { value: "off", label: "Off", hint: "Never read the web for this answer." },
  {
    value: "fallback",
    label: "Auto (recommended)",
    hint: "Asked only when the knowledge base cited nothing, so it costs nothing on questions your sources answer.",
  },
  { value: "always", label: "On", hint: "Read the web for every answer, beside your sources." },
];

export function webChoice(mode: WebMode): { value: WebMode; note: string | null } {
  if (mode === "agentic") {
    return { value: "always", note: "Reads the web inside every search of the answer (set in Admin → Answers and models → Web search)." };
  }
  return { value: mode, note: null };
}

export function webHint(mode: WebMode): string {
  const choice = webChoice(mode);
  if (choice.note) return choice.note;
  if (choice.value === "default") return "Using the web setting this knowledge base is configured with.";
  return WEB_CHOICES.find((c) => c.value === choice.value)?.hint ?? "";
}

export function webRequest(mode: WebMode): string | null {
  return mode === "default" ? null : mode;
}

const WEB_LABELS: Record<string, string> = {
  default: "web: default",
  fallback: "web: auto",
  always: "web: on",
  agentic: "web: on while researching",
  off: "web: off",
};

export function settingsLabel(state: SettingsState): string {
  const depth = state.depth ? (DEPTH_LABELS[state.depth] ?? state.depth) : "Auto length";
  const scope = state.path
    ? "this folder"
    : state.sources.length === 0
      ? "all sources"
      : state.sources.length === 1
        ? state.sources[0]
        : `${state.sources.length} sources`;
  const web = WEB_LABELS[state.web] ?? `web: ${state.web}`;
  const labels = [depth, scope, web];
  if (state.asOf) labels.unshift(`as of ${dayLabel(state.asOf)}`);
  return labels.join(" · ");
}

export function howSummary(answer: ChatAnswer): string {
  const parts: string[] = [];
  if (answer.workflow) parts.push(answer.workflow);
  const seconds = answer.receipt?.seconds;
  if (seconds != null) parts.push(`${seconds.toFixed(1)} s`);
  if (answer.steps?.length) parts.push(plural(answer.steps.length, "step"));
  const searches = answer.research_plan?.web.searches ?? 0;
  if (searches) parts.push(plural(searches, "web search"));
  if (answer.model) parts.push(answer.model);
  else if (answer.mode === "extractive") parts.push("no model");
  return parts.join(" · ");
}

export function receiptHeader(receipt: AnswerReceipt, citations: Citation[]): string {
  const parts = [`${receipt.seconds.toFixed(1)} s`, plural(receipt.model_calls, "model call")];
  const passages = evidence(citations).length;
  if (passages) parts.push(plural(passages, "passage"));
  if (receipt.input_tokens || receipt.output_tokens) {
    const cached = receipt.cached_share != null ? ` (${Math.round(receipt.cached_share * 100)}% cached)` : "";
    parts.push(`${receipt.input_tokens.toLocaleString("en-US")} in${cached} / ${receipt.output_tokens.toLocaleString("en-US")} out tokens`);
  }
  if (receipt.cost) parts.push(`$${receipt.cost.usd.toFixed(4)}`);
  return parts.join(" · ");
}
