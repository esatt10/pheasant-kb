import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { stageSays, stagesOf, surfacesOf, timeSays } from "../chat/speedModel";
import { Field, Select, serviceErrorMessage } from "../components/form";

const KINDS = [["answer", "Answers"], ["search", "Searches"], ["agent", "Agent steps"]] as const;
const SURFACES: Record<string, string> = { ui: "Web app", api: "API", mcp: "MCP", a2a: "A2A", cli: "Command line" };

export function SpeedPanel() {
  const [days, setDays] = useState(7);
  const held = useQuery({ queryKey: ["speed", days], queryFn: () => api.speed(days), refetchInterval: 60_000 });
  if (held.isError) return <p className="error" role="alert">{serviceErrorMessage(held.error)}</p>;
  if (!held.data) return <span className="spinner" />;
  const report = held.data;
  const shown = KINDS.filter(([kind]) => report.stages.some((one) => one.kind === kind));
  return (
    <>
      <Field label="Over the last">
        <Select value={String(days)} onChange={(event) => setDays(Number(event.target.value))}>
          {[1, 7, 30].map((count) => <option key={count} value={count}>{count === 1 ? "day" : `${count} days`}</option>)}
        </Select>
      </Field>
      {shown.length ? null : <p className="muted">Nothing was asked in this time.</p>}
      {shown.map(([kind, label]) => {
        const surfaces = surfacesOf(report, kind);
        return (
          <section className="section" key={kind} aria-label={label}>
            <h2>{label}</h2>
            <p className="muted small">Half take less than the first time, 19 of 20 less than the second. Each is within 20%.</p>
            <div className="table-scroll">
              <table className="table">
                <thead><tr><th>Stage</th>{surfaces.map((name) => <th key={name}>{SURFACES[name] ?? name}</th>)}</tr></thead>
                <tbody>
                  {stagesOf(report, kind).map(({ stage, bySurface }) => (
                    <tr key={stage}>
                      <td>{stageSays(stage)}</td>
                      {surfaces.map((name) => {
                        const one = bySurface[name];
                        return <td key={name} title={one ? `${one.count} times` : undefined}>{one ? `${timeSays(one.p50_ms)} / ${timeSays(one.p95_ms)}` : "—"}</td>;
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        );
      })}
    </>
  );
}
