import { useEffect, useState } from "react";
import { request } from "../api/client";
import { Button, Select } from "../components/form";

type Run = { run_id: string; kind: string; composition_id: string; question: string; created_at: string };
type Occurrence = { origin: string; source: string; path: string; text?: string; heading_path?: string };
type Detail = { run_id: string; question: string; revision: number; occurrences: Occurrence[]; limitations: string[]; answer?: string; mode?: string };
type Comparison = { left_question: string; right_question: string; added: Occurrence[]; removed: Occurrence[]; changed: { before: Occurrence; after: Occurrence }[]; unchanged: number; limitations: string[] };
type TaskBinding = { id: string; generation: number };
const unbound = { headers: { "x-pheasant-knowledge-base": "" } };
const part = (value: string) => encodeURIComponent(value);

export function EvidenceHistory({ task }: { task?: TaskBinding }) {
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [truncated, setTruncated] = useState(false);
  const [left, setLeft] = useState("");
  const [right, setRight] = useState("");
  const [detail, setDetail] = useState<Detail | null>(null);
  const [comparison, setComparison] = useState<Comparison | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [available, setAvailable] = useState(false);
  const root = task ? `/pilot/tasks/${part(task.id)}/history` : "/composition-history";
  const suffix = task ? `?generation=${task.generation}` : "";
  const get = <T,>(path: string) => request<T>(path, unbound);
  useEffect(() => {
    let active = true;
    setAvailable(false); setRuns(null); setDetail(null); setComparison(null);
    void get(`${root}${suffix}${suffix ? "&" : "?"}limit=1`).then(() => { if (active) setAvailable(true); }).catch(() => {});
    return () => { active = false; };
  }, [root, suffix]);
  const run = async (work: () => Promise<void>) => {
    setBusy(true); setError("");
    try { await work(); } catch { setRuns(null); setDetail(null); setComparison(null); setError("Evidence was not retained or is not currently authorized."); }
    finally { setBusy(false); }
  };
  const refresh = async () => { const result = await get<{ runs: Run[]; scan_truncated: boolean }>(`${root}${suffix}${suffix ? "&" : "?"}limit=25`); setRuns(result.runs); setTruncated(result.scan_truncated); };
  useEffect(() => {
    if (!runs) return;
    let active = true;
    const check = () => void get<{ runs: Run[]; scan_truncated: boolean }>(`${root}${suffix}${suffix ? "&" : "?"}limit=25`).then((result) => { if (active) { setRuns(result.runs); setTruncated(result.scan_truncated); } }).catch(() => { if (active) { setRuns(null); setDetail(null); setComparison(null); setError("Evidence was not retained or is not currently authorized."); } });
    const timer = window.setInterval(check, 10_000);
    return () => { active = false; window.clearInterval(timer); };
  }, [root, suffix, runs !== null]);
  useEffect(() => {
    if (!detail) return;
    let active = true;
    const check = () => void get<Detail>(`${root}/${part(detail.run_id)}${suffix}`).catch(() => { if (active) { setDetail(null); setComparison(null); setError("Evidence was not retained or is not currently authorized."); } });
    const timer = window.setInterval(check, 10_000);
    return () => { active = false; window.clearInterval(timer); };
  }, [root, suffix, detail?.run_id]);
  useEffect(() => {
    if (!comparison) return;
    let active = true;
    const check = () => void Promise.all([get<Detail>(`${root}/${part(left)}${suffix}`), get<Detail>(`${root}/${part(right)}${suffix}`)]).catch(() => { if (active) { setComparison(null); setError("Evidence was not retained or is not currently authorized."); } });
    const timer = window.setInterval(check, 10_000);
    return () => { active = false; window.clearInterval(timer); };
  }, [root, suffix, comparison, left, right]);
  if (!available) return null;
  return <details>
    <summary>Evidence history</summary>
    <p className="muted small">History requires an operator-approved source retention policy. Reads and replay use retained, authorized passages; replay does not run a new search.</p>
    <Button variant="plain" disabled={busy} onClick={() => void run(refresh)}>Load history</Button>
    {truncated && <p className="muted small">The history scan was limited.</p>}
    {error && <div role="alert" className="banner banner--error">{error}</div>}
    {runs && <><label>First run <Select plain value={left} onChange={(e) => { setLeft(e.target.value); setDetail(null); setComparison(null); }}><option value="">Select</option>{runs.map((r) => <option key={r.run_id} value={r.run_id}>{r.kind}: {r.question} · {r.created_at}</option>)}</Select></label>
      <Button variant="plain" disabled={busy || !left} onClick={() => void run(async () => { setDetail(await get<Detail>(`${root}/${part(left)}${suffix}`)); setComparison(null); })}>View</Button> <Button variant="plain" disabled={busy || !left} onClick={() => void run(async () => { setDetail(await get<Detail>(`${root}/${part(left)}/replay${suffix}`)); setComparison(null); })}>Replay</Button>
      <label>Compare with <Select plain value={right} onChange={(e) => { setRight(e.target.value); setComparison(null); }}><option value="">Select</option>{runs.map((r) => <option key={r.run_id} value={r.run_id}>{r.kind}: {r.question} · {r.created_at}</option>)}</Select></label>
      <Button variant="plain" disabled={busy || !left || !right} onClick={() => void run(async () => { const path = task ? `/pilot/tasks/${part(task.id)}/history-compare` : "/composition-history/compare"; setComparison(await request<Comparison>(path, { ...unbound, method: "POST", body: JSON.stringify({ left_run_id: left, right_run_id: right, ...(task ? { expected_generation: task.generation } : {}) }) })); setDetail(null); })}>Compare</Button></>}
    {detail && <section><p><strong>{detail.question}</strong> · revision {detail.revision}</p>{detail.answer && <p style={{ whiteSpace: "pre-wrap" }}>{detail.answer}</p>}{detail.limitations.map((line) => <p className="muted small" key={line}>{line}</p>)}{detail.occurrences.map((item, i) => <div key={i}><p>{item.origin} · {item.source} / {item.path}</p>{item.heading_path && <p className="muted small">{item.heading_path}</p>}<p>{item.text}</p></div>)}</section>}
    {comparison && <section><p>Comparing {comparison.left_question} with {comparison.right_question}. Unchanged: {comparison.unchanged}.</p>{comparison.limitations.map((line) => <p className="muted small" key={line}>{line}</p>)}{[["Added", comparison.added], ["Removed", comparison.removed]].map(([label, items]) => <div key={String(label)}><strong>{String(label)}</strong>{(items as Occurrence[]).map((item, i) => <p key={i}>{item.origin} · {item.source} / {item.path}</p>)}</div>)}{comparison.changed.map((item, i) => <p key={i}>Changed: {item.before.origin} · {item.before.source} / {item.before.path} → {item.after.source} / {item.after.path}</p>)}</section>}
  </details>;
}
