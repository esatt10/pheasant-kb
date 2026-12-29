import { useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useAim } from "../agent/aim";
import { Button, Field, Select, TextArea, TextInput, serviceErrorMessage } from "../components/form";
import { AnswerText } from "./AnswerText";
import { schedulesApi, type Rule, type Task, type TaskAsk, type TaskCard } from "./api";
import { day, localZone } from "./model";
import "./schedules.css";

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

export function CheckCard({ text, editing, place, onSaved, onClose, onAnswerNow }: {
  text?: string;
  editing?: Task;
  place?: string | null;
  onSaved: (task: Task) => void;
  onClose: () => void;
  onAnswerNow?: () => void;
}) {
  const client = useQueryClient();
  const { at } = useAim();
  const [ask, setAsk] = useState<TaskAsk>(() =>
    editing
      ? { task: editing.task, rule: editing.rule, tz: editing.rule.tz, sources: editing.sources, place: editing.place }
      : { text, tz: localZone(), place });
  const [changing, setChanging] = useState(Boolean(editing));
  const [card, setCard] = useState<TaskCard | null>(null);
  const send = (body: TaskAsk) => at(() => (editing ? schedulesApi.edit(editing, body) : schedulesApi.make(body)));
  const look = useMutation({
    mutationFn: send,
    onSuccess: (made) => {
      if (!made.saved) setCard(made.card);
    },
  });
  const save = useMutation({
    mutationFn: () => send({ ...ask, confirm: card!.confirm }),
    onSuccess: async (made) => {
      if (!made.saved) return setCard(made.card);
      await client.invalidateQueries({ queryKey: ["schedules"] });
      onSaved(made.schedule);
    },
  });
  const attempt = useMutation({ mutationFn: () => at(() => schedulesApi.attempt(ask)) });
  useEffect(() => look.mutate(ask), []);
  const fields = card ?? (editing ? { task: editing.task, rule: editing.rule } : null);
  const failed = look.error ?? save.error ?? attempt.error;
  return (
    <section className="taskcard" aria-label="Check this scheduled task">
      <h2>{editing ? "Change this task" : "Here is what I understood"}</h2>
      {look.isPending && !card ? <p className="muted">Reading your words…</p> : null}
      {changing && fields ? (
        <Change
          task={fields.task}
          rule={fields.rule}
          busy={look.isPending}
          onDone={(task, rule) => {
            const next = { ...ask, text: undefined, task, rule, tz: rule.tz, place: ask.place ?? card?.posting?.place };
            setAsk(next);
            look.mutate(next, { onSuccess: () => setChanging(false) });
          }}
        />
      ) : card ? (
        <>
          <dl className="taskcard__rows">
            <Row name="Task">{card.task}</Row>
            <Row name="When">{card.when}{card.hour_picked ? <span className="muted"> You left the hour open, so I picked this one.</span> : null}</Row>
            <Row name={card.next.length === 1 ? "Runs" : `Next ${card.next.length === 3 ? "three" : card.next.length}`}>
              <ul className="taskcard__next">{card.next.map((due) => <li key={due}>{day(due, card.rule.tz)}</li>)}</ul>
            </Row>
            <Row name="Looks at">{card.looks_at_says}</Row>
            <Row name="If nothing changed">{card.if_nothing_changed}</Row>
            <Row name="May do alone">{card.may_do_alone}</Row>
            {card.posting ? <Row name="Posting">{card.posting.says}</Row> : null}
            <Row name="Likely cost">{card.cost}</Row>
          </dl>
          {card.problem ? <p className="taskcard__problem">{card.problem}</p> : null}
          <div className="taskcard__actions">
            <Button variant="primary" pending={save.isPending} onClick={() => save.mutate()}>Save</Button>
            {editing ? null : <Button pending={attempt.isPending} onClick={() => attempt.mutate()}>Try it now</Button>}
            <Button onClick={() => setChanging(true)}>Change something</Button>
            {onAnswerNow ? <Button variant="ghost" onClick={onAnswerNow}>Just answer it once</Button> : null}
            <Button variant="ghost" onClick={onClose}>Cancel</Button>
          </div>
        </>
      ) : look.isError ? <Button onClick={onClose}>Close</Button> : null}
      {failed ? <p className="error" role="alert">{serviceErrorMessage(failed)}</p> : null}
      {attempt.data ? (
        <div className="taskcard__attempt">
          <h3>One try, not saved</h3>
          <AnswerText answer={attempt.data.answer} citations={attempt.data.citations} />
        </div>
      ) : null}
    </section>
  );
}

function Row({ name, children }: { name: string; children: React.ReactNode }) {
  return <div><dt>{name}</dt><dd>{children}</dd></div>;
}

function Change({ task, rule, busy, onDone }: { task: string; rule: Rule; busy: boolean; onDone: (task: string, rule: Rule) => void }) {
  const [words, setWords] = useState(task);
  const [next, setNext] = useState<Rule>(rule);
  const set = (change: Partial<Rule>) => setNext({ ...next, ...change });
  const ready = words.trim() && (next.every !== "week" || next.days.length > 0) && (next.every !== "once" || next.date);
  return (
    <form
      className="taskcard__change"
      onSubmit={(event) => {
        event.preventDefault();
        if (ready) onDone(words, next);
      }}
    >
      <Field label="Task"><TextArea rows={2} value={words} onChange={(event) => setWords(event.target.value)} /></Field>
      <div className="taskcard__when">
        <Field label="How often">
          <Select value={next.every} onChange={(event) => set({ every: event.target.value as Rule["every"] })}>
            <option value="hours">Every few hours</option>
            <option value="day">Every day</option>
            <option value="week">On days of the week</option>
            <option value="month">Every month</option>
            <option value="once">Once</option>
          </Select>
        </Field>
        {next.every === "hours" ? (
          <Field label="Hours apart"><TextInput type="number" min={1} max={23} value={next.hours} onChange={(event) => set({ hours: Number(event.target.value) })} /></Field>
        ) : (
          <Field label="At"><TextInput type="time" value={next.time} onChange={(event) => set({ time: event.target.value })} /></Field>
        )}
        {next.every === "month" ? (
          <Field label="Day of the month"><TextInput type="number" min={1} max={31} value={next.day} onChange={(event) => set({ day: Number(event.target.value) })} /></Field>
        ) : null}
        {next.every === "once" ? (
          <Field label="On"><TextInput type="date" value={next.date} onChange={(event) => set({ date: event.target.value })} /></Field>
        ) : null}
      </div>
      {next.every === "week" ? (
        <div className="taskcard__days" role="group" aria-label="Days">
          {DAYS.map((name, index) => (
            <Button
              key={name}
              size="small"
              aria-pressed={next.days.includes(index)}
              variant={next.days.includes(index) ? "primary" : "secondary"}
              onClick={() => set({ days: next.days.includes(index) ? next.days.filter((one) => one !== index) : [...next.days, index].sort() })}
            >
              {name}
            </Button>
          ))}
        </div>
      ) : null}
      <Field label="Time zone"><TextInput value={next.tz} onChange={(event) => set({ tz: event.target.value })} /></Field>
      <div className="taskcard__actions"><Button type="submit" variant="primary" disabled={!ready} pending={busy}>Show the card</Button></div>
    </form>
  );
}
