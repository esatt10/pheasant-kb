import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { CostSummary } from "./CostSummary";
import type {
  ExtensionTelemetry,
  TelemetryDestinationRow,
  TelemetryQuery,
  TelemetryStatus,
  TelemetryTestResult,
} from "../api/admin";

/**
 * The Admin page's Telemetry tab: where this region's traces, logs and metrics
 * go -- an OpenTelemetry collector, Application Insights (directly or through
 * Container Apps' managed agent), Prometheus, stdout -- what it records and at
 * what detail, the names a collector stores, KQL to find them, and each
 * installed extension's telemetry with a link to its own tab. Every row is
 * true of the server that answered (`answered_by`); a fleet's tiers each carry
 * their own settings. Adapter over `GET /telemetry` (MCP `get_telemetry_status`).
 */

const WINDOWS = [
  [24, "Last 24 hours"],
  [168, "Last 7 days"],
  [720, "Last 30 days"],
] as const;

const when = (stamp: number) => new Date(stamp * 1000).toLocaleString();
const percent = (fraction: number) => `${Math.round(fraction * 1000) / 10}%`;

function OnOff({ on, yes = "on", no = "off" }: { on: boolean; yes?: string; no?: string }) {
  return <span className={on ? "pill pill--ok" : "pill"}>{on ? yes : no}</span>;
}

function Copyable({ query }: { query: TelemetryQuery }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="tl-query">
      <div className="tl-query__head">
        <span className="small">{query.label}</span>
        <button
          type="button"
          className="btn btn--small btn--ghost"
          onClick={() => {
            void navigator.clipboard?.writeText(query.kql).then(() => {
              setCopied(true);
              window.setTimeout(() => setCopied(false), 1500);
            });
          }}
        >
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre className="tl-query__kql mono small">{query.kql}</pre>
    </div>
  );
}

function Destination({ row, canTest }: { row: TelemetryDestinationRow; canTest: boolean }) {
  const test = useMutation<TelemetryTestResult, Error>({
    mutationFn: () => api.testTelemetry(row.id),
  });
  const result = test.data;
  const headers = Array.isArray(row.headers) ? row.headers.join(", ") : row.headers;
  return (
    <li className={`tl-dest${row.configured ? "" : " is-off"}`}>
      <div className="tl-dest__head">
        <strong>{row.label}</strong>
        <OnOff on={row.configured} yes="connected" no="not configured" />
        <span className="muted small">{row.kind}</span>
        {canTest ? (
          <button
            type="button"
            className="btn btn--small tl-dest__test"
            onClick={() => test.mutate()}
            disabled={test.isPending}
          >
            {test.isPending ? "Testing…" : "Send a test"}
          </button>
        ) : null}
      </div>
      <div className="mono small tl-dest__where">
        {row.where}
        {row.protocol ? ` · ${row.protocol}` : ""}
        {headers ? ` · headers: ${headers}` : ""}
      </div>
      {row.id === "otlp" && row.configured ? (
        <div className="tl-facts small">
          <span>
            Exporting from this server: <OnOff on={!!row.exporting} yes="yes" no="no" />
          </span>
          <span>
            Logs: <OnOff on={!!row.log_export} yes="exported" no="not exported" />
          </span>
          <span>Traces sampled: {percent(row.sample_ratio ?? 1)}</span>
          {row.sdk_installed === false ? <span className="error">SDK not installed</span> : null}
        </div>
      ) : null}
      {row.id === "azure_monitor" && row.via ? (
        <div className="tl-facts small">
          <span>
            Through:{" "}
            {row.via === "container_apps_agent"
              ? "Container Apps' managed OpenTelemetry agent"
              : "a connection string on this container"}
          </span>
        </div>
      ) : null}
      <p className="muted small">{row.detail}</p>
      {test.error ? (
        <p className="error small" role="alert">
          {test.error.message}
        </p>
      ) : null}
      {result ? (
        <div className={`small tl-dest__result ${result.ok ? "is-ok" : "is-bad"}`} role="status">
          {result.ok ? "✓" : "✗"} {result.message}
          {result.via ? ` (${result.via})` : ""}
          {result.elapsed_ms !== undefined ? ` · ${result.elapsed_ms} ms` : ""}
          <span className="mono"> · trace {result.trace_id}</span>
          {result.query ? (
            <Copyable query={{ label: "Find this test span", kql: result.query }} />
          ) : null}
        </div>
      ) : null}
    </li>
  );
}

function ExtensionRow({
  row,
  onOpen,
}: {
  row: ExtensionTelemetry;
  onOpen?: (tab: string) => void;
}) {
  return (
    <section className="section tl-ext">
      <div className="admin-toolbar">
        <h3 className="section__title">{row.label}</h3>
        {row.admin_tab && onOpen ? (
          <div className="admin-toolbar__actions">
            <button
              type="button"
              className="btn btn--small"
              onClick={() => onOpen(`${row.id}:${row.admin_tab}`)}
            >
              Open the {row.label} tab
            </button>
          </div>
        ) : null}
      </div>
      {row.error ? (
        <div className="banner banner--error" role="alert">
          Its telemetry could not be read: {row.error}
        </div>
      ) : null}
      {row.headline?.length ? (
        <div className="stat-row admin-stats">
          {row.headline.map((stat) => (
            <div className="stat" key={stat.label}>
              <span className="stat__value">{stat.value}</span>
              <span className="stat__label">{stat.label}</span>
              {stat.note ? <span className="muted small">{stat.note}</span> : null}
            </div>
          ))}
        </div>
      ) : null}
      <CostSummary cost={row.cost} label={row.label} maxModels={4} />
      {row.signals?.length ? (
        <ul className="tl-signals">
          {row.signals.map((signal) => (
            <li key={`${signal.kind}:${signal.name}`}>
              <span className="pill">{signal.kind}</span>{" "}
              <span className="mono small">{signal.name}</span>
              <span className="muted small"> — {signal.detail}</span>
            </li>
          ))}
        </ul>
      ) : null}
      {row.queries?.length ? (
        <details>
          <summary className="small">Queries for Application Insights ({row.queries.length})</summary>
          {row.queries.map((query) => (
            <Copyable key={query.label} query={query} />
          ))}
        </details>
      ) : null}
    </section>
  );
}

export function TelemetryPanel({ onOpenTab }: { onOpenTab?: (tab: string) => void }) {
  const [hours, setHours] = useState<number>(24);
  const data = useQuery<TelemetryStatus, Error>({
    queryKey: ["telemetry", hours],
    queryFn: () => api.telemetry(hours),
    refetchInterval: 30_000,
  });
  if (data.isLoading) return <p className="muted small">Loading telemetry…</p>;
  if (data.isError) return <div className="banner banner--error">{data.error.message}</div>;
  const t = data.data!;
  const who = t.answered_by;
  const r = t.recording;
  return (
    <div className="tl-telemetry">
      <div className="admin-toolbar">
        <select
          className="text-input text-input--small admin-toolbar__select"
          value={hours}
          aria-label="Period"
          onChange={(event) => setHours(Number(event.target.value))}
        >
          {WINDOWS.map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
        <span className="muted small">
          Answered by {who.container_app || who.service_name || "this server"}
          {who.role ? ` (${who.role})` : ""} · {who.instance} · updated {when(t.generated_at)}
        </span>
      </div>
      {!t.exported_off_box ? (
        <div className="banner banner--info" role="note">
          No OpenTelemetry collector is configured on this server, so traces and logs stay in
          the process (stdout and Prometheus still work). Configure{" "}
          <span className="mono">observability.otlp_endpoint</span> or apply the Azure
          observability module to send them to Application Insights.
        </div>
      ) : null}
      {!t.addresses_shown ? (
        <div className="banner banner--info" role="note">
          Collector addresses and tests are for an operator admin (an Admin set by the
          deployment). You can see which paths are connected.
        </div>
      ) : null}

      <section className="section">
        <h3 className="section__title">Where telemetry goes</h3>
        <ul className="tl-dests">
          {t.destinations.map((row) => (
            <Destination key={row.id} row={row} canTest={t.can_test} />
          ))}
        </ul>
      </section>

      <section className="section">
        <h3 className="section__title">What is recorded</h3>
        <div className="tl-facts">
          <span>
            Service name: <span className="mono">{r.service_name}</span>
          </span>
          <span>Traces sampled: {percent(r.sample_ratio)}</span>
          <span>
            Logs over OTLP: <OnOff on={r.log_export} />
          </span>
          <span>
            Web UI events: <OnOff on={r.ui_events} />
          </span>
          <span>
            Interaction ledger: <OnOff on={r.interaction_ledger} />
          </span>
          <span>
            Retrieval stage digest:{" "}
            {r.stage_sample_rate ? percent(r.stage_sample_rate) : <OnOff on={false} />}
          </span>
          <span>
            Usage metering: <OnOff on={r.usage_metering} />
          </span>
        </div>
        <ul className="tl-signals">
          {t.signals.map((signal) => (
            <li key={`${signal.kind}:${signal.name}`}>
              <span className="pill">{signal.kind}</span>{" "}
              <span className="mono small">{signal.name}</span>
              <span className="muted small"> — {signal.detail}</span>
            </li>
          ))}
        </ul>
      </section>

      {t.extensions.map((row) => (
        <ExtensionRow key={row.id} row={row} onOpen={onOpenTab} />
      ))}

      <details className="section">
        <summary className="section__title">Queries for Application Insights ({t.queries.length})</summary>
        <p className="muted small">
          Run these in the Log Analytics workspace (AppRequests, AppDependencies, AppTraces);
          Application Insights&apos; own editor calls the tables requests, dependencies and
          traces. A trace id shown anywhere in Pheasant is the OperationId there.
        </p>
        {t.queries.map((query) => (
          <Copyable key={query.label} query={query} />
        ))}
      </details>
    </div>
  );
}
