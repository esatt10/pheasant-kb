import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { packs, type InspectedPack, type OpenMode } from "../api/packs";
import { Button, Checkbox, Field, SegmentedControl, TextInput } from "../components/form";
import { OPEN_MODES, count, endLine, modelLine, nextLine, size } from "./words";
import { InvitationPanel } from "./InvitationPanel";
import { useJob } from "./useJob";
import "./packs.css";

export function OpenPackDialog({ onClose, onOpened }: { onClose: () => void; onOpened: (id: string) => void }) {
  const queryClient = useQueryClient();
  const [pack, setPack] = useState<InspectedPack | null>(null);
  const [name, setName] = useState("");
  const [mode, setMode] = useState<OpenMode>("copy");
  const [feed, setFeed] = useState("");
  const [manual, setManual] = useState(false);
  const [ownModel, setOwnModel] = useState(false);
  const [opening, setOpening] = useState<{ job_id?: string; knowledge_base: string } | null>(null);
  const job = useJob(opening?.job_id ?? null);
  const address = useQuery({ queryKey: ["pack-address"], queryFn: packs.address, retry: false, staleTime: Infinity });
  const inspect = useMutation({ mutationFn: packs.inspect, onSuccess: setPack });
  const trust = useMutation({
    mutationFn: async (held: InspectedPack) => {
      await packs.trust(held.digest, held.signer.fingerprint);
      return packs.inspectAgain(held.digest);
    },
    onSuccess: setPack,
  });
  const open = useMutation({
    mutationFn: async (held: InspectedPack) => {
      const target = held.update_for?.[0];
      if (target) return { ...(await packs.act(target, { action: "update", pack: held.digest })), knowledge_base: target };
      return packs.open({
        pack: held.digest,
        name: name.trim() || undefined,
        again: Boolean(held.already_open),
        mode,
        ...(mode !== "copy" && ownModel ? { index: "pack" as const } : {}),
        ...(mode === "subscribe" ? { feed: feed.trim() || undefined, updates: manual ? ("manual" as const) : ("auto" as const) } : {}),
      });
    },
    onSuccess: (made) => {
      setOpening(made);
      if (!made.job_id) onOpened(made.knowledge_base);
    },
  });
  useEffect(() => {
    if (!job.done || !opening) return;
    void queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] });
    onOpened(opening.knowledge_base);
  }, [job.done, opening, onOpened, queryClient]);
  const failure = [inspect, trust, open].find((step) => step.isError)?.error as Error | undefined;
  const unknown = pack?.code === "PACK_SIGNER_UNKNOWN";
  const update = Boolean(pack?.update_for);
  const updates = pack?.update_for?.[0];
  return (
    <div className="modal-scrim" onClick={onClose}>
      <div className="modal packs" role="dialog" aria-modal="true" aria-label="Open a pack or invitation" onClick={(event) => event.stopPropagation()}>
        <header className="modal__header">
          <h2>Open a pack or invitation</h2>
          <Button variant="icon" onClick={onClose} aria-label="Close">✕</Button>
        </header>
        <Field label="Pack file (.pkpack)" hint="Nothing is added until you press Open.">
          <TextInput
            type="file"
            accept=".pkpack"
            disabled={inspect.isPending || Boolean(opening)}
            onChange={(event) => {
              const file = event.target.files?.[0];
              setPack(null);
              if (file) inspect.mutate(file);
            }}
          />
        </Field>
        {pack || inspect.isPending ? null : <InvitationPanel onAccepted={onClose} />}
        {inspect.isPending ? <p className="muted" role="status">Checking the file…</p> : null}
        {pack ? (
          <section aria-label="What it holds">
            <h3>{pack.name}</h3>
            {pack.description ? <p>{pack.description}</p> : null}
            <p className="small">
              {count(pack.counts.documents, "document")} · {size(pack.bytes)} · made {new Date(pack.created).toLocaleDateString()}
              {pack.encrypted ? " · encrypted for you" : ""}
              {pack.terms.licence ? ` · ${pack.terms.licence}` : ""}
            </p>
            <p className="small">
              Signed by {pack.signer.publisher || "an unnamed publisher"} <code className="packs__print">{pack.signer.fingerprint}</code>
            </p>
            <ul className="packs__list">
              {pack.sources.map((source, at) => (
                <li key={`${source.name}-${at}`}>
                  <span>{source.section ? `${source.section}: ` : ""}{source.name}</span>
                  <span className="muted small">{source.status === "included" ? count(source.documents, "document") : source.status}</span>
                </li>
              ))}
            </ul>
            {pack.partial ? <p className="small muted">Its publisher left some documents out.</p> : null}
            {pack.model ? <p className="small">{modelLine(pack.model)}</p> : null}
            {pack.terms.ends_at ? <p className="small"><strong>{endLine(pack.terms.ends_at, pack.terms.at_end)}</strong></p> : null}
            {unknown || update ? <p className="small">{nextLine(pack.next)}</p> : null}
            {update ? <p className="small">Version {pack.version}: {count(pack.changed, "document")} changed, {pack.removed ?? 0} removed.</p> : null}
            {pack.already_open ? <p className="small">This pack is already open as {pack.already_open}. Opening it again makes a second copy.</p> : null}
            {unknown || update ? null : (
              <>
                <Field label="How to open it" hint={OPEN_MODES.find((entry) => entry.value === mode)?.says}>
                  <SegmentedControl value={mode} onChange={setMode} options={OPEN_MODES} />
                </Field>
                <Field label="Name here">
                  <TextInput value={name} placeholder={pack.name} onChange={(event) => setName(event.target.value)} />
                </Field>
                {mode === "subscribe" ? (
                  <>
                    <Field label="Update address (optional)" hint="The web address its publisher gave you. Without one, open each update file here.">
                      <TextInput value={feed} placeholder="https://" autoComplete="off" onChange={(event) => setFeed(event.target.value)} />
                    </Field>
                    <Checkbox checked={manual} onChange={(event) => setManual(event.target.checked)} label="Let me choose when to update" />
                  </>
                ) : null}
                {mode !== "copy" && pack.model && !pack.model.match ? (
                  <Checkbox checked={ownModel} onChange={(event) => setOwnModel(event.target.checked)} label="Keep the pack's own search model instead of preparing it for yours" />
                ) : null}
              </>
            )}
          </section>
        ) : null}
        {failure ? <p className="error" role="alert">{failure.message}</p> : null}
        {job.failed ? <p className="error" role="alert">{job.failed}</p> : null}
        <footer className="modal__footer">
          <Button onClick={onClose}>Close</Button>
          {pack && unknown ? (
            <Button variant="primary" data-permission="security.manage" pending={trust.isPending} onClick={() => trust.mutate(pack)}>
              I checked it: trust this signer
            </Button>
          ) : (
            <Button variant="primary" data-permission="sources.manage" disabled={!pack || (update && !updates)} pending={open.isPending || job.running} onClick={() => pack && open.mutate(pack)}>
              {job.running ? (update ? "Updating…" : "Opening…") : update ? "Update" : mode === "subscribe" ? "Subscribe" : "Open"}
            </Button>
          )}
        </footer>
        {address.data ? (
          <details className="small">
            <summary>Your pack address</summary>
            <p className="muted">Give this to someone who wants to encrypt a pack so only this region can open it.</p>
            <code className="packs__print">{address.data.address}</code>
          </details>
        ) : null}
      </div>
    </div>
  );
}
