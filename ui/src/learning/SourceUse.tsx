import { useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Button, Field, SegmentedControl, Select, serviceErrorMessage } from "../components/form";
import { SkeletonRows } from "../components/Skeleton";
import { sourceLabel } from "../util/sourceLabel";
import { learningApi, type UseDay, type UseReport, type UseRow } from "./api";
import { everyDay } from "./model";
import "./learning.css";

type Measure = "found" | "cited" | "opened";
const MEASURES: { value: Measure; label: string }[] = [
  { value: "cited", label: "Used in answers" },
  { value: "found", label: "Found" },
  { value: "opened", label: "Opened" },
];
const PERIODS = [7, 30, 90, 365];
const lastUsed = (iso?: string | null) => (iso ? new Date(iso).toLocaleDateString() : "Not used");

export function SourceUse() {
  const [days, setDays] = useState(30);
  const [sort, setSort] = useState("cited");
  const [source, setSource] = useState<string | null>(null);
  const [path, setPath] = useState<string | null>(null);
  const [offset, setOffset] = useState(0);
  const report = useQuery({
    queryKey: ["source-use", days, sort, source, path, offset],
    queryFn: () => learningApi.usage({ days, sort, offset, source_name: source ?? undefined, path: path ?? undefined }),
    placeholderData: keepPreviousData,
  });
  const open = (nextSource: string | null, nextPath: string | null = null) => {
    setSource(nextSource);
    setPath(nextPath);
    setOffset(0);
  };
  const data = report.data;
  const rows = data?.documents ?? data?.sources;
  return (
    <section className="sourceuse" aria-label="How sources are used">
      <p className="muted">How often each source was found by a search, used in an answer, or opened. Daily totals are kept.</p>
      <div className="learnlog__filters">
        <Field label="Period">
          <Select value={days} onChange={(event) => setDays(Number(event.target.value))}>
            {PERIODS.map((one) => <option key={one} value={one}>{one === 365 ? "Last year" : `Last ${one} days`}</option>)}
          </Select>
        </Field>
        <Field label="Sort by">
          <Select value={sort} disabled={Boolean(path)} onChange={(event) => { setSort(event.target.value); setOffset(0); }}>
            <option value="cited">Most used in answers</option>
            <option value="found">Most found</option>
            <option value="opened">Most opened</option>
            <option value="last_used">Used most recently</option>
            <option value="unused">Least used</option>
          </Select>
        </Field>
      </div>
      {source ? (
        <nav className="sourceuse__trail" aria-label="Where you are">
          <Button size="small" variant="ghost" onClick={() => open(null)}>All sources</Button>
          {path ? <Button size="small" variant="ghost" onClick={() => open(source)}>{sourceLabel(source)}</Button> : null}
          <strong>{path ?? sourceLabel(source)}</strong>
        </nav>
      ) : null}
      {report.isLoading ? <SkeletonRows label="Loading usage" /> : null}
      {report.isError ? <p className="error" role="alert">{serviceErrorMessage(report.error)}</p> : null}
      {data ? <Totals data={data} /> : null}
      {data ? <UseChart data={data} /> : null}
      {rows ? <UseTable rows={rows} docs={Boolean(source)} onOpen={(name) => (source ? open(source, name) : open(name))} /> : null}
      {data?.log ? <UseLog data={data} /> : null}
      {source && !path && (offset || data?.next_offset) ? (
        <div className="fixcard__actions">
          <Button size="small" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 50))}>Previous</Button>
          <Button size="small" disabled={!data?.next_offset} onClick={() => setOffset(data!.next_offset!)}>Next</Button>
        </div>
      ) : null}
    </section>
  );
}

function Totals({ data }: { data: UseReport }) {
  const { total, ever } = data;
  return (
    <dl className="sourceuse__totals">
      {MEASURES.map(({ value, label }) => (
        <div key={value}><dt>{label}</dt><dd>{total[value].toLocaleString()}{ever ? <span className="muted small"> of {ever[value].toLocaleString()} ever</span> : null}</dd></div>
      ))}
      {total.documents !== undefined ? (
        <div><dt>Documents used</dt><dd>{(total.documents_used ?? 0).toLocaleString()} <span className="muted small">of {total.documents.toLocaleString()}</span></dd></div>
      ) : null}
    </dl>
  );
}

function UseChart({ data }: { data: UseReport }) {
  const [measure, setMeasure] = useState<Measure>("cited");
  const [hover, setHover] = useState<number | null>(null);
  const days = everyDay(data.trend, data.since, new Date().toISOString());
  const peak = Math.max(0, ...days.map((row) => row[measure]));
  const step = 712 / Math.max(days.length, 1);
  const bar = Math.max(1, step - 2);
  const active: UseDay | null = hover === null ? null : (days[hover] ?? null);
  const label = MEASURES.find((one) => one.value === measure)!.label;
  return (
    <div className="usage-chart">
      <SegmentedControl aria-label="Measure" value={measure} onChange={setMeasure} options={MEASURES} />
      <div className="usage-chart__readout muted small" aria-live="polite">
        {active ? `${active.day}: ${active[measure].toLocaleString()}` : peak ? `${label} per day. Most in a day: ${peak.toLocaleString()}` : "Nothing in this period yet."}
      </div>
      {peak ? (
        <>
          <svg viewBox="0 0 720 120" role="img" aria-label={`${label} per day since ${data.since.slice(0, 10)}`} onMouseLeave={() => setHover(null)}>
            <line className="usage-chart__axis" x1={4} x2={716} y1={118} y2={118} />
            {days.map((row, at) => {
              const tall = (row[measure] / peak) * 106;
              const x = 4 + at * step + (step - bar) / 2;
              const round = Math.min(4, bar / 2, tall);
              return (
                <g key={row.day} onMouseEnter={() => setHover(at)}>
                  {tall ? <path className={hover === at ? "usage-chart__bar usage-chart__bar--on" : "usage-chart__bar"} d={`M${x},118 V${118 - tall + round} Q${x},${118 - tall} ${x + round},${118 - tall} H${x + bar - round} Q${x + bar},${118 - tall} ${x + bar},${118 - tall + round} V118 Z`} /> : null}
                  <rect x={4 + at * step} y={0} width={step} height={120} fill="transparent" />
                </g>
              );
            })}
          </svg>
          <div className="usage-chart__ticks muted small"><span>{days[0]?.day}</span><span>{days[days.length - 1]?.day}</span></div>
          <details className="usage-chart__table">
            <summary className="muted small">Daily figures</summary>
            <div className="sourceuse__scroll">
              <table>
                <thead><tr><th scope="col">Day</th>{MEASURES.map((one) => <th key={one.value} scope="col">{one.label}</th>)}</tr></thead>
                <tbody>{[...data.trend].reverse().map((row) => <tr key={row.day}><td>{row.day}</td>{MEASURES.map((one) => <td key={one.value}>{row[one.value].toLocaleString()}</td>)}</tr>)}</tbody>
              </table>
            </div>
          </details>
        </>
      ) : null}
    </div>
  );
}

function UseTable({ rows, docs, onOpen }: { rows: UseRow[]; docs: boolean; onOpen: (name: string) => void }) {
  if (!rows.length) return <p>{docs ? "No documents here." : "No sources yet."}</p>;
  return (
    <div className="sourceuse__scroll">
      <table>
        <thead>
          <tr><th scope="col">{docs ? "Document" : "Source"}</th>{MEASURES.map((one) => <th key={one.value} scope="col">{one.label}</th>)}{docs ? null : <th scope="col">Documents used</th>}<th scope="col">Last used</th></tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.name}>
              <td><Button variant="plain" className="sourceuse__name" onClick={() => onOpen(row.name)}>{docs ? row.name : sourceLabel(row.name)}</Button></td>
              {MEASURES.map((one) => <td key={one.value}>{row[one.value].toLocaleString()}</td>)}
              {docs ? null : <td>{row.documents_used ?? 0} of {row.documents ?? 0}</td>}
              <td>{lastUsed(row.last_used_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const KINDS: Record<string, string> = { search: "Found by a search", answer: "Read for an answer", opened: "Opened" };

function UseLog({ data }: { data: UseReport }) {
  return (
    <section aria-label="Log">
      <h2>Log</h2>
      <p className="muted small">Each use of the last {data.log_kept_days} days. Older ones stay in the daily totals.</p>
      {data.log!.length ? (
        <ul className="learnlog">
          {data.log!.map((one, at) => (
            <li key={`${one.at}/${at}`}>
              <div className="learnlog__what">
                <span>{one.cited ? "Used in an answer" : (KINDS[one.kind] ?? one.kind)}{one.question ? `: ${one.question}` : ""}</span>
                <span className="muted small">{new Date(one.at).toLocaleString()}{one.person ? ` · ${one.person}` : ""}{one.rank ? ` · result ${one.rank}` : ""}</span>
              </div>
            </li>
          ))}
        </ul>
      ) : <p>Not used yet.</p>}
    </section>
  );
}

export function DocumentUse({ source, path }: { source: string; path: string }) {
  const [open, setOpen] = useState(false);
  const report = useQuery({
    queryKey: ["document-use", source, path],
    queryFn: () => learningApi.usage({ days: 90, source_name: source, path }),
    retry: false,
  });
  const ever = report.data?.ever;
  if (!report.data || !ever) return null;
  return (
    <div className="usedby">
      <Button variant="ghost" size="small" aria-expanded={open} onClick={() => setOpen(!open)}>
        {ever.cited ? `Used in ${ever.cited} ${ever.cited === 1 ? "answer" : "answers"}` : "Not used in an answer yet"}
      </Button>
      {open ? <div className="sourceuse"><Totals data={report.data} /><UseLog data={report.data} /></div> : null}
    </div>
  );
}
