import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { serving } from "../api/serving";
import { Button, Field, TextInput } from "../components/form";

export function InvitationPanel({ onAccepted }: { onAccepted: () => void }) {
  const queryClient = useQueryClient();
  const [text, setText] = useState("");
  const [name, setName] = useState("");
  const read = useMutation({ mutationFn: () => serving.inspect(text.trim()) });
  const accept = useMutation({
    mutationFn: () => serving.accept(text.trim(), name.trim() || undefined),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["knowledge-bases"] }),
  });
  const failure = (accept.error ?? read.error) as Error | null;
  const held = read.data;
  if (accept.isSuccess) {
    return (
      <section aria-label="Invitation">
        <p role="status"><strong>Accepted.</strong> It answers once {held?.from.name ?? "the other company"} confirms your company.</p>
        <Button size="small" onClick={onAccepted}>Done</Button>
      </section>
    );
  }
  return (
    <section aria-label="Invitation">
      <Field label="Or paste an invitation" hint="It lets this workspace ask a knowledge base another company serves. Nothing is copied here.">
        <TextInput
          value={text}
          placeholder="pheasant-invite:"
          autoComplete="off"
          onChange={(event) => {
            setText(event.target.value);
            read.reset();
          }}
        />
      </Field>
      {held ? (
        <>
          <p>
            <strong>{held.name}</strong>, served by <strong>{held.from.name}</strong>
            {held.from.tenant ? <span className="muted small"> · tenant <code className="packs__print">{held.from.tenant}</code></span> : null}
          </p>
          <p className="small">
            {held.mode === "answers" ? "Gives short answers only" : "Gives up to 8 short passages a question"}, {held.limits.per_minute} questions a minute
            {held.ends_at ? `, until ${new Date(held.ends_at).toLocaleDateString()}` : ""}.
          </p>
          <Field label="Name here">
            <TextInput value={name} placeholder={held.name} onChange={(event) => setName(event.target.value)} />
          </Field>
          <Button size="small" variant="primary" data-permission="security.manage" pending={accept.isPending} onClick={() => accept.mutate()}>Accept invitation</Button>
        </>
      ) : (
        <Button size="small" disabled={!text.trim().startsWith("pheasant-invite:")} pending={read.isPending} onClick={() => read.mutate()}>Read invitation</Button>
      )}
      {failure ? <p className="error" role="alert">{failure.message}</p> : null}
    </section>
  );
}
