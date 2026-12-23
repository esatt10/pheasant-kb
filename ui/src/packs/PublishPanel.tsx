import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { packs, type PublishChoice } from "../api/packs";
import { Button, Field, Select, TextInput } from "../components/form";
import { count, endLine, size } from "./words";
import { useJob } from "./useJob";

export function PublishPanel({ knowledgeBase, recipients, onward, ready }: { knowledgeBase: string; recipients: string[]; onward: boolean; ready: boolean }) {
  const queryClient = useQueryClient();
  const [ends, setEnds] = useState("");
  const [atEnd, setAtEnd] = useState<"lock" | "frozen">("frozen");
  const [jobId, setJobId] = useState<string | null>(null);
  const job = useJob(jobId);
  const key = ["pack-held", knowledgeBase];
  const held = useQuery({ queryKey: key, queryFn: () => packs.held(knowledgeBase), retry: false });
  const published = held.data?.published ?? null;
  const publish = useMutation({
    mutationFn: (confirm: boolean) => {
      const first: PublishChoice = { recipients, onward, ...(ends ? { ends_at: ends, at_end: atEnd } : {}) };
      return packs.publish(knowledgeBase, { ...(published ? (ends ? { ends_at: ends, at_end: atEnd } : {}) : first), confirm });
    },
    onSuccess: (made) => setJobId(made.job_id),
  });
  useEffect(() => {
    if (!job.done) return;
    void queryClient.invalidateQueries({ queryKey: ["pack-held", knowledgeBase] });
    void queryClient.invalidateQueries({ queryKey: ["packs", knowledgeBase] });
  }, [job.done, knowledgeBase, queryClient]);
  if (!held.data) return null;
  const review = /confirm/i.test(job.failed ?? "");
  return (
    <details className="packs__publish" open={Boolean(published)}>
      <summary>{published ? `Published: version ${published.version}` : "Publish it for subscribers"}</summary>
      <p className="small muted">
        Subscribers keep a read-only copy that follows your versions. Each new version sends only what changed.
      </p>
      {published ? (
        <>
          <p className="small">
            {published.ends_at ? endLine(published.ends_at, published.at_end) : "No end date."}
            {published.redactions ? ` ${count(published.redactions, "document")} withdrawn from every version.` : ""}
          </p>
          <p className="small">
            To share updates, put this folder on any web server and give subscribers its address:
            {" "}<code className="packs__print">/exports/{published.channel}</code>
          </p>
          <ul className="packs__list" aria-label="Published versions">
            {published.versions.slice(0, 5).map((version) => (
              <li key={version.digest}>
                <span>
                  Version {version.version} · {new Date(version.created_at).toLocaleString()} · {size(version.bytes)}
                  {version.update_bytes ? ` · update ${size(version.update_bytes)}` : ""}
                </span>
              </li>
            ))}
          </ul>
        </>
      ) : null}
      <div className="packs__choice">
        <Field label={published ? "New end date (optional)" : "Ends on (optional)"}>
          <TextInput type="date" value={ends} onChange={(event) => setEnds(event.target.value)} />
        </Field>
        {ends ? (
          <Field label="When it ends">
            <Select value={atEnd} onChange={(event) => setAtEnd(event.target.value as "lock" | "frozen")}>
              <option value="frozen">They keep the last version</option>
              <option value="lock">It closes for them</option>
            </Select>
          </Field>
        ) : null}
      </div>
      {publish.isError ? <p className="error" role="alert">{(publish.error as Error).message}</p> : null}
      {job.failed ? <p className="error" role="alert">{job.failed}</p> : null}
      <div className="packs__choice">
        <Button data-permission="sources.manage" disabled={!ready} pending={publish.isPending || job.running} onClick={() => publish.mutate(false)}>
          {job.running ? "Publishing…" : published ? "Publish the next version" : "Publish"}
        </Button>
        {review ? (
          <Button variant="danger" data-permission="sources.manage" disabled={!ready} pending={publish.isPending} onClick={() => publish.mutate(true)}>
            Publish without them
          </Button>
        ) : null}
      </div>
      {published ? <Withdraw knowledgeBase={knowledgeBase} /> : null}
    </details>
  );
}

function Withdraw({ knowledgeBase }: { knowledgeBase: string }) {
  const queryClient = useQueryClient();
  const [source, setSource] = useState("");
  const [path, setPath] = useState("");
  const parts = useQuery({ queryKey: ["portability", knowledgeBase], queryFn: () => packs.portability(knowledgeBase), retry: false, staleTime: 30_000 });
  const redact = useMutation({
    mutationFn: () => packs.redact(knowledgeBase, source, [path.trim()]),
    onSuccess: () => {
      setPath("");
      void queryClient.invalidateQueries({ queryKey: ["pack-held", knowledgeBase] });
    },
  });
  const same = redact.data?.same_text ?? [];
  return (
    <details className="small">
      <summary>Withdraw a document from every version</summary>
      <p className="muted">
        It is removed here, from every version you published, and from every subscriber when they next connect. This cannot be undone.
      </p>
      <Field label="Source">
        <Select value={source} onChange={(event) => setSource(event.target.value)}>
          <option value="">Choose a source</option>
          {parts.data?.parts.map((part) => <option key={part.source} value={part.source}>{part.source}</option>)}
        </Select>
      </Field>
      <Field label="Document path" hint="As it appears in the source, such as guides/firing.md.">
        <TextInput value={path} autoComplete="off" onChange={(event) => setPath(event.target.value)} />
      </Field>
      <Button size="small" variant="danger" data-permission="sources.manage" disabled={!source || !path.trim()} pending={redact.isPending} onClick={() => redact.mutate()}>
        Withdraw it everywhere
      </Button>
      {redact.isError ? <p className="error" role="alert">{(redact.error as Error).message}</p> : null}
      {redact.isSuccess ? (
        <p role="status">
          Withdrawn.{same.length ? ` The same text is also in ${same.map((held) => `${held.source}/${held.path}`).join(", ")}.` : ""}
        </p>
      ) : null}
    </details>
  );
}
