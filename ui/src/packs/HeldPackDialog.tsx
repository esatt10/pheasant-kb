import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { packs, type HeldVersion, type VersionAction } from "../api/packs";
import { Button, Field, Select, TextInput } from "../components/form";
import { badgeLine, endLine, nextLine, sentence, statusAction } from "./words";
import { useJob } from "./useJob";
import "./packs.css";

export function HeldPackDialog({ knowledgeBase, name, onClose }: { knowledgeBase: string; name: string; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [jobId, setJobId] = useState<string | null>(null);
  const [feed, setFeed] = useState("");
  const job = useJob(jobId);
  const key = ["pack-held", knowledgeBase];
  const held = useQuery({ queryKey: key, queryFn: () => packs.held(knowledgeBase), retry: false, refetchInterval: job.running ? 3_000 : false });
  const again = () => {
    void queryClient.invalidateQueries({ queryKey: key });
    void queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] });
  };
  const act = useMutation({
    mutationFn: (action: VersionAction) => packs.act(knowledgeBase, action),
    onSuccess: (made) => {
      if (made?.job_id) setJobId(made.job_id);
      again();
    },
  });
  const follow = useMutation({ mutationFn: (changes: { updates?: "auto" | "manual"; feed?: string }) => packs.follow(knowledgeBase, changes), onSuccess: again });
  useEffect(() => {
    if (!job.done) return;
    void queryClient.invalidateQueries({ queryKey: ["pack-held", knowledgeBase] });
    void queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] });
  }, [job.done, knowledgeBase, queryClient]);
  const pack = held.data?.opened;
  const busy = act.isPending || job.running;
  const button = pack ? statusAction(pack.status) : null;
  const failure = [held, act, follow].find((step) => step.isError)?.error as Error | undefined;
  return (
    <div className="modal-scrim" onClick={onClose}>
      <div className="modal packs" role="dialog" aria-modal="true" aria-label={`${name}: pack versions`} onClick={(event) => event.stopPropagation()}>
        <header className="modal__header">
          <h2>{name}</h2>
          <Button variant="icon" onClick={onClose} aria-label="Close">✕</Button>
        </header>
        {held.isLoading ? <p className="muted" role="status">Loading…</p> : null}
        {pack ? (
          <>
            <p>{badgeLine(pack)}{pack.publisher ? ` · from ${pack.publisher}` : ""}</p>
            <div className="packs__status" role="status">
              <span>
                <strong>{sentence(job.running ? "working" : pack.status)}</strong>
                {pack.next && !job.running ? `: ${nextLine(pack.next)}` : ""}
              </span>
              {button ? (
                <Button size="small" variant="primary" data-permission="sources.manage" pending={busy} onClick={() => act.mutate(button.action)}>
                  {button.label}
                </Button>
              ) : null}
            </div>
            {pack.problem ? <p className="small muted">{sentence(pack.problem)}</p> : null}
            {pack.ends_at ? <p className="small">{endLine(pack.ends_at, pack.at_end)}</p> : null}
            {pack.needs_review?.length ? (
              <section aria-label="Notes to review">
                <h3>Your notes whose source changed</h3>
                <ul className="packs__list">
                  {pack.needs_review.map((flag) => (
                    <li key={flag.item}>
                      <span>{flag.path || flag.item}: {flag.reason}</span>
                      <Button size="small" disabled={busy} onClick={() => act.mutate({ action: "keep_note", item: flag.item })}>Keep it</Button>
                    </li>
                  ))}
                </ul>
              </section>
            ) : null}
            <Updates pack={pack} feed={feed} setFeed={setFeed} busy={follow.isPending} onChange={(changes) => follow.mutate(changes)} />
            {pack.versions?.length ? (
              <section aria-label="Versions kept here">
                <h3>Versions kept here</h3>
                <ul className="packs__list">
                  {pack.versions.map((version) => (
                    <Version key={version.digest} version={version} busy={busy} onRollback={() => act.mutate({ action: "rollback", version: version.version })} />
                  ))}
                </ul>
              </section>
            ) : null}
          </>
        ) : null}
        {held.data && !pack ? <p className="muted">This knowledge base was not opened from a pack.</p> : null}
        {failure ? <p className="error" role="alert">{failure.message}</p> : null}
        {job.failed ? <p className="error" role="alert">{job.failed}</p> : null}
        <footer className="modal__footer">
          <Button onClick={onClose}>Close</Button>
          {pack?.mode === "subscribe" ? (
            <Button data-permission="sources.manage" pending={act.isPending} disabled={job.running} onClick={() => act.mutate({ action: "check" })}>
              Check for updates
            </Button>
          ) : null}
        </footer>
      </div>
    </div>
  );
}

function Version({ version, busy, onRollback }: { version: HeldVersion; busy: boolean; onRollback: () => void }) {
  return (
    <li>
      <span>Version {version.version} · {new Date(version.held_at).toLocaleString()}</span>
      {version.current ? (
        <span className="pill pill--accent">Answering now</span>
      ) : (
        <Button size="small" data-permission="sources.manage" disabled={busy} onClick={onRollback}>Use this version</Button>
      )}
    </li>
  );
}

function Updates({ pack, feed, setFeed, busy, onChange }: {
  pack: { mode: string; updates?: string | null; feed?: string | null };
  feed: string;
  setFeed: (value: string) => void;
  busy: boolean;
  onChange: (changes: { updates?: "auto" | "manual"; feed?: string }) => void;
}) {
  if (pack.mode === "copy") return null;
  return (
    <details className="small">
      <summary>{pack.mode === "subscribe" ? `Updates: ${pack.updates === "manual" ? "when you choose" : "automatic"}` : "Keep it up to date"}</summary>
      {pack.mode === "subscribe" ? (
        <Field label="Take new versions" hint="Text the publisher withdraws is removed at once either way.">
          <Select data-permission="sources.manage" disabled={busy} value={pack.updates ?? "auto"} onChange={(event) => onChange({ updates: event.target.value as "auto" | "manual" })}>
            <option value="auto">Automatically</option>
            <option value="manual">When I choose</option>
          </Select>
        </Field>
      ) : null}
      <Field label="Update address" hint="The web address its publisher gave you. Leave it alone if you receive updates as files.">
        <span className="packs__choice">
          <TextInput compact value={feed} placeholder="https://" onChange={(event) => setFeed(event.target.value)} />
          <Button size="small" data-permission="sources.manage" disabled={busy || !feed.trim()} onClick={() => onChange({ feed: feed.trim() })}>Use it</Button>
        </span>
      </Field>
    </details>
  );
}
