import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { agents } from "../api/agents";
import type { McpInfo } from "../api/types";
import { CopyLine } from "./CopyLine";
import { Button } from "./form";

type Auth = "oauth" | "key" | "none";

const AUTH: { id: Auth; label: string; note: string }[] = [
  {
    id: "oauth",
    label: "OAuth 2.0",
    note: "The card names this region's sign-in and token addresses. The calling agent signs its user in and sends the token it gets.",
  },
  {
    id: "key",
    label: "API key",
    note: "Send a personal key (Connect API → Personal keys) as Authorization: Bearer. The agent then sees what that person may see.",
  },
  { id: "none", label: "None", note: "This region answers callers without a credential, so no header is needed." },
];

export function A2AConnect({ info, onOpenAgents }: { info: McpInfo | undefined; onOpenAgents: () => void }) {
  const page = useQuery({ queryKey: ["agents", "active"], queryFn: () => agents.page(), retry: false });
  const auth = info?.auth;
  const open = !auth || (!auth.oauth && !auth.api_token && !auth.personal_keys);
  const offered = AUTH.filter((entry) =>
    entry.id === "none" ? open : entry.id === "oauth" ? auth?.oauth : !open,
  );
  const [picked, setPicked] = useState<Auth | null>(null);
  const chosen = offered.find((entry) => entry.id === picked) ?? offered[0];
  if (page.isLoading) return <p className="muted small">Loading…</p>;
  if (page.isError) return <div className="banner banner--error">{(page.error as Error).message}</div>;
  const state = page.data!.published;
  if (!state.published) {
    return (
      <div className="section" data-testid="a2a-off">
        <h3 className="section__title">Not published yet</h3>
        <p className="muted small">
          {state.not_publishable ??
            (state.enabled
              ? "Other agents cannot reach this knowledge base until its owner publishes it."
              : "A2A is turned off for this region.")}
        </p>
        {state.can_change && state.enabled && !state.not_publishable ? (
          <Button onClick={onOpenAgents}>Open the Agents page</Button>
        ) : null}
      </div>
    );
  }
  return (
    <div data-testid="a2a-on">
      <div className="section">
        <h3 className="section__title">Agent card</h3>
        <p className="muted small">Most A2A clients need only this address.</p>
        <CopyLine command={state.endpoints.card} />
      </div>
      <div className="section">
        <h3 className="section__title">Endpoints</h3>
        <p className="muted small">JSON-RPC</p>
        <CopyLine command={state.endpoints.jsonrpc} />
        <p className="muted small">HTTP+JSON</p>
        <CopyLine command={state.endpoints.http_json} />
        <p className="muted small">Every published knowledge base the caller may open, as one agent</p>
        <CopyLine command={state.workspace_endpoints.card} />
      </div>
      <div className="section">
        <h3 className="section__title">Signing in</h3>
        <div className="tabs" role="tablist" aria-label="How the agent signs in">
          {offered.map((entry) => (
            <Button
              variant="plain"
              key={entry.id}
              type="button"
              role="tab"
              aria-selected={chosen?.id === entry.id}
              className={chosen?.id === entry.id ? "tab active" : "tab"}
              onClick={() => setPicked(entry.id)}
            >
              {entry.label}
            </Button>
          ))}
        </div>
        <p className="muted small">{chosen?.note}</p>
        <p className="small">Who may call: {state.who_may_call}</p>
      </div>
    </div>
  );
}
