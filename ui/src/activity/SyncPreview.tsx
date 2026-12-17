import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api } from "../api/client";

type Mode = "incremental" | "full";

/** A local draft; only Run starts a sync. Activity remains its status view. */
export function SyncPreview({ onStarted }: { onStarted: () => void }) {
  const [open, setOpen] = useState(false);
  const [source, setSource] = useState("");
  const [mode, setMode] = useState<Mode>("incremental");
  const sources = useQuery({ queryKey: ["sources"], queryFn: api.sources, enabled: open });
  const preview = useMutation({ mutationFn: () => api.previewSyncRun(source, mode) });
  const run = useMutation({
    mutationFn: () => api.runPreviewedSync(source, mode, preview.data!.preview_token),
    onSuccess: () => { preview.reset(); setOpen(false); onStarted(); },
  });
  const edit = () => { preview.reset(); run.reset(); };
  if (!open) return <button className="btn btn--small" type="button" onClick={() => setOpen(true)}>Preview a sync</button>;
  return <section className="activity__group" aria-label="Preview a sync">
    <h2 className="activity__group-title">Preview a sync</h2>
    <p className="muted small">Choose a source in the current knowledge base. Other jobs keep their existing controls.</p>
    <label>Source <select disabled={run.isPending || preview.isPending} value={source} onChange={(e) => { setSource(e.target.value); edit(); }}>
      <option value="">Select a source</option>
      {(sources.data ?? []).filter((item) => Boolean(item.enabled)).map((item) => <option key={item.name} value={item.name}>{item.name}</option>)}
    </select></label>{" "}
    <label>Mode <select disabled={run.isPending || preview.isPending} value={mode} onChange={(e) => { setMode(e.target.value as Mode); edit(); }}>
      <option value="incremental">Incremental</option><option value="full">Full</option>
    </select></label>{" "}
    <button type="button" className="btn btn--small" disabled={!source || preview.isPending || run.isPending} onClick={() => preview.mutate()}>Preview</button>{" "}
    <button type="button" className="btn btn--small" disabled={run.isPending || preview.isPending} onClick={() => { edit(); setOpen(false); }}>Cancel preview</button>
    {sources.error ? <p className="error small" role="alert">{(sources.error as Error).message}</p> : null}
    {preview.error ? <p className="error small" role="alert">{(preview.error as Error).message}</p> : null}
    {run.error ? <p className="error small" role="alert">{(run.error as Error).message}</p> : null}
    {preview.data ? <div>
      <p><strong>{preview.data.knowledge_base}</strong> · {preview.data.source_name} ({preview.data.source_type}) · {preview.data.mode}</p>
      <ol>{preview.data.steps.map((step) => <li key={step}>{step}</li>)}</ol>
      <p className="small">Duration: {preview.data.duration}. Calls: {preview.data.calls}. {preview.data.web}</p>
      <p className="small">Writes: {preview.data.writes}</p>
      {preview.data.limitations.map((text) => <p key={text} className="muted small">{text}</p>)}
      <button type="button" className="btn btn--primary" disabled={run.isPending} onClick={() => run.mutate()}>{run.isPending ? "Starting…" : "Run sync"}</button>{" "}
      <button type="button" className="btn btn--small" disabled={run.isPending} onClick={edit}>Edit</button>
    </div> : null}
  </section>;
}
