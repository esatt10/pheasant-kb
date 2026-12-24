import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { serving, type Grant, type ServeChoice, type ServeMode } from "../api/serving";
import { Button, Checkbox, Field, NumberInput, SegmentedControl, TextInput } from "../components/form";
import { count, grantLine, grantStatus, nextLine, sentence } from "./words";
import "./packs.css";

const MODES = [
  { value: "passages", label: "Short passages" },
  { value: "answers", label: "Answers only" },
] as const;

const usable = (choice: ServeChoice) => choice.allowed || (choice.waiting && Boolean(choice.owner) && Boolean(choice.part));

export function ServeDialog({ knowledgeBase, name, onClose }: { knowledgeBase: string; name: string; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [left, setLeft] = useState<string[]>([]);
  const [mode, setMode] = useState<ServeMode>("passages");
  const [person, setPerson] = useState("");
  const [ends, setEnds] = useState("");
  const [perMinute, setPerMinute] = useState("");
  const [share, setShare] = useState("");
  const [invitation, setInvitation] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const preview = useQuery({ queryKey: ["serve-preview", knowledgeBase], queryFn: () => serving.preview(knowledgeBase), retry: false });
  const grants = useQuery({ queryKey: ["grants", knowledgeBase], queryFn: () => serving.grants(knowledgeBase), retry: false });
  const told = (grant: Grant) => {
    setCopied(false);
    setInvitation(grant.invitation ?? null);
    void queryClient.invalidateQueries({ queryKey: ["grants", knowledgeBase] });
  };
  const sources = preview.data?.sources ?? [];
  const open = sources.filter(usable);
  const chosen = open.filter((choice) => !left.includes(choice.source)).map((choice) => choice.source);
  const start = useMutation({
    mutationFn: () =>
      serving.serve(knowledgeBase, {
        sources: chosen,
        mode,
        ...(perMinute ? { per_minute: Number(perMinute) } : {}),
        ...(share ? { share: Number(share) / 100 } : {}),
        ...(ends ? { ends_at: ends } : {}),
        ...(person.trim() ? { person: person.trim() } : {}),
      }),
    onSuccess: told,
  });
  const confirm = useMutation({ mutationFn: (grant: string) => serving.confirm(knowledgeBase, grant), onSuccess: told });
  const end = useMutation({ mutationFn: (grant: string) => serving.end(knowledgeBase, grant), onSuccess: told });
  const failure = [preview, grants, start, confirm, end].find((step) => step.isError)?.error as Error | undefined;
  const limits = preview.data?.limits;
  const live = (grants.data?.grants ?? []).filter((grant) => grant.status !== "ended");
  return (
    <div className="modal-scrim" onClick={onClose}>
      <div className="modal packs" role="dialog" aria-modal="true" aria-label={`Serve ${name}`} onClick={(event) => event.stopPropagation()}>
        <header className="modal__header">
          <h2>Serve {name}</h2>
          <Button variant="icon" onClick={onClose} aria-label="Close">✕</Button>
        </header>
        <p className="muted small">
          Someone else asks it questions and gets short passages back. Nothing is copied to them, and you can end it at any time.
        </p>
        {invitation ? (
          <section aria-label="Invitation" className="packs__invite">
            <p role="status"><strong>Send this invitation to an Admin at the other company.</strong> It works once, for 7 days, and is shown only now. After they accept, confirm them here.</p>
            <code className="packs__print">{invitation}</code>
            <Button size="small" onClick={() => void navigator.clipboard.writeText(invitation).then(() => setCopied(true))}>{copied ? "Copied" : "Copy"}</Button>
          </section>
        ) : null}
        {live.length ? (
          <section aria-label="Who may ask">
            <h3>Who may ask</h3>
            <ul className="packs__list">
              {live.map((grant) => (
                <li key={grant.grant}>
                  <span>
                    <strong>{grant.who.name ?? "Invited company"}</strong>
                    {grant.who.tenant ? <span className="muted small"> · tenant <code className="packs__print">{grant.who.tenant}</code></span> : null}
                    <span className="small"> · {grantStatus(grant.status)}</span>
                    <br />
                    <span className="muted small">{grantLine(grant)}</span>
                    {grant.why ? <><br /><span className="small">{sentence(grant.why)}</span></> : null}
                    {grant.parts.some((part) => part.near) ? <><br /><strong className="small">Close to its limit for this month.</strong></> : null}
                    {grant.next ? <><br /><span className="muted small">{nextLine(grant.next)}</span></> : null}
                  </span>
                  <span className="packs__choice">
                    {["accepted", "draft", "paused", "expired"].includes(grant.status) ? (
                      <Button size="small" variant="primary" disabled={confirm.isPending} onClick={() => confirm.mutate(grant.grant)}>
                        {grant.status === "accepted" ? "Confirm this company" : grant.status === "paused" ? "Take it over" : "Send a new invitation"}
                      </Button>
                    ) : null}
                    <Button size="small" disabled={end.isPending} onClick={() => end.mutate(grant.grant)}>End</Button>
                  </span>
                </li>
              ))}
            </ul>
          </section>
        ) : null}
        {preview.isLoading ? <p className="muted" role="status">Checking what may be served…</p> : null}
        {preview.data ? (
          <section aria-label="Serve it to someone new">
            <h3>Serve it to someone new</h3>
            <p className="small">{chosen.length} of {count(sources.length, "source")} served. Sources you add later stay out until you add them here.</p>
            <ul className="packs__list">
              {sources.map((choice) => (
                <li key={choice.source}>
                  <Checkbox
                    checked={chosen.includes(choice.source)}
                    disabled={!usable(choice)}
                    onChange={(event) => setLeft(event.target.checked ? left.filter((held) => held !== choice.source) : [...left, choice.source])}
                    label={choice.part ? `${choice.part}: ${choice.source}` : choice.source}
                  />
                  {choice.reason ? <span className="muted small">{usable(choice) ? `${choice.owner} will be asked first` : sentence(choice.reason)}</span> : null}
                </li>
              ))}
            </ul>
            {preview.data.answers_available ? (
              <Field label="What they get" hint={mode === "answers" ? "Your model writes a short answer and you pay for it. No passage leaves." : "Up to 8 passages of 500 characters a question."}>
                <SegmentedControl value={mode} onChange={setMode} options={MODES} />
              </Field>
            ) : null}
            <Field label="Colleague's sign-in address (optional)" hint="Leave empty to invite another company. A colleague can only ask questions.">
              <TextInput type="email" value={person} autoComplete="off" onChange={(event) => setPerson(event.target.value)} />
            </Field>
            <Field label="Ends on (optional)">
              <TextInput type="date" value={ends} onChange={(event) => setEnds(event.target.value)} />
            </Field>
            <details className="small">
              <summary>Limits</summary>
              <Field label="Questions a minute">
                <NumberInput min={1} value={perMinute} placeholder={String(limits?.per_minute ?? 60)} onChange={(event) => setPerMinute(event.target.value)} />
              </Field>
              <Field label="Share of its passages in 30 days (%)" hint="At least 200 passages are always allowed.">
                <NumberInput min={1} max={100} value={share} placeholder={String(Math.round((limits?.share ?? 0.1) * 100))} onChange={(event) => setShare(event.target.value)} />
              </Field>
            </details>
            {preview.data.stops_with_this_computer ? <p className="small"><strong>This runs on your computer. It stops answering when the computer is off or asleep.</strong></p> : null}
          </section>
        ) : null}
        {failure ? <p className="error" role="alert">{failure.message}</p> : null}
        <footer className="modal__footer">
          <Button onClick={onClose}>Close</Button>
          <Button variant="primary" disabled={!chosen.length} pending={start.isPending} onClick={() => start.mutate()}>
            {person.trim() ? "Let them ask" : "Create invitation"}
          </Button>
        </footer>
      </div>
    </div>
  );
}
