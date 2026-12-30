import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Checkbox, Field, FormActions, Select, TextInput, serviceErrorMessage } from "../components/form";
import { sessionsApi } from "../session/records";
import { actionsByArea, type AgentAction } from "../session/recordsModel";
import { setsApi } from "./api";
import { draftOf, emptyStep, moved, problemOf, rawOf, without, type ActionSet, type Draft, type DraftStep, type SetList } from "./model";

const words = (name: string) => `${name.charAt(0).toUpperCase()}${name.slice(1).replace(/_/g, " ")}`;

export function SetEditor({ held, listing, onDone, onClose }: { held: ActionSet | null; listing: SetList; onDone: (saved: ActionSet) => void; onClose: () => void }) {
  const client = useQueryClient();
  const [draft, setDraft] = useState<Draft>(() => draftOf(held));
  const known = useQuery({ queryKey: ["agent-actions"], queryFn: sessionsApi.actions, staleTime: 300_000 });
  const actions = known.data?.actions ?? [];
  const areas = actionsByArea(actions, "");
  const save = useMutation({
    mutationFn: () => {
      const body = { name: draft.name.trim(), about: draft.about, tab: draft.tab, steps: rawOf(draft) };
      return held ? setsApi.edit(held.id, { ...body, version: held.version }) : setsApi.save(body);
    },
    onSuccess: (saved) => {
      void client.invalidateQueries({ queryKey: ["agent-sets"] });
      onDone(saved);
    },
  });
  const steps = (change: (now: DraftStep[]) => DraftStep[]) => setDraft((now) => ({ ...now, steps: change(now.steps) }));
  const put = (key: string, change: Partial<DraftStep>) => steps((now) => now.map((one) => (one.key === key ? { ...one, ...change } : one)));
  const wrong = problemOf(draft);
  return (
    <form
      className="setedit"
      aria-label={held ? `Edit ${held.name}` : "New set"}
      onSubmit={(event) => {
        event.preventDefault();
        if (!wrong) save.mutate();
      }}
    >
      <Field label="Name" hint="You run it by this name." required><TextInput value={draft.name} maxLength={80} onChange={(event) => setDraft({ ...draft, name: event.target.value })} /></Field>
      <Field label="What it is for"><TextInput value={draft.about} maxLength={300} onChange={(event) => setDraft({ ...draft, about: event.target.value })} /></Field>
      <Field label="Offer it on" hint="The agent offers it there when what it needs is open.">
        <Select value={draft.tab} onChange={(event) => setDraft({ ...draft, tab: event.target.value })}>
          <option value="">Let the steps decide</option>
          {listing.tabs.map((one) => <option key={one.name} value={one.name}>{one.label}</option>)}
        </Select>
      </Field>
      <ol className="setedit__steps">
        {draft.steps.map((step, at) => (
          <StepFields
            key={step.key}
            step={step}
            at={at}
            all={draft.steps}
            action={actions.find((one) => one.name === step.do)}
            areas={areas}
            listing={listing}
            onChange={(change) => put(step.key, change)}
            onMove={(by) => steps((now) => moved(now, at, by))}
            onRemove={() => steps((now) => without(now, step.key))}
          />
        ))}
      </ol>
      <div>
        <Button disabled={draft.steps.length >= listing.steps} onClick={() => steps((now) => [...now, emptyStep()])}>Add a step</Button>
        <span className="muted small"> {draft.steps.length} of {listing.steps} steps</span>
      </div>
      {known.isError ? <p className="error" role="alert">{serviceErrorMessage(known.error)}</p> : null}
      {save.isError ? <p className="error" role="alert">{serviceErrorMessage(save.error)}</p> : null}
      {wrong ? <p className="muted small">{wrong}</p> : null}
      <FormActions>
        <Button type="submit" variant="primary" pending={save.isPending} disabled={Boolean(wrong)}>{held ? "Save a new version" : "Save the set"}</Button>
        <Button onClick={onClose}>Cancel</Button>
      </FormActions>
    </form>
  );
}

function StepFields({ step, at, all, action, areas, listing, onChange, onMove, onRemove }: {
  step: DraftStep;
  at: number;
  all: DraftStep[];
  action: AgentAction | undefined;
  areas: [string, AgentAction[]][];
  listing: SetList;
  onChange: (change: Partial<DraftStep>) => void;
  onMove: (by: number) => void;
  onRemove: () => void;
}) {
  const n = at + 1;
  const fields = [...new Set([...(action?.fields ?? []), ...Object.keys(step.fields)])];
  const fill = (name: string, text: string) => onChange({ fields: { ...step.fields, [name]: text } });
  return (
    <li className="setedit__step">
      <div className="setedit__head">
        <strong>Step {n}</strong>
        <Button size="small" disabled={at === 0} aria-label={`Move step ${n} up`} onClick={() => onMove(-1)}>Up</Button>
        <Button size="small" disabled={at === all.length - 1} aria-label={`Move step ${n} down`} onClick={() => onMove(1)}>Down</Button>
        <Button size="small" disabled={all.length === 1} aria-label={`Remove step ${n}`} onClick={onRemove}>Remove</Button>
      </div>
      <Field label={`What step ${n} does`}>
        <Select value={step.do} onChange={(event) => onChange({ do: event.target.value, fields: {}, before: {} })}>
          <option value="" disabled>Choose an action</option>
          {areas.map(([area, actions]) => (
            <optgroup key={area} label={area}>
              {actions.map((one) => <option key={one.name} value={one.name}>{one.does.replace(/\.$/, "")}{one.allowed ? "" : " (you may not)"}</option>)}
            </optgroup>
          ))}
        </Select>
      </Field>
      {fields.map((name) => (
        <div key={name} className="setedit__field">
          <Field label={words(name)}><TextInput value={step.fields[name] ?? ""} onChange={(event) => fill(name, event.target.value)} /></Field>
          <Field label={`Fill ${words(name).toLowerCase()} from`} hideLabel>
            <Select value="" onChange={(event) => fill(name, `{${event.target.value}}`)}>
              <option value="" disabled>Fill in from…</option>
              {listing.blanks.map((one) => <option key={one.name} value={one.name}>{one.from === "page" ? `The open ${one.label.toLowerCase()}` : words(one.label)}</option>)}
            </Select>
          </Field>
        </div>
      ))}
      {at ? (
        <Field label="Wait until these have finished" group>
          <div className="setedit__after">
            {all.slice(0, at).map((one, place) => (
              <Checkbox
                key={one.key}
                label={`Step ${place + 1}`}
                checked={step.after.includes(one.key)}
                onChange={(event) => onChange({ after: event.target.checked ? [...step.after, one.key] : step.after.filter((each) => each !== one.key) })}
              />
            ))}
            {step.after.length ? <Checkbox label="Go on even if one fails" checked={step.goesOn} onChange={(event) => onChange({ goesOn: event.target.checked })} /> : null}
          </div>
        </Field>
      ) : null}
      {action?.cost ? <p className="muted small">Cost: {action.cost}.</p> : null}
    </li>
  );
}
