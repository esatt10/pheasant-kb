import { useState, type FormEvent } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Button, Select, TextInput, serviceErrorMessage } from "@pheasant/ui/components/form";
import { historyApi } from "./api";
import { VOICES, removedText, type Filters } from "./model";
import type { Turn, Voice } from "./types";

export function useRefresh() {
  const client = useQueryClient();
  return () => client.invalidateQueries({ queryKey: ["ai-history"] });
}

export function VoiceBadge({ voice }: { voice: Voice }) {
  return <span className={`aih-voice aih-voice--${voice}`}>{VOICES[voice]}</span>;
}

export function openLink(conversation: string, turn?: string): string {
  const params = new URLSearchParams({ open: conversation });
  if (turn) params.set("turn", turn);
  return `/ai-history?${params}`;
}

export function TurnLine({ turn }: { turn: Pick<Turn, "voice" | "text" | "speaker" | "mark" | "may_be_pasted" | "cut"> }) {
  return (
    <div className="aih-line">
      <p className="aih-line__who">
        <VoiceBadge voice={turn.voice} /> <span className="small muted">{turn.speaker}</span>
        {turn.may_be_pasted ? <span className="small muted">may include pasted text</span> : null}
        {turn.mark === "confirmed" ? <span className="pill pill--accent">You confirmed this</span> : null}
        {turn.mark === "wrong" ? <span className="pill pill--danger">You marked this wrong</span> : null}
      </p>
      <p className="aih-line__text">
        {turn.text}
        {turn.cut ? "…" : ""}
      </p>
    </div>
  );
}

export function Failure({ error, fallback }: { error: unknown; fallback: string }) {
  return error ? <p className="error" role="alert">{serviceErrorMessage(error, fallback)}</p> : null;
}

export function NameForm({
  label,
  name,
  action,
  pending,
  onSave,
  onCancel,
}: {
  label: string;
  name: string;
  action: string;
  pending: boolean;
  onSave: (name: string) => void;
  onCancel: () => void;
}) {
  const [value, setValue] = useState(name);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (value.trim()) onSave(value.trim());
  };
  return (
    <form className="aih-form" onSubmit={submit}>
      <label className="aih-form__field">
        <span className="small">{label}</span>
        <TextInput value={value} autoFocus onChange={(event) => setValue(event.target.value)} />
      </label>
      <Button type="submit" variant="primary" size="small" pending={pending} disabled={!value.trim()}>{action}</Button>
      <Button size="small" onClick={onCancel}>Cancel</Button>
    </form>
  );
}

export function PickForm({
  label,
  options,
  action,
  pending,
  onPick,
  onCancel,
}: {
  label: string;
  options: readonly { id: string; name: string }[];
  action: string;
  pending: boolean;
  onPick: (id: string) => void;
  onCancel: () => void;
}) {
  const [value, setValue] = useState("");
  return (
    <form
      className="aih-form"
      onSubmit={(event) => {
        event.preventDefault();
        if (value) onPick(value);
      }}
    >
      <label className="aih-form__field">
        <span className="small">{label}</span>
        <Select value={value} onChange={(event) => setValue(event.target.value)}>
          <option value="">Choose one</option>
          {options.map((option) => (
            <option key={option.id} value={option.id}>{option.name}</option>
          ))}
        </Select>
      </label>
      <Button type="submit" variant="primary" size="small" pending={pending} disabled={!value}>{action}</Button>
      <Button size="small" onClick={onCancel}>Cancel</Button>
    </form>
  );
}

export function ForgetBox({
  filters,
  everything = false,
  what,
  onDone,
  onCancel,
}: {
  filters: Filters;
  everything?: boolean;
  what: string;
  onDone: () => void;
  onCancel: () => void;
}) {
  const refresh = useRefresh();
  const [found, setFound] = useState<Record<string, number> | null>(null);
  const look = useMutation({
    mutationFn: () => historyApi.forget(filters, true, everything),
    onSuccess: (answer) => setFound(answer.would_remove ?? {}),
  });
  const forget = useMutation({
    mutationFn: () => historyApi.forget(filters, false, everything),
    onSuccess: () => {
      void refresh();
      onDone();
    },
  });
  const none = found !== null && !found.turns && !found.conversations;
  return (
    <div className="aih-forget" role="group" aria-label={`Forget ${what}`}>
      {found === null ? (
        <>
          <p>Forget {what}? I count first and remove nothing yet.</p>
          <Button variant="danger" size="small" pending={look.isPending} onClick={() => look.mutate()}>Count what would go</Button>
        </>
      ) : none ? (
        <p>There is nothing to forget here.</p>
      ) : (
        <>
          <p>
            This removes {removedText(found)}. It cannot be undone, and a later export won’t bring them back.
          </p>
          <Button variant="danger" size="small" pending={forget.isPending} onClick={() => forget.mutate()}>Forget them</Button>
        </>
      )}
      <Button size="small" onClick={onCancel}>{none ? "Close" : "Cancel"}</Button>
      <Failure error={look.error ?? forget.error} fallback="Nothing was forgotten." />
    </div>
  );
}

export function OpenConversation({ id, turn, children }: { id: string; turn?: string; children: string }) {
  return <Link to={openLink(id, turn)}>{children}</Link>;
}
