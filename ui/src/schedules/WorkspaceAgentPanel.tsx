import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Checkbox, Field, Fieldset, TextInput, serviceErrorMessage } from "../components/form";
import { SkeletonRows } from "../components/Skeleton";
import { schedulesApi, type WorkspaceAgent } from "./api";

const KEY = ["workspace-agent"];

export function WorkspaceAgentPanel() {
  const client = useQueryClient();
  const found = useQuery({ queryKey: KEY, queryFn: schedulesApi.agent });
  const [open, setOpen] = useState(false);
  const answer = useMutation({
    mutationFn: (yes: boolean) => schedulesApi.changeAgent({ answer: yes }),
    onSuccess: (now) => client.setQueryData(KEY, now),
  });
  if (found.isLoading) return <SkeletonRows label="Loading the Workspace agent" />;
  if (!found.data) return <p className="error" role="alert">{serviceErrorMessage(found.error)}</p>;
  const agent = found.data;
  const people = agent.people.filter((one) => one.answers).map((one) => one.person);
  return (
    <section className="taskcard" aria-label="Workspace agent">
      <h2>{agent.name}</h2>
      {agent.on ? null : <p className="msg__hint">Workspace schedules are off. Turn them on in Admin, Agents, Schedules.</p>}
      <dl className="taskcard__rows">
        <div><dt>Answers for it</dt><dd>{people.length ? people.join(", ") : "Nobody yet. It runs nothing until an Admin does."}</dd></div>
        <div><dt>May do</dt><dd>{agent.may.length ? `${agent.may.length} of ${agent.actions.length} actions` : "Only read and report"}</dd></div>
        <div><dt>Where</dt><dd>{agent.knowledge_bases.join(", ") || "In no knowledge base yet"}</dd></div>
      </dl>
      <div className="taskcard__actions">
        <Button pending={answer.isPending} disabled={!agent.can_change} onClick={() => answer.mutate(!agent.you_answer)}>
          {agent.you_answer ? "Stop answering for it" : "I answer for it"}
        </Button>
        <Button aria-expanded={open} disabled={!agent.can_change} onClick={() => setOpen(!open)}>{open ? "Close" : "Change its rights"}</Button>
      </div>
      {answer.isError ? <p className="error small" role="alert">{serviceErrorMessage(answer.error)}</p> : null}
      {open ? <Rights agent={agent} onDone={(now) => { client.setQueryData(KEY, now); setOpen(false); }} /> : null}
    </section>
  );
}

function Rights({ agent, onDone }: { agent: WorkspaceAgent; onDone: (now: WorkspaceAgent) => void }) {
  const [name, setName] = useState(agent.name);
  const [may, setMay] = useState(agent.may);
  const [bases, setBases] = useState(agent.knowledge_bases);
  const save = useMutation({
    mutationFn: () => schedulesApi.changeAgent({ name, may, knowledge_bases: bases }),
    onSuccess: onDone,
  });
  const areas = [...new Set(agent.actions.map((one) => one.area))];
  return (
    <form className="taskcard__change" onSubmit={(event) => { event.preventDefault(); save.mutate(); }}>
      <Field label="Name"><TextInput value={name} maxLength={60} onChange={(event) => setName(event.target.value)} /></Field>
      <Fieldset legend="Where it may work">
        {agent.bases.map((base) => <Checkbox key={base.id} label={base.name} checked={bases.includes(base.id)} onChange={() => setBases(toggled(bases, base.id))} />)}
      </Fieldset>
      {areas.map((area) => (
        <Fieldset key={area} legend={area || "Other"}>
          {agent.actions.filter((one) => one.area === area).map((one) => (
            <Checkbox key={one.do} label={one.asks_first ? `${one.does} It asks first.` : one.does} checked={may.includes(one.do)} onChange={() => setMay(toggled(may, one.do))} />
          ))}
        </Fieldset>
      ))}
      <div className="taskcard__actions"><Button type="submit" variant="primary" pending={save.isPending}>Save its rights</Button></div>
      {save.isError ? <p className="error small" role="alert">{serviceErrorMessage(save.error)}</p> : null}
    </form>
  );
}

const toggled = (held: string[], one: string) => (held.includes(one) ? held.filter((other) => other !== one) : [...held, one]);
