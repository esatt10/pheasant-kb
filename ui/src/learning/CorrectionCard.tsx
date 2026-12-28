import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useAim } from "../agent/aim";
import { Button, Field, Select, TextArea, TextInput, serviceErrorMessage } from "../components/form";
import { learningApi, type Correction, type CorrectionDraft } from "./api";
import { choicesOf, valueSays } from "./model";
import "./learning.css";

const ANSWERS = "answers";

export function CorrectionCard({ draft, onSaved, onClose }: {
  draft: CorrectionDraft;
  onSaved: (made: Correction) => void;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const { at } = useAim();
  const { suggested, subjects } = draft;
  const [where, setWhere] = useState(suggested ? `${suggested.subject}:${suggested.field}` : ANSWERS);
  const [correct, setCorrect] = useState(suggested?.value ?? draft.correct);
  const [wrong, setWrong] = useState(draft.wrong ?? "");
  const cut = where.indexOf(":");
  const subject = cut < 0 ? null : subjects[Number(where.slice(0, cut))];
  const field = subject?.fields.find((one) => one.key === where.slice(cut + 1)) ?? null;
  const choices = field ? choicesOf(field) : [];
  const save = useMutation({
    mutationFn: () =>
      at(() => learningApi.correct({
        correct: correct.trim(),
        question: draft.question,
        wrong: field ? null : wrong.trim() || null,
        documents: draft.documents,
        answer_id: draft.answer_id,
        ...(subject && field
          ? { target: { extension: subject.extension, source: subject.source, id: subject.id, field: field.key } }
          : {}),
      })),
    onSuccess: ({ correction }) => {
      void client.invalidateQueries();
      onSaved(correction);
    },
  });
  return (
    <form
      className="fixcard"
      aria-label="Check this correction"
      onSubmit={(event) => {
        event.preventDefault();
        if (correct.trim()) save.mutate();
      }}
    >
      <h2>Check this correction</h2>
      {draft.question ? <p className="muted">For: {draft.question}</p> : null}
      {subjects.length ? (
        <Field label="What to change">
          <Select value={where} onChange={(event) => setWhere(event.target.value)}>
            {draft.question || !suggested ? <option value={ANSWERS}>What answers say</option> : null}
            {subjects.map((one, at) => (
              <optgroup key={`${one.source}/${one.id}`} label={one.name}>
                {one.fields.map((entry) => <option key={entry.key} value={`${at}:${entry.key}`}>{one.name}: {entry.label}</option>)}
              </optgroup>
            ))}
          </Select>
        </Field>
      ) : null}
      {field ? (
        <p>Now: <strong>{valueSays(field.value)}</strong></p>
      ) : (
        <Field label="What was wrong (optional)">
          <TextArea rows={2} value={wrong} onChange={(event) => setWrong(event.target.value)} />
        </Field>
      )}
      <Field label="What is right" hint={field?.multiple ? "Separate several with commas" : undefined}>
        {choices.length ? (
          <Select value={correct} onChange={(event) => setCorrect(event.target.value)}>
            {choices.includes(correct) ? null : <option value={correct}>{correct || "Choose one"}</option>}
            {choices.map((option) => <option key={option} value={option}>{valueSays(field?.type === "boolean" ? option === "true" : option)}</option>)}
          </Select>
        ) : field ? (
          <TextInput value={correct} onChange={(event) => setCorrect(event.target.value)} />
        ) : (
          <TextArea rows={3} value={correct} onChange={(event) => setCorrect(event.target.value)} />
        )}
      </Field>
      <p className="muted">
        {field ? "The company page changes, and answers use the new value from now on." : "Answers and search use this from now on."}{" "}
        Questions about an earlier date still get the earlier answer.
      </p>
      {draft.can_correct ? null : <p className="msg__hint">You can read here but not change it. Ask an editor to save this.</p>}
      {save.isError ? <p className="error" role="alert">{serviceErrorMessage(save.error)}</p> : null}
      <div className="fixcard__actions">
        <Button type="submit" variant="primary" pending={save.isPending} disabled={!draft.can_correct || !correct.trim()}>Save correction</Button>
        <Button onClick={onClose}>Cancel</Button>
      </div>
    </form>
  );
}

export function CorrectionSaved({ made, onAskAgain }: { made: Correction; onAskAgain?: () => void }) {
  const client = useQueryClient();
  const { at } = useAim();
  const undo = useMutation({
    mutationFn: () => at(() => learningApi.undoCorrection(made.id)),
    onSuccess: () => client.invalidateQueries(),
  });
  if (undo.isSuccess) return <p className="fixcard__done" role="status">Correction undone. Answers go by the sources again.</p>;
  return (
    <div className="fixcard__done" role="status">
      <span>Saved: {made.field ? `${made.field.label} is now ${made.correct}.` : "answers use this from now on."}</span>
      {onAskAgain ? <Button size="small" onClick={onAskAgain}>Ask again</Button> : null}
      <Button size="small" pending={undo.isPending} onClick={() => undo.mutate()}>Undo</Button>
      {undo.isError ? <span className="error">{serviceErrorMessage(undo.error)}</span> : null}
    </div>
  );
}
