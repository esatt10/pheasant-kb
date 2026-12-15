import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { StageTiming } from "../api/types";
import { ago } from "../chat/trustModel";
import { duration } from "./timingFormat";

const WINDOWS = [
  { hours: 1, label: "Last hour" },
  { hours: 24, label: "Last 24 hours" },
  { hours: 168, label: "Last 7 days" },
];

function Cell({ stage }: { stage?: StageTiming }) {
  return <td className="num">{stage && stage.count ? duration(stage.p50) : "—"}</td>;
}

/**
 * How long a change takes to become searchable: p50/p95/p99 per stage for
 * the knowledge base, then per source, then the latest documents. Read from
 * one row per committed document (`GET /indexing/timings`).
 */
export function IndexingTimings() {
  const [hours, setHours] = useState(24);
  const timings = useQuery({
    queryKey: ["indexing-timings", hours],
    queryFn: () => api.indexingTimings(hours, 15),
    refetchInterval: 15_000,
  });
  const data = timings.data;
  const now = Date.now();
  return (
    <section className="activity__group timings" aria-label="Indexing times">
      <div className="timings__head">
        <h2 className="activity__group-title">Change to searchable</h2>
        <div className="chip-row" role="group" aria-label="Window">
          {WINDOWS.map((window) => (
            <button
              key={window.hours}
              type="button"
              className={`chip${hours === window.hours ? " chip--active" : ""}`}
              aria-pressed={hours === window.hours}
              onClick={() => setHours(window.hours)}
            >
              {window.label}
            </button>
          ))}
        </div>
      </div>
      {timings.isError ? <p className="error small">{(timings.error as Error).message}</p> : null}
      {!data ? (
        <span className="spinner" />
      ) : data.documents === 0 ? (
        <p className="muted">No documents were committed in this window.</p>
      ) : (
        <>
          <p className="muted small">
            {data.documents.toLocaleString()} document{data.documents === 1 ? "" : "s"} committed
            {data.last_visible_at ? `, the latest searchable ${ago(data.last_visible_at, now)}` : ""}.
          </p>
          <table className="timings__table">
            <thead>
              <tr>
                <th>Stage</th>
                <th className="num">p50</th>
                <th className="num">p95</th>
                <th className="num">p99</th>
                <th className="num">Documents</th>
              </tr>
            </thead>
            <tbody>
              {data.stage_order.map((key) => {
                const stage = data.stages[key];
                if (!stage) return null;
                return (
                  <tr key={key} className={key === "total_ms" ? "timings__total" : undefined}>
                    <td>{stage.label}</td>
                    <td className="num">{duration(stage.p50)}</td>
                    <td className="num">{duration(stage.p95)}</td>
                    <td className="num">{duration(stage.p99)}</td>
                    <td className="num">{stage.count ? stage.count.toLocaleString() : "—"}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>

          <h3 className="timings__sub">By source (p50)</h3>
          <div className="timings__scroll">
            <table className="timings__table">
              <thead>
                <tr>
                  <th>Source</th>
                  <th className="num">Documents</th>
                  <th className="num">Queued</th>
                  <th className="num">Lane wait</th>
                  <th className="num">Prepare</th>
                  <th className="num">Commit</th>
                  <th className="num">To searchable</th>
                  <th className="num">Total p95</th>
                </tr>
              </thead>
              <tbody>
                {data.sources.map((row) => (
                  <tr key={row.source}>
                    <td>{row.source}</td>
                    <td className="num">{row.documents.toLocaleString()}</td>
                    <Cell stage={row.stages.queue_ms} />
                    <Cell stage={row.stages.lane_wait_ms} />
                    <Cell stage={row.stages.prepare_ms} />
                    <Cell stage={row.stages.commit_ms} />
                    <Cell stage={row.stages.total_ms} />
                    <td className="num">{duration(row.stages.total_ms?.p95 ?? null)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <h3 className="timings__sub">Latest documents</h3>
          <ul className="timings__recent">
            {data.recent.map((doc) => (
              <li key={`${doc.source_id}/${doc.relative_path}/${doc.committed_at}`}>
                <span className="timings__path" title={`${doc.source_id}/${doc.relative_path}`}>
                  {doc.source_id}/{doc.relative_path}
                </span>
                <span className="muted small">
                  {duration(doc.total_ms)} to searchable
                  {doc.priority ? ` · ${doc.priority}` : ""}
                  {doc.visible_at ? ` · ${ago(doc.visible_at, now)}` : ""}
                </span>
              </li>
            ))}
          </ul>
          <p className="muted small">{data.note}</p>
        </>
      )}
    </section>
  );
}
