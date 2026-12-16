import { useEffect, useRef, useState } from "react";
import { getActiveKnowledgeBase, onApiAuthChanged, onKnowledgeBaseChanged, request } from "../api/client";
import { useSession } from "../state/session";
import "./tables.css";

type Document = { source: string; path: string };
type Description = { columns: string[]; types: string[]; row_count: number; sheet: string | null };
type Cell = { column: number; name: string; value: string };
type Row = { row: number; passage: string | null; cells: Cell[] };
type Answer = { value: string | null; receipt_id: string; operation: Record<string, unknown>; lineage: Row[] };

export function TablesPanel() {
  const { dispatch } = useSession();
  const [items, setItems] = useState<Document[]>([]);
  const [selected, setSelected] = useState<Document | null>(null);
  const [description, setDescription] = useState<Description | null>(null);
  const [query, setQuery] = useState("count rows");
  const [sheet, setSheet] = useState("");
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [answeredQuery, setAnsweredQuery] = useState("");
  const [expanded, setExpanded] = useState<number | null>(null);
  const [showAll, setShowAll] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [opened, setOpened] = useState(false);
  const generation = useRef(0);
  const post = <T,>(path: string, body: unknown) => request<T>(path, { method: "POST", body: JSON.stringify(body) });
  const load = async () => {
    const token = ++generation.current;
    setBusy("Loading tables"); setError("");
    try { const result = await request<{ documents: Document[] }>("/tables"); if (token === generation.current) setItems(result.documents); }
    catch (e) { if (token === generation.current) setError((e as Error).message); }
    finally { if (token === generation.current) setBusy(""); }
  };
  useEffect(() => {
    const clear = () => {
    generation.current++; setItems([]); setSelected(null); setDescription(null); setAnswer(null); setError(""); setBusy("");
      if (opened) void load();
    };
    const offKb = onKnowledgeBaseChanged(clear);
    const offAuth = onApiAuthChanged(clear);
    window.addEventListener("pheasant:local-auth-changed", clear);
    return () => {
      offKb();
      offAuth();
      window.removeEventListener("pheasant:local-auth-changed", clear);
    };
  }, [opened]);
  useEffect(() => () => { generation.current++; }, []);
  const choose = async (item: Document) => {
    const token = ++generation.current;
    setSelected(item); setDescription(null); setAnswer(null); setExpanded(null); setBusy("Inspecting table"); setError("");
    try { const result = await post<Description>("/tables/describe", { ...item, sheet: sheet || null }); if (token === generation.current) setDescription(result); }
    catch (e) { if (token === generation.current) setError((e as Error).message); }
    finally { if (token === generation.current) setBusy(""); }
  };
  const compute = async () => {
    if (!selected) return;
    const token = ++generation.current; const question = query;
    setBusy("Calculating"); setError(""); setAnswer(null); setExpanded(null); setShowAll(false);
    try { const result = await post<Answer>("/tables/ask", { ...selected, sheet: sheet || null, question }); if (token === generation.current) { setAnswer(result); setAnsweredQuery(question); } }
    catch (e) { if (token === generation.current) setError((e as Error).message); }
    finally { if (token === generation.current) setBusy(""); }
  };
  const changeSheet = (value: string) => { generation.current++; setSheet(value); setDescription(null); setAnswer(null); setBusy(""); setError(""); };
  return <details className="panel tables-panel" onToggle={(event) => { const open = event.currentTarget.open; setOpened(open); if (open) void load(); else { generation.current++; setBusy(""); } }}>
    <summary>Tables <span className="tables-panel__pilot">Pilot</span></summary>
    <p className="tables-panel__intro">Inspect an indexed table, calculate a result, and open the rows behind it.</p>
    <div className="tables-panel__toolbar"><label>Sheet name <span>(for workbooks)</span><input value={sheet} placeholder="Default sheet" onChange={(event) => changeSheet(event.target.value)} /></label><button className="btn btn--small" onClick={() => void load()}>Refresh tables</button></div>
    {error && <p className="error" role="alert">{error}</p>}
    {busy && <p className="muted small" role="status">{busy}…</p>}
    <div className="tables-panel__catalog"><div className="tables-panel__eyebrow">Indexed tables <span>{items.length}</span></div>
      {!items.length && !busy && <p className="muted small">No indexed tables found.</p>}
      {items.map((item) => <button className={`tables-panel__item${selected?.source === item.source && selected.path === item.path ? " is-selected" : ""}`} key={`${item.source}/${item.path}`} onClick={() => void choose(item)}><span><strong>{item.path.split("/").pop()}</strong><small>{item.source} / {item.path}</small></span><span aria-hidden="true">→</span></button>)}
    </div>
    {selected && description && <div className="tables-panel__workspace">
      <div className="tables-panel__eyebrow">Selected table</div><h3>{selected.path.split("/").pop()}</h3>
      <p className="tables-panel__source">{selected.source} / {selected.path}{description.sheet ? ` / ${description.sheet}` : ""} · {description.row_count.toLocaleString()} rows</p>
      <p className="tables-panel__columns">{description.columns.map((name, i) => `${name} (${description.types[i]})`).join(" · ")}</p>
      <label className="tables-panel__question">Ask a question<input aria-label="Table question" value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") void compute(); }} /></label>
      <div className="tables-panel__actions"><button className="btn btn--primary" disabled={!!busy || !query.trim()} onClick={() => void compute()}>Calculate</button><button className="btn" onClick={() => dispatch({ type: "open-file", file: { source: selected.source, path: selected.path } })}>Open source table</button></div>
      {answer && <section className="table-receipt" aria-label="Calculation receipt">
        <div className="tables-panel__eyebrow">ASK / {getActiveKnowledgeBase() || "knowledge base"}</div><h3>{answeredQuery}</h3>
        <div className="table-receipt__result"><strong>{answer.value ?? "No value"}</strong><span>Computed / {answer.lineage.length.toLocaleString()} of {description.row_count.toLocaleString()} rows</span></div>
        <p className="tables-panel__source">{selected.source} / {selected.path}{description.sheet ? ` / ${description.sheet}` : ""}</p>
        <div className="table-receipt__method"><h4>How I got this</h4><pre>{JSON.stringify(answer.operation, null, 2)}</pre></div>
        {answer.lineage.length ? <><div className="table-receipt__scroll"><table><thead><tr><th>Row</th>{description.columns.map((name, i) => <th key={i}>{name}</th>)}<th /></tr></thead><tbody>{(showAll ? answer.lineage : answer.lineage.slice(0, 2)).map((row) => <tr key={row.row}><td>{row.row}</td>{(row.cells ?? []).map((cell) => <td key={cell.column}>{cell.value}</td>)}<td><button className="table-receipt__open" onClick={() => setExpanded(expanded === row.row ? null : row.row)} aria-expanded={expanded === row.row}>Open row {row.row}</button></td></tr>)}</tbody></table></div>
          {expanded !== null && (() => { const row = answer.lineage.find((entry) => entry.row === expanded); return row ? <div className="table-receipt__detail"><div><strong>Row {row.row}</strong><button className="table-receipt__open" onClick={() => setExpanded(null)}>Close</button></div><dl>{(row.cells ?? []).map((cell) => <div key={cell.column}><dt>{cell.name}</dt><dd>{cell.value || "—"}</dd></div>)}</dl><button className="btn btn--small" onClick={() => dispatch({ type: "open-file", file: { source: selected.source, path: selected.path, passage: row.passage } })}>Open in source</button></div> : null; })()}
          {answer.lineage.length > 2 && <button className="btn btn--small" onClick={() => setShowAll(!showAll)}>{showAll ? "Show fewer rows" : `Open all ${answer.lineage.length} rows`}</button>}</> : <p className="muted small">No matching rows.</p>}
        <p className="table-receipt__id">Receipt {answer.receipt_id}</p>
      </section>}
    </div>}
  </details>;
}
