import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { request } from "../api/client";
import { knowledgeBases } from "../api/knowledgeBases";
import { EvidenceHistory } from "./EvidenceHistory";
import { Button, Checkbox, Select, TextInput } from "../components/form";

type Scope = { id: string; revision: number };
type Preview = { plan_id: string; apply_body: Record<string, unknown>; token: string; documents: Record<string, unknown[]> };
type Evidence = { origin?: string; artifact_id?: string; id?: string; source?: string; source_id?: string; path?: string; text?: string; snippet?: string };
type Output = { answer?: string; results?: Evidence[]; citations?: Evidence[]; documents?: Record<string, Evidence[]>; limitations?: string[]; run_id?: string };
type Receipt = { run_id: string; kind: string; composition_id: string; revision: number; occurrences: { origin: string; document_id: string; source: string; path: string; stages: string[]; permitted_paths: { source: string; path: string }[] }[] };
const unbound = { headers: { "x-pheasant-knowledge-base": "" } };

export function PrivateCompositions() {
  const [scopes, setScopes] = useState<Scope[] | null>(null);
  const bases = useQuery({ queryKey: ["knowledge-bases"], queryFn: knowledgeBases.list, retry: false });
  const [name, setName] = useState("");
  const [first, setFirst] = useState("");
  const [second, setSecond] = useState("");
  const [selected, setSelected] = useState("");
  const [target, setTarget] = useState("");
  const [source, setSource] = useState("");
  const [folder, setFolder] = useState("");
  const [move, setMove] = useState(false);
  const [query, setQuery] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [operation, setOperation] = useState("");
  const [result, setResult] = useState<Output | null>(null);
  const [receipts, setReceipts] = useState<Receipt[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = async () => setScopes((await request<{ scopes: Scope[] }>("/scopes", unbound)).scopes);
  useEffect(() => {
    void refresh().catch(() => {});
    const changed = () => { setScopes(null); setResult(null); setReceipts([]); setPreview(null); setName(""); setFirst(""); setSecond(""); setSelected(""); setTarget(""); setSource(""); setFolder(""); setMove(false); setQuery(""); setOperation(""); setError(""); void refresh().catch(() => {}); };
    window.addEventListener("pheasant:local-auth-changed", changed);
    return () => window.removeEventListener("pheasant:local-auth-changed", changed);
  }, []);
  const run = async (action: () => Promise<void>) => {
    setBusy(true); setError("");
    try { await action(); } catch (e) { setError(e instanceof Error ? e.message : "Request failed"); }
    finally { setBusy(false); }
  };
  const post = <T,>(path: string, body: unknown) => request<T>(path, { ...unbound, method: "POST", body: JSON.stringify(body) });
  const key = () => crypto.randomUUID();
  const revision = scopes?.find((scope) => scope.id === selected)?.revision ?? 0;
  if (!scopes) return null;
  return <details className="pane__body pane__body--pad scope-tools">
    <summary>Private compositions (pilot)</summary>
    <p className="muted small">A composition is private to your verified identity. Native Ask keeps its current knowledge base.</p>
    {error && <div role="alert" className="banner banner--error">{error}</div>}
    <label>Name <TextInput plain value={name} onChange={(e) => setName(e.target.value)} /></label>
    <label>First knowledge base <Select plain value={first} onChange={(e) => setFirst(e.target.value)}><option value="">Select</option>{bases.data?.knowledge_bases.filter((b) => b.lifecycle === "active" || b.kind === "configured").map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</Select></label>
    <label>Second knowledge base <Select plain value={second} onChange={(e) => setSecond(e.target.value)}><option value="">Select</option>{bases.data?.knowledge_bases.filter((b) => b.lifecycle === "active" || b.kind === "configured").map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</Select></label>
    <Button variant="plain" disabled={busy || !name || !first || !second || first === second} onClick={() => void run(async () => setPreview(await post<Preview>("/scope-plans/union", { id: name, origins: [first, second], expected: 0, idempotency_key: key() })))}>Preview composition</Button>
    <label>Saved composition <Select plain value={selected} onChange={(e) => { setSelected(e.target.value); setResult(null); setReceipts([]); }}><option value="">Select</option>{scopes.map((s) => <option key={s.id} value={s.id}>{s.id}</option>)}</Select></label>
    <Button variant="plain" disabled={busy || !selected} onClick={() => void run(async () => setResult(await request<Output>(`/scopes/${encodeURIComponent(selected)}/explain`, unbound)))}>Inspect paths</Button>
    <label>New composition <TextInput plain value={target} onChange={(e) => setTarget(e.target.value)} /></label>
    <label>Source <TextInput plain value={source} onChange={(e) => setSource(e.target.value)} /></label>
    <label>Folder <TextInput plain value={folder} onChange={(e) => setFolder(e.target.value)} /></label>
    <label><Checkbox checked={move} onChange={(e) => setMove(e.target.checked)} /> Move folder instead of overlap</label>
    <Button variant="plain" disabled={busy || !selected || !target || !source || !folder} onClick={() => void run(async () => setPreview(await post<Preview>("/scope-plans/split", { id: selected, target_id: target, source, folder, move, expected: revision, target_expected: 0, idempotency_key: key() })))}>Preview split</Button>
    {preview && <div><p>Eligible documents: {Object.entries(preview.documents).map(([id, docs]) => `${id}: ${docs.length}`).join(", ")}</p><Button variant="plain" disabled={busy} onClick={() => void run(async () => { const applied = await post<{ operation_id: string }>(`/scope-plans/${encodeURIComponent(preview.plan_id)}/apply`, { ...preview.apply_body, preview_token: preview.token }); setOperation(applied.operation_id); setPreview(null); await refresh(); })}>Save preview</Button></div>}
    <Button variant="plain" disabled={busy || !operation} onClick={() => void run(async () => { await post(`/scope-operations/${encodeURIComponent(operation)}/undo`, { idempotency_key: key() }); setOperation(""); await refresh(); })}>Undo last save</Button>
    <label>Search composition <TextInput plain value={query} onChange={(e) => setQuery(e.target.value)} /></label>
    <Button variant="plain" disabled={busy || !selected || !query} onClick={() => void run(async () => { const next = await post<Output>("/compositions/search", { composition_v1: true, composition_id: selected, query, limit: 10 }); setResult(next); setReceipts([]); })}>Search</Button>
    <Button variant="plain" disabled={busy || !selected || !query} onClick={() => void run(async () => { const next = await post<Output>("/compositions/ask", { composition_v1: true, composition_id: selected, question: query, limit: 3 }); setResult(next); setReceipts([]); })}>Ask this composition</Button>
    <p className="muted small">Search uses reduced lexical coverage.</p>
    {result && <div className="scope-results">
      {result.answer && <p style={{ whiteSpace: "pre-wrap" }}>{result.answer}</p>}
      {result.run_id && <Button variant="plain" disabled={busy} onClick={() => void run(async () => setReceipts([await request<Receipt>(`/composition-evidence/${encodeURIComponent(result.run_id!)}`, unbound)]))}>View evidence</Button>}
      {(result.limitations || []).map((item) => <p className="muted small" key={item}>{item}</p>)}
      {[...(result.results || []), ...(result.citations || []), ...Object.values(result.documents || {}).flat()].map((item, index) => <div key={index}>
        <p><strong>{item.origin}</strong> {item.source || item.source_id} / {item.path}</p>
        {(item.snippet || item.text) && <p>{item.snippet || item.text}</p>}
        {item.origin && (item.artifact_id || item.id) && <Button variant="plain" disabled={busy} onClick={() => void run(async () => { const params = new URLSearchParams({ origin: item.origin!, document_id: (item.artifact_id || item.id)! }); const found = await request<{ receipts: Receipt[] }>(`/composition-evidence-by-document?${params}`, unbound); setReceipts(found.receipts); })}>Uses</Button>}
      </div>)}
    </div>}
    {receipts.map((receipt) => <section key={receipt.run_id}>
      <p><strong>{receipt.kind}</strong> · {receipt.composition_id} · revision {receipt.revision}</p>
      {receipt.occurrences.map((item, index) => <div key={index}>
        <p>{item.origin} · {item.source} / {item.path} ({item.stages.join(", ")})</p>
        {item.permitted_paths.map((path, pathIndex) => <p className="muted small" key={pathIndex}>{path.source} / {path.path}</p>)}
      </div>)}
    </section>)}
    <EvidenceHistory />
  </details>;
}
