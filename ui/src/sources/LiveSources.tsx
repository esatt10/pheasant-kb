import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { LiveSourceList, LiveSourceRow } from "../api/types";
import { Button, Checkbox, Field, Select, TextInput } from "../components/form";

export function useLiveSources() {
  return useQuery<LiveSourceList>({ queryKey: ["live-sources"], queryFn: api.liveSources, staleTime: 15_000 });
}

const MODES: { id: LiveSourceRow["mode"]; label: string }[] = [
  { id: "live", label: "Ask only, keep nothing" },
  { id: "keep_cited", label: "Ask, and keep what I choose" },
  { id: "sync_selected", label: "Keep what I choose, and refresh it" },
];

function callsLine(row: LiveSourceRow): string {
  const calls = row.calls;
  if (!calls || !calls.calls_24h) return "No calls in the last day";
  const failed = Object.entries(calls.outcomes_24h)
    .filter(([outcome]) => outcome !== "ok" && outcome !== "empty")
    .reduce((sum, [, count]) => sum + count, 0);
  const mean = calls.mean_ms_24h != null ? `, ${Math.round(calls.mean_ms_24h)} ms on average` : "";
  return `${calls.calls_24h} call${calls.calls_24h === 1 ? "" : "s"} in the last day${mean}${
    failed ? `, ${failed} failed` : ""
  }`;
}

export function LiveSourcesPanel() {
  const queryClient = useQueryClient();
  const live = useLiveSources();
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState("");
  const [endpoint, setEndpoint] = useState("");
  const [key, setKey] = useState("");
  const [mode, setMode] = useState<LiveSourceRow["mode"]>("keep_cited");
  const [authMode, setAuthMode] = useState<"shared" | "delegated">("shared");
  const [error, setError] = useState<string | null>(null);
  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ["live-sources"] });
    queryClient.invalidateQueries({ queryKey: ["sources"] });
    queryClient.invalidateQueries({ queryKey: ["assistant-status"] });
  };
  const register = useMutation({
    mutationFn: () =>
      api.registerLiveSource({
        name: name.trim(),
        endpoint: endpoint.trim(),
        key: key.trim().replace(/^@/, "") || null,
        live: { mode, auth_mode: authMode } as unknown as { mode: LiveSourceRow["mode"] },
      }),
    onSuccess: () => {
      setName("");
      setEndpoint("");
      setKey("");
      setAdding(false);
      setError(null);
      refresh();
    },
    onError: (err) => setError((err as Error).message),
  });
  const settings = useMutation({
    mutationFn: (changes: { enabled?: boolean; default?: "include" | "exclude" }) => api.updateLiveSettings(changes),
    onSuccess: refresh,
    onError: (err) => setError((err as Error).message),
  });

  const data = live.data;
  return (
    <section className="connections live-sources" aria-labelledby="live-sources-heading">
      <h2 id="live-sources-heading">Live sources</h2>
      <p className="muted small">
        Systems asked at question time, like Linear's MCP server, instead of being copied in. Each
        gets an @key: start a question with it to search that source alone.
      </p>
      {error ? (
        <div className="banner banner--error" role="status">
          <span>{error}</span>{" "}
          <Button variant="ghost" size="small" onClick={() => setError(null)}>
            Dismiss
          </Button>
        </div>
      ) : null}
      {data ? (
        <div className="button-row live-sources__switch">
          <Checkbox
            label="live sources on"
            className="composer__memory live-toggle"
            title="Turn every live source on or off for this region"
            data-permission="settings.manage"
            checked={data.enabled}
            disabled={settings.isPending}
            onChange={(event) => settings.mutate({ enabled: event.target.checked })}
          />
          <Checkbox
            label="ask them on every question"
            className="composer__memory live-toggle"
            title="Whether a question with no @key asks the live sources too"
            data-permission="settings.manage"
            checked={data.default === "include"}
            disabled={settings.isPending || !data.enabled}
            onChange={(event) => settings.mutate({ default: event.target.checked ? "include" : "exclude" })}
          />
        </div>
      ) : null}
      {data?.sources.length ? (
        <ul className="connection-list">
          {data.sources.map((row) => (
            <li key={row.name} className="connection-card">
              <span>
                <strong>{row.name}</strong> <code>{row.key}</code>{" "}
                <span className="muted small">
                  {row.adapter === "mcp" ? "MCP server" : "search API"} ·{" "}
                  {MODES.find((m) => m.id === row.mode)?.label ?? row.mode}
                </span>
              </span>
              <span className="muted small">
                {row.endpoint ?? ""} · {callsLine(row)}
              </span>
            </li>
          ))}
        </ul>
      ) : data ? (
        <p className="muted small">No live sources yet.</p>
      ) : null}
      {adding ? (
        <form
          className="connect-form"
          onSubmit={(event) => {
            event.preventDefault();
            if (name.trim() && endpoint.trim()) register.mutate();
          }}
        >
          <Field className="field" label="Name">
            <TextInput plain value={name} onChange={(event) => setName(event.target.value)} placeholder="linear" required />
          </Field>
          <Field className="field" label="Address">
            <TextInput plain
              value={endpoint}
              onChange={(event) => setEndpoint(event.target.value)}
              placeholder="https://mcp.linear.app/mcp"
              required
            />
          </Field>
          <Field className="field" label="@key (optional)">
            <TextInput plain value={key} onChange={(event) => setKey(event.target.value)} placeholder="made from the name" />
          </Field>
          <Field className="field" label="What to keep">
            <Select plain value={mode} onChange={(event) => setMode(event.target.value as LiveSourceRow["mode"])}>
              {MODES.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.label}
                </option>
              ))}
            </Select>
          </Field>
          <Field className="field" label="Credentials">
            <Select plain value={authMode} onChange={(event) => setAuthMode(event.target.value as "shared" | "delegated")}>
              <option value="shared">Shared region connection</option>
              <option value="delegated">Delegated per-user account</option>
            </Select>
          </Field>
          <span className="button-row">
            <Button variant="primary" size="small" type="submit" disabled={register.isPending}>
              {register.isPending ? "Checking…" : "Add live source"}
            </Button>
            <Button variant="ghost" size="small" onClick={() => setAdding(false)}>
              Cancel
            </Button>
          </span>
        </form>
      ) : (
        <Button size="small" data-permission="sources.manage" onClick={() => setAdding(true)}>
          + Add live source
        </Button>
      )}
    </section>
  );
}
