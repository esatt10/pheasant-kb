import { useEffect, useRef, useState } from "react";
import { Button, Field, FormActions, TextArea, serviceErrorMessage } from "../components/form";
import { useSession } from "../state/session";
import { useUiExtensions } from "../extensions";
import {
  STATE_LABELS,
  VERDICT_LABELS,
  fixesFor,
  passageParts,
  passageTarget,
  type Draft,
  type DraftSentence,
  type FixAction,
} from "./model";

export interface Fix {
  action: FixAction;
  text?: string;
  instruction?: string;
}

export function DraftEvidence({
  draft,
  sentence,
  pending,
  error,
  note,
  onFix,
  onClose,
  onChanged,
}: {
  draft: Draft;
  sentence: DraftSentence;
  pending: FixAction | null;
  error: unknown;
  note: string | null;
  onFix: (fix: Fix) => void;
  onClose: () => void;
  onChanged: () => void;
}) {
  const { dispatch } = useSession();
  const panel = useRef<HTMLElement>(null);
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState("");
  const extra = useUiExtensions().flatMap((extension) => extension.draftActions ?? []);
  useEffect(() => {
    setEditing(false);
    panel.current?.scrollIntoView({ block: "nearest" });
  }, [sentence.id, draft.revision]);
  const passages = draft.sources.filter((source) => sentence.citations.includes(source.index));
  const start = () => {
    setText(`${(sentence.cells ?? [sentence.text]).join(" | ")}${sentence.citations.map((n) => ` [${n}]`).join("")}`);
    setEditing(true);
  };
  return (
    <aside
      className="draft-evidence"
      aria-label="What backs this sentence"
      ref={panel}
      onKeyDown={(event) => {
        if (event.key === "Escape") onClose();
      }}
    >
      <header className="draft-evidence__head">
        <strong className="draft-state" data-state={sentence.state}>
          {STATE_LABELS[sentence.state]}
        </strong>
        <Button variant="icon" size="small" aria-label="Close" onClick={onClose}>
          ✕
        </Button>
      </header>
      {sentence.stale_note ? <p className="draft-note">{sentence.stale_note}</p> : null}
      {sentence.check?.note ? <p className="draft-note">{sentence.check.note}</p> : null}
      {sentence.state !== "backed" && sentence.check?.claims.length ? (
        <ul className="draft-claims">
          {sentence.check.claims.map((claim, at) => (
            <li key={at}>
              {claim.claim} <span className="draft-note">{VERDICT_LABELS[claim.verdict]}</span>
            </li>
          ))}
        </ul>
      ) : null}
      {editing ? (
        <div className="draft-edit">
          <Field label="Sentence" hint="Write [1] to cite source 1. Only this sentence is checked again.">
            <TextArea autoFocus rows={3} value={text} maxLength={2000} onChange={(event) => setText(event.target.value)} />
          </Field>
          <FormActions>
            <Button variant="primary" size="small" pending={pending === "edit"} disabled={!text.trim()} onClick={() => onFix({ action: "edit", text })}>
              Save sentence
            </Button>
            <Button size="small" onClick={() => setEditing(false)}>
              Cancel
            </Button>
          </FormActions>
        </div>
      ) : (
        <div className="draft-fixes" role="group" aria-label="Fix this sentence">
          {fixesFor(sentence).map(({ action, label }) => (
            <Button
              key={action}
              size="small"
              data-permission="artifacts.manage"
              pending={pending === action}
              disabled={pending !== null}
              onClick={() => (action === "edit" ? start() : onFix({ action }))}
            >
              {label}
            </Button>
          ))}
          {extra.map((action) =>
            action.applies && !action.applies(draft, sentence) ? null : (
              <Button key={action.id} size="small" disabled={pending !== null} onClick={() => void Promise.resolve(action.run(draft, sentence)).then(onChanged)}>
                {action.label}
              </Button>
            ),
          )}
        </div>
      )}
      {note ? <p className="draft-note" role="status">{note}</p> : null}
      {error ? <p className="error small" role="alert">{serviceErrorMessage(error)}</p> : null}
      {passages.map((source) => (
        <figure key={source.index} className="draft-passage">
          <figcaption>
            <span className="draft-cite">{source.index}</span>
            <Button
              variant="plain"
              className="draft-passage__path"
              disabled={source.availability !== "captured" || source.status === "gone" || source.origin === "served"}
              title={source.origin === "served" ? `Quoted from ${source.source}, kept as it was read` : "Open the document at this passage"}
              onClick={() =>
                dispatch({
                  type: "open-file",
                  file: {
                    source: source.source,
                    path: source.path,
                    ...passageTarget(source, sentence),
                  },
                })
              }
            >
              {source.source}/{source.path}
            </Button>
          </figcaption>
          {source.origin === "served" ? (
            source.validity ? <p className="draft-note">{source.validity.note}</p> : null
          ) : source.status !== "current" ? (
            <p className="draft-note">{source.status === "gone" ? "This document is no longer here." : "This document changed since the draft was checked."}</p>
          ) : null}
          {source.availability === "captured" ? (
            <blockquote>
              {passageParts(source, sentence).map((part, at) => (part.match ? <mark key={at}>{part.text}</mark> : <span key={at}>{part.text}</span>))}
            </blockquote>
          ) : (
            <p className="draft-note">This passage is not shared with you.</p>
          )}
        </figure>
      ))}
      {!passages.length ? (
        <p className="draft-note">
          {sentence.origin === "added"
            ? "Pheasant wrote this to fill a gap. No passage says it, so check it before you rely on it."
            : "This sentence cites no passage."}
        </p>
      ) : null}
    </aside>
  );
}
