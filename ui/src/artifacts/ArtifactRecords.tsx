import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { CandidateReview } from "./CandidateReview";
import { Button, Checkbox, Field, Select, TextArea } from "../components/form";

export function ArtifactRecords() {
  const client = useQueryClient();
  const [text, setText] = useState("");
  const [scope, setScope] = useState("user");
  const [history, setHistory] = useState(false);
  const [supersedes, setSupersedes] = useState<string | null>(null);
  const records = useQuery({ queryKey: ["artifact-records", history], queryFn: () => api.artifactRecords({ current_only: !history }) });
  const save = useMutation({
    mutationFn: () => api.recordArtifact({ text, scope, supersedes }),
    onSuccess: () => {
      setText("");
      setSupersedes(null);
      client.invalidateQueries({ queryKey: ["artifact-records"] });
      client.invalidateQueries({ queryKey: ["artifacts"] });
      client.invalidateQueries({ queryKey: ["browse"] });
    },
  });
  return <section className="card artifact-records">
    <h2>Knowledge records</h2>
    <p className="muted small">Corrections create a new artifact and retain the evidence and earlier version.</p>
    <Field label="Artifact content">
      <TextArea className="artifact-records__editor" value={text} onChange={event => setText(event.target.value)} aria-label="Artifact content" />
    </Field>
    <div className="artifact-records__actions">
    <label className="field">Scope <Select value={scope} onChange={event => setScope(event.target.value)}>
      <option value="user">Personal</option><option value="session">Session</option><option value="org">Shared</option>
    </Select></label>
    <Button data-permission="artifacts.manage"  disabled={!text.trim() || save.isPending} onClick={() => save.mutate()}>
      {save.isPending ? "Saving…" : supersedes ? "Save correction" : "Save artifact"}
    </Button>
    {supersedes ? <Button data-permission="artifacts.manage"  onClick={() => { setSupersedes(null); setText(""); }}>Cancel correction</Button> : null}
    </div>
    {save.isError ? <p className="error">{(save.error as Error).message}</p> : null}
    {records.isError ? <p className="error">{(records.error as Error).message}</p> : null}
    <p className="muted small">{records.data?.records.length ?? 0} current knowledge records</p>
    <label><Checkbox checked={history} onChange={event => setHistory(event.target.checked)} /> Include history</label>
    <details><summary>Review knowledge records</summary>
      {records.data?.records.map(record => <article key={record.record_id} className="memory-card">
        <p>{record.text}</p><span className="badge">{record.scope}</span>
        <Button data-permission="artifacts.manage" size="small" onClick={() => { setText(record.text); setScope(record.scope); setSupersedes(record.record_id); }}>Correct</Button>
      </article>)}
    </details>
    <CandidateReview />
  </section>;
}
