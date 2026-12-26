import type { AgentPublication, AskedAgent } from "../api/agents";

export const MODE_LABEL: Record<AskedAgent["mode"], string> = {
  live: "Ask only, keep nothing",
  keep_cited: "Keep the replies an answer cites",
  sync_selected: "Keep chosen replies and ask again on a schedule",
};

export function duration(ms: number | null | undefined): string {
  if (ms == null) return "–";
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
}

export function weekLine(week: AgentPublication["last_7_days"]): string {
  if (!week || !week.tasks) return "No tasks in the last 7 days";
  const tasks = `${week.tasks} task${week.tasks === 1 ? "" : "s"}`;
  return `${tasks} · p95 ${duration(week.p95_ms)} · ${week.refused} refused`;
}

export function publicationPill(state: AgentPublication): { label: string; tone: string } {
  if (state.published) return { label: "On", tone: "pill--accent" };
  if (!state.enabled) return { label: "Off for this region", tone: "" };
  return { label: state.not_publishable ? "Cannot be published" : "Off", tone: "" };
}

export function cardPill(agent: AskedAgent): { label: string; tone: string } {
  if (!agent.agent) return { label: "Card not read yet", tone: "" };
  if (agent.agent.status === "quarantined") {
    return { label: "Card held for review", tone: "pill--warn" };
  }
  return { label: "Card checked", tone: "pill--accent" };
}

export function taskState(state: string): string {
  const words = state.replace(/^TASK_STATE_/, "").replace(/_/g, " ").toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function agentName(address: string): string {
  try {
    const host = new URL(address.trim()).hostname.replace(/^www\./, "");
    return host.split(".")[0].replace(/[^a-z0-9-]+/gi, "-").toLowerCase();
  } catch {
    return "";
  }
}
