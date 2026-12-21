export type ProviderChoice = "searxng" | "exa_first" | "searxng_first" | "exa";

export interface ExaStatusLike {
  connected: boolean;
  connection: string;
  spent_dollars: number;
  cap_dollars: number | null;
  workspace_spent_dollars?: number;
  workspace_cap_dollars?: number | null;
  over_cap: boolean;
}

export interface ProviderData {
  connected: boolean;
  key: string;
  providers: string[];
  searxng?: boolean;
  exa?: ExaStatusLike;
}

export function dollars(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "unknown";
  if (value !== 0 && Math.abs(value) < 0.01) return `$${value.toFixed(4)}`;
  return `$${value.toFixed(2)}`;
}

export function providerChoice(providers: string[]): ProviderChoice {
  const order = providers.filter((p) => p === "exa" || p === "searxng");
  if (order[0] === "exa") return order.includes("searxng") ? "exa_first" : "exa";
  if (order[0] === "searxng" && order.includes("exa")) return "searxng_first";
  return "searxng";
}

export function providersFor(choice: ProviderChoice): string[] {
  if (choice === "exa_first") return ["exa", "searxng"];
  if (choice === "searxng_first") return ["searxng", "exa"];
  if (choice === "exa") return ["exa"];
  return ["searxng"];
}

export function capLine(status: ExaStatusLike | undefined): string {
  if (!status) return "Exa spend is not available.";
  const spent = `${dollars(status.spent_dollars)} spent on Exa this month`;
  if (status.cap_dollars === null || status.cap_dollars === undefined) {
    return `${spent}, no cap for this knowledge base.`;
  }
  if (status.over_cap) return `${spent}, over the ${dollars(status.cap_dollars)} cap.`;
  return `${spent} of the ${dollars(status.cap_dollars)} cap.`;
}

export function callOutcome(call: { outcome: string }): { label: string; tone: "ok" | "warn" | "error" } {
  const outcome = call.outcome || "unknown";
  if (outcome === "ok") return { label: "ok", tone: "ok" };
  if (outcome === "capped") return { label: "capped", tone: "warn" };
  return { label: outcome.replace(/_/g, " "), tone: "error" };
}

export function missingProviderNote(data: ProviderData): string | null {
  const exa = Boolean(data.exa?.connected);
  const searxng = data.searxng ?? (data.connected && !(exa && !data.providers.includes("searxng")));
  const wantsExa = data.providers.includes("exa");
  const wantsSearxng = data.providers.includes("searxng");
  if (!exa && !searxng) {
    return `No web search service is connected yet. Set ${data.key} to a SearXNG instance, or add the Exa connection ${data.exa?.connection ?? "exa"} in Sources > Connections.`;
  }
  if (wantsExa && !exa) {
    return `Exa is not connected. Add the connection ${data.exa?.connection ?? "exa"} in Sources > Connections; until then searches use SearXNG.`;
  }
  if (wantsSearxng && !searxng) {
    return `SearXNG is not set. Set ${data.key} to a SearXNG instance; until then searches use Exa only.`;
  }
  return null;
}
