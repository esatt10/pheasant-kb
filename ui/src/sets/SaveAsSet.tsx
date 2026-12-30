import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Button, Field, TextInput, serviceErrorMessage } from "../components/form";
import { setsApi } from "./api";
import { runWords } from "./model";

export function SaveAsSet({ list }: { list: string }) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const save = useMutation({
    mutationFn: () => setsApi.save({ name: name.trim(), from_list: list }),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["agent-sets"] }),
  });
  if (save.data) {
    return <p role="status">Saved. Say “{runWords(save.data)}” to do these steps again. <Link to="/agent?view=sets">See your sets</Link></p>;
  }
  if (!open) return <Button onClick={() => setOpen(true)}>Save as a set</Button>;
  return (
    <form
      className="saveset"
      onSubmit={(event) => {
        event.preventDefault();
        if (name.trim()) save.mutate();
      }}
    >
      <div className="saveset__row">
        <Field label="Name of the set" hint="What was open becomes a blank that fills in by itself." error={save.isError ? serviceErrorMessage(save.error) : null}>
          <TextInput value={name} maxLength={80} autoFocus placeholder="Refresh an account" onChange={(event) => setName(event.target.value)} />
        </Field>
      </div>
      <div className="fixcard__actions">
        <Button type="submit" variant="primary" pending={save.isPending} disabled={!name.trim()}>Save it</Button>
        <Button onClick={() => setOpen(false)}>Not now</Button>
      </div>
    </form>
  );
}
