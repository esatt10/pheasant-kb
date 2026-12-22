import { useEffect, useRef, useState } from "react";
import { getActiveKnowledgeBase, onApiAuthChanged, onApiAuthRequired, onKnowledgeBaseChanged, request } from "../api/client";
import { useSession } from "../state/session";
import "./tables.css";
import { Button, Field, Select, TextInput } from "../components/form";
import { isWebset, itemLink, requestFor, type TableMode } from "./tablesQuery";

type Document = { source: string; path: string; origin?: string | null };
type Description = { id: string; sha256: string; columns: string[]; types: string[]; row_count: number; sheet: string | null; sheets?: string[] };
type Cell = { column: number; name: string; value: string };
type Row = { row: number; passage: string | null; cells: Cell[] };
type Operation = { op: "count" | "sum" | "avg" | "sql"; sql?: string; column?: number; filters?: { column: number; value: string }[] };
type Answer = { kb: string; source: string; path: string; sheet: string | null; id: string; sha256: string; columns: string[]; value: string | null; sql?: string; engine?: string; result_columns?: string[]; result_rows?: (string | null)[][]; receipt_id: string; operation: Operation; lineage: Row[] };
type HistoryItem = { id: string; question: string; source: string; path: string; sheet: string | null };

function method(answer: Answer): string {
  const { operation: op, columns } = answer;
  if (op.op === "sql" || answer.sql) return `SQL (${answer.engine || "readonly"}): ${answer.sql || op.sql}`;
  const column = (index: number | undefined) => index === undefined ? "unknown column" : (columns[index] ?? `column ${index + 1}`);
  const action = op.op === "count" ? "Count rows" : `${op.op === "sum" ? "Sum" : "Average"} ${column(op.column)}`;
  const filters = op.filters?.map((filter) => `${column(filter.column)} = ${JSON.stringify(filter.value)}`).join(" and ");
  return filters ? `${action} where ${filters}.` : `${action} across all rows.`;
}

export function TablesPanel() {
  const { dispatch } = useSession();
  const [items, setItems] = useState<Document[]>([]);
  const [selected, setSelected] = useState<Document | null>(null);
  const [description, setDescription] = useState<Description | null>(null);
  const [query, setQuery] = useState("count rows");
  const [mode, setMode] = useState<TableMode>("ask");
  const [sheet, setSheet] = useState("");
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [answeredQuery, setAnsweredQuery] = useState("");
  const [expanded, setExpanded] = useState<number | null>(null);
  const [showAll, setShowAll] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [history, setHistory] = useState<HistoryItem[]>([]);
  const [receiptInput, setReceiptInput] = useState("");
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
      generation.current++; setItems([]); setSelected(null); setDescription(null); setAnswer(null); setHistory([]); setReceiptInput(""); setExpanded(null); setAnsweredQuery(""); setError(""); setBusy("");
      if (opened) void load();
    };
    const offKb = onKnowledgeBaseChanged(clear);
    const offAuth = onApiAuthChanged(clear);
    const offRequired = onApiAuthRequired(() => {
      generation.current++; setItems([]); setSelected(null); setDescription(null); setAnswer(null); setHistory([]); setReceiptInput(""); setBusy(""); setError("Sign in to continue.");
    });
    window.addEventListener("pheasant:local-auth-changed", clear);
    return () => {
      offKb();
      offAuth();
      offRequired();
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
    const call = requestFor(mode, question);
    try { const result = await post<Answer>(call.path, { source: selected.source, path: selected.path, sheet: sheet || null, ...call.body }); if (token === generation.current) { setAnswer(result); setAnsweredQuery(question); setHistory((previous) => [{ id: result.receipt_id, question, source: result.source, path: result.path, sheet: result.sheet }, ...previous].slice(0, 20)); } }
    catch (e) { if (token === generation.current) setError((e as Error).message); }
    finally { if (token === generation.current) setBusy(""); }
  };
  const reopen = async (id: string, question?: string) => {
    if (!selected || !description || !id.trim()) return;
    const token = ++generation.current;
    setBusy("Opening receipt"); setError(""); setAnswer(null); setExpanded(null); setShowAll(false);
    try {
      const result = await request<Answer>(`/tables/receipts/${encodeURIComponent(id.trim())}`);
      if (token !== generation.current) return;
      const activeKb = getActiveKnowledgeBase();
      if ((activeKb && result.kb !== activeKb) || result.source !== selected.source || result.path !== selected.path || result.sheet !== description.sheet || result.id !== description.id || result.sha256 !== description.sha256) {
        throw new Error("This receipt does not belong to the selected table and current knowledge base, or the table has changed.");
      }
      setAnswer(result); setAnsweredQuery(question || method(result));
    } catch (e) { if (token === generation.current) setError((e as Error).message); }
    finally { if (token === generation.current) setBusy(""); }
  };
  const changeSheet = (value: string) => { generation.current++; setSheet(value); setDescription(null); setAnswer(null); setBusy(""); setError(""); };
  return <details className="panel tables-panel" onToggle={(event) => { const open = event.currentTarget.open; setOpened(open); if (open) void load(); else { generation.current++; setBusy(""); } }}>
    <summary>Tables <span className="tables-panel__pilot">Pilot</span></summary>
    <p className="tables-panel__intro">Inspect an indexed table, calculate a result, and open the rows behind it.</p>
    <div className="tables-panel__toolbar"><Field label={<>Sheet name <span>(for workbooks)</span></>}><TextInput plain value={sheet} placeholder="Default sheet" onChange={(event) => changeSheet(event.target.value)} /></Field><Button size="small" onClick={() => void load()}>Refresh tables</Button></div>
    {error && <p className="error" role="alert">{error}</p>}
    {busy && <p className="muted small" role="status">{busy}…</p>}
    <div className="tables-panel__catalog"><div className="tables-panel__eyebrow">Indexed tables <span>{items.length}</span></div>
      {!items.length && !busy && <p className="muted small">No indexed tables found.</p>}
      {items.map((item) => <Button variant="plain" className={`tables-panel__item${selected?.source === item.source && selected.path === item.path ? " is-selected" : ""}`} key={`${item.source}/${item.path}`} onClick={() => void choose(item)}><span><strong>{item.path.split("/").pop()}</strong><small>{item.source} / {item.path}</small>{isWebset(item) && <span className="tables-panel__pilot">Webset</span>}</span><span aria-hidden="true">→</span></Button>)}
    </div>
    {selected && description && <div className="tables-panel__workspace">
      <div className="tables-panel__eyebrow">Selected table</div><h3>{selected.path.split("/").pop()}</h3>
      <p className="tables-panel__source">{selected.source} / {selected.path}{description.sheet ? ` / ${description.sheet}` : ""} · {description.row_count.toLocaleString()} rows</p>
      {description.sheets && description.sheets.length > 1 && (
        <Field className="tables-panel__hint" label="Workbook sheet"><Select plain value={sheet || description.sheet || ""} onChange={(e) => changeSheet(e.target.value)}>{description.sheets.map((s) => <option key={s} value={s}>{s}</option>)}</Select></Field>
      )}
      <p className="tables-panel__columns">{description.columns.map((name, i) => `${name} (${description.types[i]})`).join(" · ")}</p>
      <Field className="tables-panel__hint" label="Mode"><Select plain aria-label="Query mode" value={mode} onChange={(e) => { const next = e.target.value as TableMode; setMode(next); setQuery(next === "sql" ? "select count(*) from data" : "count rows"); }}><option value="ask">Question</option><option value="sql">SQL over data</option></Select></Field>
      <Field className="tables-panel__question" label={mode === "sql" ? "SQL" : "Ask a question"}><TextInput plain aria-label={mode === "sql" ? "Table SQL" : "Table question"} value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") void compute(); }} /></Field>
      <p className="tables-panel__hint">{mode === "sql" ? "Read-only SQL over the table named data, for example “select industry, count(*) from data group by industry”." : "Try “count rows”, “sum Amount”, or “average Amount where Region = Northeast”."}</p>
      <div className="tables-panel__actions"><Button variant="primary" disabled={!!busy || !query.trim()} onClick={() => void compute()}>Calculate</Button><Button onClick={() => dispatch({ type: "open-file", file: { source: selected.source, path: selected.path } })}>Open source table</Button></div>
      <details className="tables-panel__history"><summary>Reopen a receipt</summary>
        <p className="tables-panel__hint">Receipts are checked against your access and this table’s current version.</p>
        <div className="tables-panel__receipt-input"><TextInput plain aria-label="Receipt ID" value={receiptInput} onChange={(event) => setReceiptInput(event.target.value)} placeholder="Receipt ID" /><Button size="small" disabled={!!busy || !receiptInput.trim()} onClick={() => void reopen(receiptInput)}>Open receipt</Button></div>
        {history.filter((item) => item.source === selected.source && item.path === selected.path && item.sheet === description.sheet).map((item) => <Button variant="plain" className="tables-panel__history-item" key={item.id} disabled={!!busy} onClick={() => void reopen(item.id, item.question)}>{item.question} <span>{item.id.slice(0, 8)}…</span></Button>)}
      </details>
      {answer && <section className="table-receipt" aria-label="Calculation receipt">
        <div className="tables-panel__eyebrow">ASK / {getActiveKnowledgeBase() || "knowledge base"}</div><h3>{answeredQuery}</h3>
        <div className="table-receipt__result"><strong>{answer.value ?? "Computed table"}</strong><span>{answer.engine || "Computed"} / {answer.lineage.length.toLocaleString()} of {description.row_count.toLocaleString()} rows</span></div>
        {answer.result_columns && answer.result_rows && (answer.result_rows.length > 1 || answer.result_columns.length > 1) && (
          <div className="table-receipt__scroll">
            <table><thead><tr>{answer.result_columns.map((col) => <th key={col}>{col}</th>)}</tr></thead>
            <tbody>{answer.result_rows.map((r, ri) => <tr key={ri}>{r.map((val, ci) => <td key={ci}>{val ?? "—"}</td>)}</tr>)}</tbody></table>
          </div>
        )}
        <p className="tables-panel__source">{selected.source} / {selected.path}{description.sheet ? ` / ${description.sheet}` : ""}</p>
        <div className="table-receipt__method"><h4>How I got this</h4><p>{method(answer)}</p></div>
        {answer.lineage.length ? <><div className="table-receipt__scroll"><table><thead><tr><th>Row</th><th>Values</th><th /></tr></thead><tbody>{(showAll ? answer.lineage : answer.lineage.slice(0, 2)).map((row) => <tr key={row.row}><td>{row.row}</td><td>{(row.cells ?? []).slice(0, 3).map((cell) => <span className="table-receipt__preview" key={cell.column}><b>{cell.name}:</b> {cell.value || "—"}</span>)}{row.cells.length > 3 && <span className="table-receipt__preview">+ {row.cells.length - 3} more columns</span>}</td><td><Button variant="plain" className="table-receipt__open" onClick={() => setExpanded(expanded === row.row ? null : row.row)} aria-expanded={expanded === row.row}>Open row {row.row}</Button></td></tr>)}</tbody></table></div>
          {expanded !== null && (() => { const row = answer.lineage.find((entry) => entry.row === expanded); return row ? <div className="table-receipt__detail"><div><strong>Row {row.row}</strong><Button variant="plain" className="table-receipt__open" onClick={() => setExpanded(null)}>Close</Button></div><dl>{(row.cells ?? []).map((cell) => <div key={cell.column}><dt>{cell.name}</dt><dd>{cell.value || "—"}</dd></div>)}</dl><Button size="small" onClick={() => dispatch({ type: "open-file", file: { source: selected.source, path: selected.path, passage: row.passage } })}>Open in source</Button>{itemLink(row) && <Button size="small" onClick={() => { const link = itemLink(row); if (link) dispatch({ type: "open-file", file: { source: selected.source, path: link } }); }}>Open item</Button>}</div> : null; })()}
          {answer.lineage.length > 2 && <Button size="small" onClick={() => setShowAll(!showAll)}>{showAll ? "Show fewer rows" : `Open all ${answer.lineage.length} rows`}</Button>}</> : <p className="muted small">No matching rows.</p>}
        <p className="table-receipt__id">Receipt {answer.receipt_id}</p>
      </section>}
    </div>}
  </details>;
}
