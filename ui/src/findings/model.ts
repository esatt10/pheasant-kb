import type { AgentJob, Finding, FindingState } from "./api";

export const STATES: { value: FindingState; label: string; empty: string }[] = [
  { value: "proposed", label: "To review", empty: "Nothing is waiting for you." },
  { value: "needs_a_look", label: "Needs a look", empty: "Nothing has been flagged or changed underneath." },
  { value: "shared", label: "Shared", empty: "No finding has been confirmed yet." },
  { value: "rejected", label: "Rejected", empty: "Nothing has been rejected." },
  { value: "expired", label: "Expired", empty: "Nothing has expired." },
];

const KINDS: Record<string, string> = {
  dead_end: "Dead end",
  how_to: "How to",
  decision: "Decision",
  fact: "Fact",
  alias: "Changes ranking: same meaning",
  preference: "Changes ranking: prefer",
  exclusion: "Changes ranking: leave out",
};

export function kindLabel(kind: string): string {
  return KINDS[kind] ?? kind.replace(/_/g, " ").replace(/^./, (letter) => letter.toUpperCase());
}

export function whoLeft(finding: Pick<Finding, "agent" | "session" | "written_by" | "times_left">): string {
  const who = finding.agent || "An agent";
  const person = finding.written_by ? ` for ${finding.written_by}` : "";
  const session = finding.session ? `, session ${finding.session.slice(0, 12)}` : "";
  const again = finding.times_left > 1 ? `, left ${finding.times_left} times` : "";
  return `${who}${person}${session}${again}`;
}

export function jobProgress(job: Pick<AgentJob, "parts" | "done" | "closed_at" | "closed_reason">): string {
  const parts = job.parts ? `${job.done} of ${job.parts} parts done` : "No parts";
  if (!job.closed_at) return parts;
  return `${parts}, ended${job.closed_reason ? `: ${job.closed_reason}` : ""}`;
}

export function canConfirm(state: FindingState): boolean {
  return state !== "shared" && state !== "rejected";
}

export function canReject(state: FindingState): boolean {
  return state !== "rejected" && state !== "expired";
}
