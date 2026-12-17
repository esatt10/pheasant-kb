/**
 * What the chrome around an answer says, as pure functions: the trust line
 * above it, the answer-settings chip under the composer, and the summary of
 * "How this was answered". Kept free of React so `ui/tests` can hold them.
 */

import type { ChatAnswer, Citation } from "../api/types";

export type TrustTone = "plain" | "ok" | "warn" | "gap";

export interface TrustChip {
  key: "evidence" | "freshness" | "verified" | "disagreements" | "gap" | "index";
  label: string;
  title: string;
  tone: TrustTone;
}

/** At most this many chips on a phone; the rest wait in "How this was answered". */
export const MOBILE_TRUST_CHIPS = 4;

/** "12 s ago", "4 min ago", "3 h ago", "5 d ago"; "just now" for a clock ahead of ours. */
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

function plural(n: number, word: string): string {
  const many = /(s|sh|ch|x)$/.test(word) ? `${word}es` : `${word}s`;
  return `${n} ${n === 1 ? word : many}`;
}

/** The citations the answer used, else every one it was given. */
export function evidence(citations: Citation[]): Citation[] {
  const used = citations.filter((citation) => citation.used);
  return used.length ? used : citations;
}

/** Distinct documents among ``citations``. */
export function documentCount(citations: Citation[]): number {
  return new Set(
    citations.map((c) => `${c.source_id ?? ""}\u0000${c.relative_path ?? c.title ?? c.node_id ?? c.index}`),
  ).size;
}

const ANSWERED_BY_RETRIEVAL = new Set(["llm", "extractive", "search"]);

/**
 * The chips above an answer, in the order they matter: what it rests on, how
 * fresh that is, who vouched for it, where its sources disagree. Keep explicit gaps visible even with partial citations.
 */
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
  const fresh = answer.freshness;
  const when = ago(fresh?.newest_visible_at, now);
  if (fresh && when) {
    chips.push({
      key: "freshness",
      label: `Indexed ${when}`,
      title: `The newest cited document${fresh.newest_path ? ` (${fresh.newest_path})` : ""} became searchable ${when}`,
      tone: "plain",
    });
  } else if (fresh || chips.length) {
    // Cited, but nothing cited is in the index yet: say so rather than go quiet.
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
  // On narrow screens keep a disagreement visible ahead of verification.
  if (chips.length > MOBILE_TRUST_CHIPS) {
    const verified = chips.findIndex((chip) => chip.key === "verified");
    if (verified >= 0) chips.push(...chips.splice(verified, 1));
  }
  return chips;
}

export interface SettingsState {
  depth: string | null;
  /** Sources the next answer is scoped to; empty for all. */
  sources: string[];
  /** A folder or file scope, when one is set. */
  path?: string | null;
  web: string;
  /** The answering model's routing, or `null` for the region's default. */
  model: string | null;
}

const DEPTH_LABELS: Record<string, string> = {
  short: "Short",
  medium: "Medium",
  long: "Detailed",
};

const WEB_LABELS: Record<string, string> = {
  auto: "web: default",
  fallback: "web if needed",
  always: "web always",
  agentic: "web while researching",
  off: "no web",
};

/** The settings chip's label: length · scope · web · model, defaults included. */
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
  const model = state.model ?? "default model";
  return [depth, scope, web, model].join(" · ");
}

/** One line for the collapsed "How this was answered". */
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
