import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { packs, type ExportOptions } from "../api/packs";
import { Button, Checkbox, Field, TextInput } from "../components/form";
import { canAllow, count, leftOutLine, nextLine, size } from "./words";
import { PublishPanel } from "./PublishPanel";
import { useJob } from "./useJob";
import "./packs.css";

export function ExportPackDialog({ knowledgeBase, name, onClose }: { knowledgeBase: string; name: string; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [recipient, setRecipient] = useState("");
  const [onward, setOnward] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);
  const job = useJob(jobId);
  const recipients = recipient.split(/\s+/).filter(Boolean);
  const [waitForMeaning, setWaitForMeaning] = useState(false);
  const options: ExportOptions = { recipients, onward, wait_for_meaning: waitForMeaning };
  const key = ["pack-preview", knowledgeBase, recipients.join(" "), onward];
  const preview = useQuery({ queryKey: key, queryFn: () => packs.preview(knowledgeBase, options), retry: false });
  const versions = useQuery({ queryKey: ["packs", knowledgeBase], queryFn: () => packs.versions(knowledgeBase), retry: false });
  const again = () => queryClient.invalidateQueries({ queryKey: ["pack-preview", knowledgeBase] });
  const start = useMutation({ mutationFn: () => packs.start(knowledgeBase, options), onSuccess: (made) => setJobId(made.job_id) });
  const allow = useMutation({ mutationFn: (source: string) => packs.share(knowledgeBase, source, { pack: "yes" }), onSuccess: again });
  const ask = useMutation({ mutationFn: () => packs.ask(knowledgeBase, options), onSuccess: again });
  const download = useMutation({ mutationFn: packs.download });
  useEffect(() => {
    if (job.done) void queryClient.invalidateQueries({ queryKey: ["packs", knowledgeBase] });
  }, [job.done, knowledgeBase, queryClient]);
  const report = preview.data;
  const failure = [preview, start, allow, ask, download].find((step) => step.isError)?.error as Error | undefined;
  return (
    <div className="modal-scrim" onClick={onClose}>
      <div className="modal packs" role="dialog" aria-modal="true" aria-label={`Share ${name}`} onClick={(event) => event.stopPropagation()}>
        <header className="modal__header">
          <h2>Export {name} as a pack</h2>
          <Button variant="icon" onClick={onClose} aria-label="Close">✕</Button>
        </header>
        <p className="muted small">
          One signed file with its documents and what search needs. Anyone who opens it gets an ordinary knowledge base, graph included.
          {" "}{report?.recall}
        </p>
        {preview.isLoading ? <p className="muted" role="status">Checking what may leave…</p> : null}
        {report ? (
          <>
            <p role="status">
              <strong>{count(report.documents, "document")}</strong> from {count(report.parts.filter((part) => part.documents).length, "source")} will leave.
            </p>
            {report.left_out.length ? (
              <section aria-label="Staying here">
                <h3>Staying here</h3>
                <ul className="packs__list">
                  {report.left_out.map((entry, at) => (
                    <li key={`${entry.source ?? ""}-${entry.code}-${at}`}>
                      <span>
                        {entry.source ? <strong>{entry.source}: </strong> : null}
                        {leftOutLine(entry)}
                      </span>
                      {canAllow(entry) ? (
                        <Button size="small" data-permission="sources.manage" disabled={allow.isPending} onClick={() => allow.mutate(entry.source as string)}>
                          Allow
                        </Button>
                      ) : null}
                    </li>
                  ))}
                </ul>
                {report.left_out.some((entry) => entry.code === "ORIGIN_NEEDS_APPROVAL" && entry.owner && entry.request !== "waiting") ? (
                  <Button size="small" pending={ask.isPending} onClick={() => ask.mutate()}>Ask their owners</Button>
                ) : null}
              </section>
            ) : null}
            {report.meaning_behind?.length ? (
              <>
                <p>
                  {count(report.meaning_behind.reduce((sum, part) => sum + part.passages, 0), "passage")} from{" "}
                  {report.meaning_behind.map((part) => part.source).join(", ")} can't be matched by meaning yet. They leave with words only.
                </p>
                <Checkbox checked={waitForMeaning} onChange={(event) => setWaitForMeaning(event.target.checked)} label="Wait until they are ready, then export" />
              </>
            ) : null}
            {report.next ? <p className="muted small">{nextLine(report.next)}</p> : null}
          </>
        ) : null}
        <Field label="Only this workspace may open it (optional)" hint="Paste the pack address the other workspace shows under Open a pack. Private documents leave only this way.">
          <TextInput value={recipient} onChange={(event) => setRecipient(event.target.value)} autoComplete="off" />
        </Field>
        <Checkbox checked={onward} onChange={(event) => setOnward(event.target.checked)} label="They may pass it on" />
        {failure ? <p className="error" role="alert">{failure.message}</p> : null}
        {job.failed ? <p className="error" role="alert">{job.failed}</p> : null}
        <footer className="modal__footer">
          <Button onClick={onClose}>Close</Button>
          <Button variant="primary" pending={start.isPending || job.running} disabled={!report?.documents} onClick={() => start.mutate()}>
            {job.running ? "Packing…" : "Export pack"}
          </Button>
        </footer>
        <PublishPanel knowledgeBase={knowledgeBase} recipients={recipients} onward={onward} ready={Boolean(report?.documents)} />
        {versions.data?.packs.length ? (
          <section aria-label="Exported packs">
            <h3>Exported</h3>
            <ul className="packs__list">
              {versions.data.packs.map((pack) => (
                <li key={pack.digest}>
                  <span>
                    {new Date(pack.created_at).toLocaleString()} · {count(pack.documents, "document")} · {size(pack.bytes)}
                    {pack.encrypted ? " · encrypted" : ""}
                  </span>
                  <Button size="small" disabled={!pack.available || download.isPending} onClick={() => download.mutate(pack)}>
                    {pack.available ? "Download" : "File removed"}
                  </Button>
                </li>
              ))}
            </ul>
          </section>
        ) : null}
      </div>
    </div>
  );
}
