import { useState } from "react";
import { request } from "../api/client";
import { useSession } from "../state/session";

type Document = { source: string; path: string };
type Description = { columns: string[]; types: string[]; row_count: number; sheet: string | null };
type Answer = { value: string | null; receipt_id: string; lineage: { row: number; passage: string | null }[] };

/** Explicit table pilot; no calculation is guessed when its isolated worker is absent. */
export function TablesPanel() {
  const { dispatch } = useSession();
  const [items, setItems] = useState<Document[]>([]);
  const [selected, setSelected] = useState<Document | null>(null);
  const [description, setDescription] = useState<Description | null>(null);
  const [query, setQuery] = useState("count rows");
  const [sheet, setSheet] = useState("");
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [error, setError] = useState("");
  const post = <T,>(path: string, body: unknown) => request<T>(path, { method: "POST", body: JSON.stringify(body) });
  const load = async () => {
    try { setError(""); setItems((await request<{ documents: Document[] }>("/tables")).documents); }
    catch (e) { setError((e as Error).message); }
  };
  const choose = async (item: Document) => {
    setSelected(item); setDescription(null); setAnswer(null);
    try { setError(""); setDescription(await post<Description>("/tables/describe", { ...item, sheet: sheet || null })); }
    catch (e) { setError((e as Error).message); }
  };
  const compute = async () => {
    if (!selected) return;
    try { setError(""); setAnswer(await post<Answer>("/tables/query", { ...selected, sheet: sheet || null, question: query })); }
    catch (e) { setError((e as Error).message); setAnswer(null); }
  };
  return <details className="panel" onToggle={(event) => { if (event.currentTarget.open) void load(); }}>
    <summary>Tables (pilot)</summary>
    <p className="muted small">Inspect an indexed table and run a supported count, sum, or average. The isolated worker must be available.</p>
    {error ? <p className="error">{error}</p> : null}
    <label>Sheet name (for multi-sheet workbooks) <input value={sheet} onChange={(event) => setSheet(event.target.value)} /></label>
    {items.map((item) => <button className="btn btn--small" key={`${item.source}/${item.path}`} onClick={() => void choose(item)}>{item.source}/{item.path}</button>)}
    {description && selected ? <div>
      <p>{description.sheet ? `${description.sheet} · ` : ""}{description.row_count} rows · {description.columns.map((name, i) => `${name} (${description.types[i]})`).join(", ")}</p>
      <input aria-label="Table question" value={query} onChange={(event) => setQuery(event.target.value)} />
      <button className="btn btn--small" onClick={() => void compute()}>Calculate</button>
      {answer ? <div><p>Result: {answer.value ?? "no value"} · receipt {answer.receipt_id} · matching rows:</p>
        {answer.lineage.map((row) => <button className="btn btn--small" key={row.row} onClick={() => dispatch({ type: "open-file", file: { source: selected.source, path: selected.path, passage: row.passage } })}>{row.passage ? `Open row ${row.row}` : `Row ${row.row} (open source)`}</button>)}
        {!answer.lineage.length ? <span>none</span> : null}</div> : null}
      <button className="btn btn--small" onClick={() => dispatch({ type: "open-file", file: { source: selected.source, path: selected.path } })}>Open source table</button>
    </div> : null}
  </details>;
}
