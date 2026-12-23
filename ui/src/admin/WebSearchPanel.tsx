import { useState } from "react";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import type { ExaCall, WebSearchWorkspace } from "../api/types";
import { Button, Checkbox, Select, TextInput } from "../components/form";
import { callOutcome, dollars } from "./exaUsage";

const FEATURES = ["answer", "agentic", "search", "gtm", "similar", "page_history", "webset_preview", "webset_sync", "connection_check"];
const DAYS = [1, 7, 30, 90];

export function RowsTable({ head, rows, empty }: { head: string[]; rows: React.ReactNode[][]; empty: string }) {
  if (!rows.length) return <p className="muted small">{empty}</p>;
  return (
    <div className="table-scroll">
      <table className="data-table">
        <thead>
          <tr>
            {head.map((name) => (
              <th key={name}>{name}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={index}>
              {row.map((cell, column) => (
                <td key={column}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function WebSearchPanel() {
  return (
    <>
      <WorkspaceCard />
      <SpendCard />
      <CallLog />
    </>
  );
}

function WorkspaceCard() {
  const queryClient = useQueryClient();
  const workspace = useQuery({ queryKey: ["web-search-workspace"], queryFn: () => api.webSearchWorkspace() });
  const change = useMutation({
    mutationFn: (body: Partial<WebSearchWorkspace["settings"]>) => api.configureWebSearchWorkspace(body),
    onSuccess: (data) => {
      queryClient.setQueryData(["web-search-workspace"], data);
      void queryClient.invalidateQueries({ queryKey: ["web-research"] });
    },
  });
  if (workspace.isLoading) return <p className="muted small">Loading…</p>;
  if (workspace.isError) return <div className="banner banner--error">{(workspace.error as Error).message}</div>;
  const data = workspace.data!;
  const { settings, connection } = data;
  const enabled = new Set(settings.exa_features);
  const toggle = (feature: string, on: boolean) => {
    const next = data.features.filter((name) => (name === feature ? on : enabled.has(name)));
    change.mutate({ exa_features: next });
  };
  return (
    <section className="section controls-card" aria-labelledby="web-search-title">
      <div className="controls-card__head">
        <h2 className="section__title" id="web-search-title">
          Exa for this workspace
        </h2>
        <span className={`pill ${connection.connected ? "pill--accent" : ""}`}>
          {connection.connected ? "Connected" : "Not connected"}
        </span>
      </div>
      <p className="muted small">
        Exa uses the <code>{connection.name}</code> connection
        {connection.checked ? `, checked ${new Date(connection.checked).toLocaleString()}` : ""}
        {connection.detail ? ` (${connection.detail})` : ""}. Add or check it in{" "}
        <Link to="/sources">Sources &gt; Connections</Link>. Each knowledge base picks its providers under Web
        research.
      </p>
      {change.isError ? <div className="banner banner--error">{(change.error as Error).message}</div> : null}
      <fieldset className="controls-card__form" disabled={change.isPending}>
        <legend className="muted small">Workspace limits</legend>
        <label className="small">
          Workspace monthly Exa cap in dollars{" "}
          <TextInput
            type="number"
            min={0}
            step="0.01"
            defaultValue={settings.exa_workspace_monthly_cap_dollars ?? ""}
            key={String(settings.exa_workspace_monthly_cap_dollars)}
            onBlur={(event) => {
              const text = event.target.value.trim();
              const next = text === "" ? null : Number(text);
              if (next !== settings.exa_workspace_monthly_cap_dollars)
                change.mutate({ exa_workspace_monthly_cap_dollars: next });
            }}
          />
        </label>
        {data.features.map((feature) => (
          <label key={feature} className="small">
            <Checkbox checked={enabled.has(feature)} onChange={(event) => toggle(feature, event.target.checked)} />{" "}
            Exa for {feature}
          </label>
        ))}
      </fieldset>
    </section>
  );
}

function SpendCard() {
  const [days, setDays] = useState(30);
  const spend = useQuery({ queryKey: ["exa-spend", days], queryFn: () => api.exaSpend(days) });
  if (spend.isLoading) return <p className="muted small">Loading…</p>;
  if (spend.isError) return <div className="banner banner--error">{(spend.error as Error).message}</div>;
  const data = spend.data!;
  return (
    <section className="section controls-card" aria-labelledby="exa-spend-title">
      <div className="controls-card__head">
        <h2 className="section__title" id="exa-spend-title">
          Exa spend
        </h2>
        <Select value={String(days)} onChange={(event) => setDays(Number(event.target.value))}>
          {DAYS.map((value) => (
            <option key={value} value={value}>
              Last {value} days
            </option>
          ))}
        </Select>
      </div>
      <p className="small">
        {data.totals.calls} calls, {data.totals.results} results, {dollars(data.totals.cost_dollars)} spent
        {data.totals.estimated_dollars ? ` (${dollars(data.totals.estimated_dollars)} estimated)` : ""},{" "}
        {data.totals.failed} failed.
      </p>
      <RowsTable
        head={["Knowledge base", "Cost", `Month ${data.month}`, "Cap", "Over cap"]}
        empty="No Exa calls in this window."
        rows={data.by_knowledge_base.map((row) => [
          row.knowledge_base || "connection checks",
          dollars(row.cost_dollars),
          row.month_cost_dollars === null ? "" : dollars(row.month_cost_dollars),
          row.cap_dollars === null ? "no cap" : dollars(row.cap_dollars),
          row.over_cap ? "yes" : "no",
        ])}
      />
      {data.by_workspace.length > 1 ? (
        <RowsTable
          head={["Workspace", "Calls", "Cost", "Failed"]}
          empty="No workspaces."
          rows={data.by_workspace.map((row) => [row.workspace, row.calls, dollars(row.cost_dollars), row.failed])}
        />
      ) : null}
    </section>
  );
}

function CallLog() {
  const [knowledgeBase, setKnowledgeBase] = useState("");
  const [feature, setFeature] = useState("");
  const [days, setDays] = useState(30);
  const calls = useInfiniteQuery({
    queryKey: ["exa-calls", knowledgeBase, feature, days],
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) =>
      api.exaCalls({
        knowledge_base: knowledgeBase || undefined,
        feature: feature || undefined,
        days,
        before: pageParam,
      }),
    getNextPageParam: (page) => page.next ?? undefined,
  });
  const rows: ExaCall[] = calls.data?.pages.flatMap((page) => page.calls) ?? [];
  return (
    <section className="section controls-card" aria-labelledby="exa-calls-title">
      <div className="controls-card__head">
        <h2 className="section__title" id="exa-calls-title">
          Exa queries
        </h2>
      </div>
      <div className="controls-card__form">
        <label className="small">
          Knowledge base{" "}
          <TextInput value={knowledgeBase} placeholder="all" onChange={(event) => setKnowledgeBase(event.target.value)} />
        </label>
        <label className="small">
          Feature{" "}
          <Select value={feature} onChange={(event) => setFeature(event.target.value)}>
            <option value="">all</option>
            {FEATURES.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </Select>
        </label>
        <label className="small">
          Window{" "}
          <Select value={String(days)} onChange={(event) => setDays(Number(event.target.value))}>
            {DAYS.map((value) => (
              <option key={value} value={value}>
                Last {value} days
              </option>
            ))}
          </Select>
        </label>
      </div>
      {calls.isError ? <div className="banner banner--error">{(calls.error as Error).message}</div> : null}
      {calls.isLoading ? (
        <p className="muted small">Loading…</p>
      ) : (
        <RowsTable
          head={["Time", "Knowledge base", "Feature", "Query", "Type", "Results", "Cost", "Latency", "Outcome"]}
          empty="No Exa queries match."
          rows={rows.map((call) => {
            const outcome = callOutcome(call);
            return [
              new Date(call.at).toLocaleString(),
              call.knowledge_base || "connection check",
              call.feature,
              call.redacted ? <span className="muted">private knowledge base</span> : call.query ?? "",
              call.resolved_type ?? call.search_type ?? "",
              call.results ?? "",
              dollars(call.cost_dollars),
              call.latency_ms === null ? "" : `${call.latency_ms} ms`,
              <span className={outcome.tone === "ok" ? "pill" : outcome.tone === "warn" ? "pill pill--warn" : "pill pill--danger"}>
                {outcome.label}
              </span>,
            ];
          })}
        />
      )}
      {calls.hasNextPage ? (
        <Button disabled={calls.isFetchingNextPage} onClick={() => void calls.fetchNextPage()}>
          Load more
        </Button>
      ) : null}
    </section>
  );
}
