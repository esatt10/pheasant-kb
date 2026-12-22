import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { ExaWebsetPreview } from "../api/types";
import { Button, Field, TextInput } from "../components/form";

export function ExaWebsetLink() {
  const queryClient = useQueryClient();
  const research = useQuery({ queryKey: ["web-research", "webset-link"], queryFn: () => api.webResearch(), staleTime: 30_000 });
  const connected = Boolean(research.data?.exa?.connected);
  const [websetId, setWebsetId] = useState("");
  const [name, setName] = useState("");
  const [tableName, setTableName] = useState("webset");
  const [preview, setPreview] = useState<ExaWebsetPreview | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const look = useMutation({
    mutationFn: () => api.previewExaWebset(websetId.trim()),
    onSuccess: (found) => {
      setPreview(found);
      setError(null);
      if (!name.trim()) setName((found.title || found.webset_id).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, ""));
    },
    onError: (err) => setError((err as Error).message),
  });
  const link = useMutation({
    mutationFn: async () => {
      const linked = await api.linkExaWebset({ name: name.trim(), webset_id: websetId.trim(), table_name: tableName.trim() || null });
      await api.syncSource(linked.source.name);
      return linked;
    },
    onSuccess: (linked) => {
      setMessage(`Linked ${linked.source.name}; its first sync has started.`);
      setError(null);
      setPreview(null);
      setWebsetId("");
      setName("");
      queryClient.invalidateQueries({ queryKey: ["sources"] });
    },
    onError: (err) => setError((err as Error).message),
  });
  return (
    <section className="connections exa-webset-link" aria-labelledby="exa-webset-heading">
      <h2 id="exa-webset-heading">Link an Exa Webset</h2>
      <p className="muted small">
        Bring a Webset in by its id, read-only: one document per item and a table to query.
      </p>
      {!connected ? (
        <p className="muted small">Connect Exa first under Connections below (an Admin adds the workspace key).</p>
      ) : null}
      {error ? <div className="banner banner--error" role="status">{error}</div> : null}
      {message ? <p className="small" role="status">{message}</p> : null}
      <Field label="Webset id">
        <TextInput value={websetId} onChange={(e) => setWebsetId(e.target.value)} disabled={!connected} placeholder="webset_..." />
      </Field>
      <Button size="small" onClick={() => look.mutate()} disabled={!connected || !websetId.trim() || look.isPending}>
        Preview
      </Button>
      {preview ? (
        <div className="exa-webset-link__preview">
          <p>
            <strong>{preview.title || preview.webset_id}</strong>
            {preview.entity ? ` · ${preview.entity}` : ""}
            {preview.item_count != null ? ` · ${preview.item_count} items` : ""}
          </p>
          {preview.criteria.length ? (
            <ul className="small">
              {preview.criteria.map((criterion) => <li key={criterion}>{criterion}</li>)}
            </ul>
          ) : null}
          {preview.enrichments.length ? (
            <p className="muted small">
              Enrichments: {preview.enrichments.map((e) => e.title + (e.contact ? " (left out)" : "")).join(", ")}
            </p>
          ) : null}
          <Field label="Source name">
            <TextInput value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
          <Field label="Table name">
            <TextInput value={tableName} onChange={(e) => setTableName(e.target.value)} />
          </Field>
          <Button onClick={() => link.mutate()} disabled={!name.trim() || link.isPending}>
            Link and sync
          </Button>
        </div>
      ) : null}
    </section>
  );
}
