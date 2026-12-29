import { useQuery } from "@tanstack/react-query";
import { request } from "../api/client";
import { measureRows, type WikiMeasureData } from "./measures";
import "./wiki.css";

export function WikiMeasures() {
  const measured = useQuery({
    queryKey: ["wiki", "measures"],
    queryFn: () => request<WikiMeasureData>("/kb/-/wiki/measures"),
    retry: false,
  });
  if (!measured.data?.enabled) return null;
  return (
    <section className="card wiki" aria-label="Wiki">
      <h2>Wiki</h2>
      <dl className="wiki__measures">
        {measureRows(measured.data).map((row) => (
          <div key={row.label}>
            <dt className="muted">{row.label}</dt>
            <dd>
              {row.value}
              {row.goal ? <span className="muted small"> · {row.goal}</span> : null}
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
