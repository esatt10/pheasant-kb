import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { CostSummary, costText } from "@pheasant/ui/admin/CostSummary";
import { gtmApi } from "./api";
import { gtmLocation } from "./GtmCatalog";
import type { GtmTelemetry } from "./types";

/**
 * The Admin page's GTM tab: research runs by phase, the issues they recorded by
 * stage, the pages and model tokens they used, each catalog's companies by
 * state, and the latest runs -- from the GTM tables, so every replica shows the
 * same thing. Where the spans and metrics go is the Telemetry tab's; model cost
 * is the Usage tab's, under the gtm channel. Adapter over `GET /gtm/telemetry`.
 */

const WINDOWS = [
  [24, "Last 24 hours"],
  [168, "Last 7 days"],
  [720, "Last 30 days"],
] as const;

const count = (value: number | null | undefined) =>
  value === null || value === undefined ? "—" : value.toLocaleString();
const stamp = (value: string | number | null | undefined) =>
  value === null || value === undefined
    ? "—"
    : new Date(typeof value === "number" ? value * 1000 : value).toLocaleString();
const label = (value: string) => value.replace(/_/g, " ");

function Stat({ name, value, note }: { name: string; value: string; note?: string }) {
  return (
    <div className="stat">
      <span className="stat__value">{value}</span>
      <span className="stat__label">{name}</span>
      {note ? <span className="muted small">{note}</span> : null}
    </div>
  );
}

function Table({ head, rows, empty }: { head: string[]; rows: (string | JSX.Element)[][]; empty: string }) {
  if (!rows.length) return <p className="muted small">{empty}</p>;
  return (
    <div className="table-scroll table-scroll--cards">
      <table className="data-table data-table--cards">
        <thead><tr>{head.map((name) => <th key={name} scope="col">{name}</th>)}</tr></thead>
        <tbody>{rows.map((row, index) => (
          <tr key={index}>{row.map((cell, column) => <td key={column} data-label={head[column]}>{cell}</td>)}</tr>
        ))}</tbody>
      </table>
    </div>
  );
}

export function GtmTelemetryPanel() {
  const [hours, setHours] = useState<number>(168);
  const [companyLimit, setCompanyLimit] = useState(25);
  const data = useQuery<GtmTelemetry, Error>({
    queryKey: ["gtm-telemetry", hours],
    queryFn: () => gtmApi.gtmTelemetry(hours),
    refetchInterval: 15_000,
  });
  if (data.isLoading) return <p className="muted small">Loading GTM telemetry…</p>;
  if (data.isError && !data.data) return (
    <div className="banner banner--error" role="alert">
      <p>{data.error.message}</p>
      <button className="btn btn--small" onClick={() => void data.refetch()}>Retry</button>
    </div>
  );
  const t = data.data!;
  const issues = Object.entries(t.errors_by_stage);
  const metricLines = Object.values(t.metrics).flat();
  const tokens = t.research.input_tokens + t.research.output_tokens;
  return (
    <div className="gtm-telemetry">
      <div className="admin-toolbar">
        <select className="text-input text-input--small admin-toolbar__select" value={hours} aria-label="Period"
          onChange={(event) => setHours(Number(event.target.value))}>
          {WINDOWS.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
        </select>
        <span className="muted small">Updated {stamp(t.generated_at)} · refreshes every 15 s</span>
      </div>
      {data.isRefetchError ? (
        <p className="muted small" role="status">The last update failed. Showing telemetry from {stamp(t.generated_at)}.</p>
      ) : null}

      <section className="section">
        <h3 className="section__title">Research runs</h3>
        <div className="stat-row admin-stats">
          <Stat name="Runs" value={count(t.runs.total)} note={`${count(t.runs.complete)} complete`} />
          <Stat name="Working now" value={count(t.runs.busy)} />
          <Stat name="Paused" value={count(t.runs.paused)} />
          <Stat name="Issues recorded" value={count(issues.reduce((sum, [, n]) => sum + n, 0))} />
        </div>
        <div className="gtm-telemetry__chips">
          {Object.entries(t.runs.by_phase).map(([phase, n]) => (
            <span key={phase} className="pill">{label(phase)} · {n}</span>
          ))}
        </div>
        {t.runs.read < t.runs.total ? (
          <p className="muted small">The latest {t.runs.read} of {t.runs.total} runs are summarised below.</p>
        ) : null}
      </section>

      {t.company_costs?.length ? (
        <section className="section">
          <h3 className="section__title">Catalog model usage by company</h3>
          <p className="muted small">Usage is grouped by UTC day.</p>
          <Table head={["Company", "Catalog", "Research calls", "Description calls", "Unpriced calls", "Cost"]}
            empty="No catalog model calls in this period."
            rows={t.company_costs.slice(0, companyLimit).map((row) => [
              <Link key="company" to={gtmLocation(row.source, row.company_id)}>{row.company_id}</Link>,
              row.source, count(row.by_kind.refresh?.model_calls ?? 0),
              count(row.by_kind.describe?.model_calls ?? 0), count(row.unpriced_calls),
              costText(row.cost, t.cost?.currency),
            ])} />
          {t.company_costs.length > companyLimit ? (
            <button className="btn btn--small" onClick={() => setCompanyLimit((limit) => limit + 25)}>Show more companies</button>
          ) : null}
        </section>
      ) : null}

      <section className="section">
        <h3 className="section__title">What research used</h3>
        <div className="stat-row admin-stats">
          <Stat name="Page requests" value={count(t.research.page_requests)} />
          <Stat name="Documents kept" value={count(t.research.documents)} note={`${count(t.research.quarantined)} quarantined`} />
          <Stat name="Model calls in runs" value={count(t.research.model_calls)} note={`${count(t.research.decision_calls)} judgements`} />
          <Stat name="Tokens in runs" value={count(tokens)} note={t.research.models.join(", ") || undefined} />
        </div>
        <h4 className="gtm-telemetry__subhead">What it cost</h4>
        <CostSummary cost={t.cost} label="GTM research and catalog refreshes" />
        {t.cost?.cost_visible && t.cost.runs?.costed ? (
          <p className="muted small">
            Of that, the {t.cost.runs.costed} research {t.cost.runs.costed === 1 ? "run" : "runs"} below
            cost {costText(t.cost.runs.cost, t.cost.currency)}; the rest is catalog refreshes and
            descriptions inside syncs.
          </p>
        ) : null}
        <Table head={["Stage", "Issues"]} empty="No issues recorded in this period."
          rows={issues.map(([stage, n]) => [label(stage), count(n)])} />
      </section>

      <section className="section">
        <h3 className="section__title">Catalogs</h3>
        <Table head={["Catalog", "Companies", "Published", "Failed", "In progress", "Requested", "Due", "Last checked", "Last sync"]}
          empty="No GTM catalog is registered."
          rows={t.catalogs.map((c) => [
            c.source, count(c.companies), count(c.published), count(c.failed), count(c.in_progress),
            count(c.requested), count(c.due), stamp(c.last_checked), c.last_status ?? "—",
          ])} />
        {t.collections.length ? (
          <Table head={["Company source", "State", "Last sync", "Indexed"]} empty=""
            rows={t.collections.map((c) => [c.source, label(c.state), c.last_status ?? "—", stamp(c.last_indexed_at)])} />
        ) : null}
      </section>

      <section className="section">
        <h3 className="section__title">Recent runs</h3>
        <Table head={["Updated", "Company", "Phase", "Identity", "Pages", "Issues", "Model calls", "Tokens", ...(t.cost?.cost_visible ? ["Cost"] : [])]}
          empty="No runs in this period."
          rows={t.recent_runs.map((r) => [
            stamp(r.updated_at),
            <span key="c">{r.company || r.website || <span className="mono small">{r.run_id.slice(0, 10)}</span>}</span>,
            <span key="p">{label(r.phase)}{r.paused ? " · paused" : ""}{r.busy ? " · working" : ""}</span>,
            r.identity ?? "—", count(r.pages),
            r.errors ? `${r.errors}${r.last_issue_stage ? ` (last: ${label(r.last_issue_stage)})` : ""}` : "0",
            count(r.model_calls), count(r.tokens),
            ...(t.cost?.cost_visible ? [costText(r.cost, t.cost.currency)] : []),
          ])} />
        <p className="small"><Link to="/gtm">Open GTM</Link></p>
      </section>

      <details className="section">
        <summary className="section__title">Prometheus series ({metricLines.length})</summary>
        <pre className="gtm-telemetry__metrics mono small">{metricLines.map((m) => `${m.series} ${m.value}`).join("\n") || "No series yet."}</pre>
      </details>
    </div>
  );
}
