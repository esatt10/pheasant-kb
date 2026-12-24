import { useEffect, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import {
  Button,
  Field,
  Fieldset,
  FormActions,
  SegmentedControl,
  Select,
  TextInput,
  serviceErrorMessage,
} from "../components/form";
import { drafts, type Who } from "./api";
import {
  OWN_WORDS,
  SUPPORT_LABELS,
  YOU_CHOOSE,
  answersToSend,
  briefValue,
  changedBrief,
  moved,
  outlineChanged,
  type Draft,
  type DraftQuestion,
  type OutlineRow,
} from "./model";

const MORE = "more";

export function DraftShape({
  draft,
  who,
  onDraft,
  onDone,
}: {
  draft: Draft;
  who: Who;
  onDraft: (draft: Draft) => void;
  onDone: () => void;
}) {
  const catalog = useQuery({ queryKey: ["draft-forms"], queryFn: drafts.catalog, staleTime: Infinity });
  const [picked, setPicked] = useState<Record<string, string>>({});
  const [own, setOwn] = useState<Record<string, string>>({});
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [rows, setRows] = useState<OutlineRow[]>([]);
  const outlineKey = draft.sections.map((section) => section.id).join(" ");
  useEffect(() => {
    setRows(draft.sections.map(({ id, title, job }) => ({ id, title, job })));
  }, [draft.id, outlineKey]);

  const intent = useMutation({
    mutationFn: (value: string) => drafts.answer(draft.id, { intent: value }, true, who),
    onSuccess: onDraft,
  });
  const write = useMutation({
    mutationFn: async (skip: boolean) => {
      const answers = skip
        ? {}
        : { ...changedBrief(draft, edits), ...answersToSend(draft.questions.filter((q) => q.id !== "intent"), picked, own) };
      let shaped = draft;
      if (Object.keys(answers).length) shaped = await drafts.answer(draft.id, answers, true, who);
      const titled = rows.filter((row) => row.title.trim());
      if (titled.length && outlineChanged(draft.sections, titled)) shaped = await drafts.outline(draft.id, titled, who);
      return shaped.sections.some((section) => !section.blocks.length) ? drafts.write(draft.id, who) : shaped;
    },
    onSuccess: (next) => {
      onDraft(next);
      onDone();
    },
  });

  const level = picked.latitude ?? draft.questions.find((q) => q.id === "latitude")?.selected ?? "minimal";
  const levelText = catalog.data?.latitude.find((entry) => entry.id === level)?.summary;
  const pick = (id: string, value: string) => setPicked((current) => ({ ...current, [id]: value }));
  const chosenIntent = briefValue(draft, "intent");
  const asked = new Set(draft.questions.map((entry) => entry.id));
  const written = draft.support.total > 0;
  const intents = (
    <Select aria-label="What the reader does with it" value={chosenIntent} disabled={intent.isPending} onChange={(event) => intent.mutate(event.target.value)}>
      {(catalog.data?.intents ?? []).map((entry) => (
        <option key={entry.id} value={entry.id}>
          {entry.name}: {entry.outcome.toLowerCase()}
        </option>
      ))}
    </Select>
  );

  const question = (item: DraftQuestion) => {
    if (item.id === "intent") {
      const listed = item.options.some((option) => option.value === chosenIntent);
      const wide = picked.intent === MORE || !listed;
      return (
        <Field key={item.id} label={item.text} group hint={draft.form.name ? `This makes it a ${draft.form.name.toLowerCase()}.` : null}>
          <SegmentedControl
            className="draft-choices"
            value={wide ? MORE : chosenIntent}
            onChange={(value) => {
              pick("intent", value);
              if (value !== MORE) intent.mutate(value);
            }}
            options={[...item.options, { value: MORE, label: "More" }]}
          />
          {wide ? intents : null}
        </Field>
      );
    }
    if (item.id === "latitude") {
      return (
        <Field key={item.id} label={item.text} group hint={levelText}>
          <SegmentedControl className="draft-choices" value={level} onChange={(value) => pick("latitude", value)} options={item.options} />
        </Field>
      );
    }
    const value = picked[item.id] ?? YOU_CHOOSE;
    return (
      <div key={item.id} className="draft-question">
        <Field label={item.text} group>
          <SegmentedControl
            className="draft-choices"
            value={value}
            onChange={(next) => pick(item.id, next)}
            options={[
              ...item.options,
              { value: OWN_WORDS, label: "In my own words" },
              { value: YOU_CHOOSE, label: "You choose" },
            ]}
          />
        </Field>
        {value === OWN_WORDS ? (
          <Field label={`Your answer: ${item.text}`} hideLabel>
            <TextInput
              autoFocus
              maxLength={300}
              value={own[item.id] ?? ""}
              onChange={(event) => setOwn((current) => ({ ...current, [item.id]: event.target.value }))}
            />
          </Field>
        ) : null}
      </div>
    );
  };

  const settled = draft.assumptions.filter((entry) => !asked.has(entry.id) && !["intent", "latitude"].includes(entry.id));
  const assumed = settled.filter((entry) => entry.by === "assumed");
  const failure = write.error ?? intent.error;
  return (
    <div className="draft-shape">
      {draft.questions.length ? (
        <Fieldset legend="Before I write">
          {draft.questions.map(question)}
        </Fieldset>
      ) : null}
      <details className="draft-brief" open={written || undefined}>
        <summary>
          {assumed.length
            ? `Assumed: ${assumed.map((entry) => `${entry.label.toLowerCase()} is ${entry.value.toLowerCase()}`).join(", ")}. Change it`
            : "Change what this is for"}
        </summary>
        <div className="draft-brief__fields">
          {asked.has("intent") ? null : (
            <Field label="What the reader does with it" hint={written ? "Sentences move to the matching section with their citations. You can undo it." : null}>
              {intents}
            </Field>
          )}
          {settled.map((entry) => (
            <Field key={entry.id} label={entry.label} hint={entry.by === "assumed" ? "Assumed" : null}>
              <TextInput maxLength={300} value={edits[entry.id] ?? entry.value} onChange={(event) => setEdits((current) => ({ ...current, [entry.id]: event.target.value }))} />
            </Field>
          ))}
        </div>
      </details>
      <Fieldset legend={`Outline: ${draft.form.name}`}>
        <ol className="draft-outline">
          {rows.map((row, at) => {
            const section = draft.sections.find((entry) => entry.id === row.id);
            const count = section?.passages.length ?? 0;
            const support = section ? SUPPORT_LABELS[section.support] : "new";
            return (
              <li key={row.id ?? `new-${at}`} className="draft-outline__row">
                <div className="draft-outline__line">
                <div className="draft-outline__text">
                  <TextInput
                    aria-label={`Section ${at + 1}`}
                    compact
                    value={row.title}
                    maxLength={120}
                    placeholder="Name this section"
                    onChange={(event) => setRows(rows.map((entry, n) => (n === at ? { ...entry, title: event.target.value } : entry)))}
                  />
                  <span className="draft-note">
                    {row.job}
                    {section ? ` ${count ? `${count} passage${count === 1 ? "" : "s"}${support ? `, ${support}` : ""}` : "No passages found."}` : ""}
                  </span>
                </div>
                <div className="draft-outline__move">
                  <Button variant="icon" size="small" aria-label={`Move ${row.title || "this section"} up`} disabled={at === 0} onClick={() => setRows(moved(rows, at, -1))}>
                    ↑
                  </Button>
                  <Button variant="icon" size="small" aria-label={`Move ${row.title || "this section"} down`} disabled={at === rows.length - 1} onClick={() => setRows(moved(rows, at, 1))}>
                    ↓
                  </Button>
                  <Button variant="icon" size="small" aria-label={`Remove ${row.title || "this section"}`} disabled={rows.length === 1} onClick={() => setRows(rows.filter((_, n) => n !== at))}>
                    ✕
                  </Button>
                </div>
                </div>
              </li>
            );
          })}
        </ol>
        <Button size="small" onClick={() => setRows([...rows, { title: "" }])} disabled={rows.length >= 12}>
          Add a section
        </Button>
      </Fieldset>
      <FormActions>
        <Button variant="primary" data-permission="artifacts.manage" pending={write.isPending} disabled={intent.isPending} onClick={() => write.mutate(false)}>
          {written ? "Apply" : "Write draft"}
        </Button>
        {draft.questions.length > 1 ? (
          <Button data-permission="artifacts.manage" disabled={write.isPending || intent.isPending} onClick={() => write.mutate(true)}>
            Skip, you choose
          </Button>
        ) : null}
      </FormActions>
      {failure ? <p className="error small" role="alert">{serviceErrorMessage(failure)}</p> : null}
    </div>
  );
}
