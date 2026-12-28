export type ProposalStatus = "pending" | "admitted" | "rejected" | "expired";

export interface Proposal {
  id: string;
  rule_id: string;
  kind: string;
  text: string;
  status: ProposalStatus;
  evidence_json: string | null;
  observations: number;
  sessions: number;
  last_seen: string;
  admitted_by: string | null;
  decided_at: string | null;
}

export const STATUSES: { value: ProposalStatus; label: string; empty: string }[] = [
  { value: "pending", label: "To review", empty: "Nothing is waiting for you." },
  { value: "admitted", label: "Accepted", empty: "No proposed record has been accepted yet." },
  { value: "rejected", label: "Rejected", empty: "Nothing has been rejected." },
  { value: "expired", label: "Expired", empty: "Nothing has expired." },
];

function basis(proposal: Pick<Proposal, "evidence_json">): Record<string, unknown> {
  try {
    const read: unknown = JSON.parse(proposal.evidence_json || "{}");
    return read && typeof read === "object" ? (read as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

export function inWords(proposal: Pick<Proposal, "kind" | "text" | "evidence_json">): { what: string; effect: string } {
  const { token, target, prefix, query } = basis(proposal);
  if (proposal.kind === "alias" && token && target) {
    return {
      what: `“${token}” means “${target}”`,
      effect: `Searches for “${token}” will also look for “${target}”.`,
    };
  }
  if (proposal.kind === "preference" && token && prefix) {
    return {
      what: `Questions about “${token}” are answered in ${prefix}`,
      effect: `Searches for “${token}” will rank documents in ${prefix} higher.`,
    };
  }
  if (query) {
    return {
      what: `Nothing here answers “${query}”`,
      effect: "Search and answers will be able to say this is a known gap.",
    };
  }
  return { what: proposal.text, effect: "Search and answers will be able to use this record." };
}

const count = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

export function howOften(proposal: Pick<Proposal, "observations" | "sessions" | "last_seen">): string {
  const day = proposal.last_seen.slice(0, 10);
  return `Asked ${count(proposal.observations, "time")} in ${count(proposal.sessions, "session")}${day ? `, last on ${day}` : ""}`;
}

export function missing(named: number, found: number): string | null {
  if (found >= named) return null;
  if (!found) return "The questions behind this are no longer kept.";
  return `${count(named - found, "more question is", "more questions are")} no longer kept.`;
}
