import { useEffect, useRef, useState } from "react";
import { Listen } from "../speech/Listen";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError } from "../api/client";
import { pollWhile } from "../api/polling";
import { Button, Field, FormActions, Select, TextArea, serviceErrorMessage } from "../components/form";
import { TileFold, TileGrip } from "../components/Tiles";
import { useSession } from "../state/session";
import { drafts, type FixResult } from "./api";
import { DraftEvidence, type Fix } from "./DraftEvidence";
import { DraftSentences } from "./DraftSentences";
import { DraftShape } from "./DraftShape";
import {
  EXPORTS,
  briefValue,
  meterParts,
  meterText,
  onLatest,
  sectionText,
  sentenceText,
  sentencesOf,
  type Draft,
  type DraftSection,
  type FollowUp,
  type Latitude,
} from "./model";
import "./draft.css";

const WRITING_POLL_MS = 1000;
const OPEN_POLL_MS = 20_000;

export function DraftPane({ id, sessionId, onBackToChat }: { id: string; sessionId?: string | null; onBackToChat?: () => void }) {
  const { dispatch } = useSession();
  const queryClient = useQueryClient();
  const key = ["draft", id];
  const who = { session_id: sessionId };
  const query = useQuery({
    queryKey: key,
    queryFn: () => drafts.get(id, queryClient.getQueryData(key) !== undefined),
    refetchInterval: pollWhile<Draft>((data) => (data?.status === "writing" ? WRITING_POLL_MS : OPEN_POLL_MS)),
  });
  const [selected, setSelected] = useState<string | null>(null);
  const [reshaping, setReshaping] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [stricter, setStricter] = useState<{ level: Latitude; remove: { id: string; text: string }[] } | null>(null);
  const [editingSection, setEditingSection] = useState<string | null>(null);
  const exportRef = useRef<HTMLDetailsElement>(null);
  const textRef = useRef<HTMLDivElement>(null);

  const show = (draft: Draft) => {
    queryClient.setQueryData(key, draft);
    void queryClient.invalidateQueries({ queryKey: ["artifacts"] });
  };
  const refresh = () => void queryClient.invalidateQueries({ queryKey: key });
  const reread = async () => {
    await queryClient.cancelQueries({ queryKey: key });
    const latest = await drafts.get(id);
    queryClient.setQueryData(key, latest);
    return latest;
  };

  const fix = useMutation({
    mutationFn: ({ sentence, ...body }: Fix & { sentence: string }) => {
      const held = query.data as Draft;
      return onLatest(
        held,
        (revision) => drafts.fix(id, sentence, { ...body, expected_revision: revision, ...who }),
        reread,
        (latest) => sentenceText(latest, sentence) === sentenceText(held, sentence),
        "This sentence was changed somewhere else, so nothing was saved. The latest version is shown; make your change again.",
      );
    },
    onSuccess: (result: FixResult) => {
      setNote(result.note ?? null);
      refresh();
    },
  });
  const act = useMutation({ mutationFn: (run: () => Promise<Draft>) => run(), onSuccess: show });
  const check = useMutation({ mutationFn: () => drafts.check(id, who), onSuccess: refresh });
  const save = useMutation({ mutationFn: () => drafts.save(id), onSuccess: show });
  const download = useMutation({ mutationFn: (format: string) => drafts.download(id, format) });
  const level = useMutation({
    mutationFn: ({ value, confirm }: { value: Latitude; confirm: boolean }) =>
      drafts.answer(id, { latitude: value }, confirm, who).then((draft) => ({ draft, value })),
    onSuccess: ({ draft, value }) => {
      if (draft.applied === false && draft.would_remove?.length) {
        setStricter({ level: value, remove: draft.would_remove });
        return;
      }
      setStricter(null);
      show(draft);
    },
  });

  useEffect(() => {
    setSelected(null);
    setReshaping(false);
    setNote(null);
    setStricter(null);
    setEditingSection(null);
  }, [id]);

  const close = () => dispatch({ type: "open-draft", id: null });
  const draft = query.data;
  const sentence = draft ? sentencesOf(draft).find((entry) => entry.id === selected) : undefined;
  const failure = act.error ?? check.error ?? save.error ?? download.error ?? level.error;

  const follow = (item: FollowUp) => {
    if (!draft) return;
    if (item.action === "write_section") act.mutate(() => drafts.write(id, { sections: [item.section], ...who }));
    else if (item.action === "raise_latitude") level.mutate({ value: "minimal", confirm: true });
    else if (item.sentence) {
      setSelected(item.sentence);
      fix.mutate({ sentence: item.sentence, action: item.action });
    }
  };

  const header = (
    <header className="pane__header draft__header">
      <TileGrip />
      {onBackToChat ? (
        <Button size="small" onClick={onBackToChat}>
          ← Chat
        </Button>
      ) : null}
      <span className="pane__title draft__title" title={draft?.title}>
        {draft?.title ?? "Draft"}
      </span>
      <div className="pane__actions">
        {onBackToChat ? null : <TileFold />}
        <Button variant="icon" size="small" className="btn--ghost" aria-label="Close the draft" title="Close. The draft is kept in Artifacts." onClick={close}>
          ✕
        </Button>
      </div>
    </header>
  );

  if (!draft) {
    const gone = query.error instanceof ApiError && query.error.status === 404;
    return (
      <section className="pane draft">
        {header}
        <div className="pane__body pane__body--pad">
          {query.isError ? (
            <p className="error small" role="alert">
              {gone ? "This draft is no longer here, or is not shared with you." : serviceErrorMessage(query.error)}
            </p>
          ) : (
            <span className="spinner" />
          )}
        </div>
      </section>
    );
  }

  const shaping = draft.status === "shaping" || reshaping;
  const writing = draft.status === "writing";
  const written = draft.support.total > 0;
  const savedNow = draft.saved?.revision === draft.revision;
  const failed = draft.saved?.files.filter((file) => file.error).map((file) => file.format) ?? [];
  const latitude = (briefValue(draft, "latitude") || "minimal") as Latitude;
  const missed = draft.ready.filter((rule) => !rule.met);

  const sectionView = (section: DraftSection) => {
    const pending = writing && draft.writing?.sections.includes(section.id) && !section.blocks.length;
    const editing = editingSection === section.id;
    return (
      <section key={section.id} className="draft-section" aria-label={section.heading || section.title}>
        <div className="draft-section__head">
          <h3>{section.heading || section.title}</h3>
          {writing || editing ? null : (
            <Button variant="ghost" size="small" data-permission="artifacts.manage" aria-label={`Edit ${section.title}`} onClick={() => setEditingSection(section.id)}>
              Edit
            </Button>
          )}
        </div>
        {editing ? (
          <SectionEditor
            section={section}
            pending={act.isPending}
            onCancel={() => setEditingSection(null)}
            onSave={(markdown, opened) =>
              act.mutate(
                () =>
                  onLatest(
                    draft,
                    (revision) => drafts.section(id, section.id, markdown, revision, who),
                    reread,
                    (latest) => sectionText(latest, section.id) === opened,
                    "This section was changed somewhere else, so nothing was saved. Your text is still here.",
                  ),
                { onSuccess: () => setEditingSection(null) },
              )
            }
          />
        ) : pending ? (
          <p className="draft-note">
            <span className="spinner" /> Writing
          </p>
        ) : (
          <DraftSentences section={section} selected={selected} onSelect={(next) => { setNote(null); fix.reset(); setSelected(next === selected ? null : next); }} />
        )}
        {!pending && section.gap ? (
          <div className="draft-gap">
            <p>{section.gap}</p>
            <Button size="small" data-permission="artifacts.manage" disabled={act.isPending || writing} onClick={() => act.mutate(() => drafts.write(id, { sections: [section.id], ...who }))}>
              Search again
            </Button>
          </div>
        ) : null}
      </section>
    );
  };

  return (
    <section className="pane draft" data-draft={draft.id}>
      {header}
      {shaping ? null : (
        <div className="draft__bar">
          <div className="draft-meter">
            <div className="draft-meter__track" role="img" aria-label={meterText(draft.support)}>
              {meterParts(draft.support).map((part) => (
                <span key={part.key} data-part={part.key} style={{ width: `${part.percent}%` }} />
              ))}
            </div>
            <p className="draft-note">
              {writing && draft.writing ? `Writing section ${Math.min(draft.writing.done + 1, draft.writing.sections.length)} of ${draft.writing.sections.length}. ` : ""}
              {meterText(draft.support)}
            </p>
          </div>
          <div className="draft__actions">
            <Button size="small" data-permission="artifacts.manage" disabled={!draft.undo || writing} pending={act.isPending} title={draft.undo ?? "Nothing to undo"} onClick={() => act.mutate(() => drafts.undo(id))}>
              Undo
            </Button>
            <Button size="small" disabled={!written || writing} pending={check.isPending} onClick={() => check.mutate()}>
              Check
            </Button>
            <Button size="small" variant="primary" data-permission="artifacts.manage" disabled={!written || writing || savedNow} pending={save.isPending} title="Keep all six files and make this version searchable" onClick={() => save.mutate()}>
              {savedNow ? "Saved" : "Save version"}
            </Button>
            <details className="artifact__export" ref={exportRef}>
              <summary className="btn btn--small">Export ▾</summary>
              <div className="artifact__export-menu" role="menu">
                {EXPORTS.map(({ format, label }) => (
                  <Button
                    key={format}
                    variant="plain"
                    role="menuitem"
                    disabled={!written || download.isPending}
                    onClick={() => {
                      if (exportRef.current) exportRef.current.open = false;
                      download.mutate(format);
                    }}
                  >
                    {label}
                  </Button>
                ))}
              </div>
            </details>
          </div>
        </div>
      )}
      <div className="pane__body draft__body">
        {failure ? <p className="error small" role="alert">{serviceErrorMessage(failure)}</p> : null}
        {failed.length ? (
          <p className="error small" role="alert">
            These files could not be built: {failed.join(", ")}. The others are saved.{" "}
            <Button size="small" onClick={() => save.mutate()} pending={save.isPending}>
              Try again
            </Button>
          </p>
        ) : null}
        {draft.problem ? <p className="error small" role="alert">{draft.problem}</p> : null}
        {shaping ? (
          <>
            {draft.request ? <p className="draft__request">{draft.request}</p> : null}
            <DraftShape draft={draft} who={who} onDraft={show} onDone={() => setReshaping(false)} />
            {reshaping ? (
              <Button size="small" onClick={() => setReshaping(false)}>
                Back to the draft
              </Button>
            ) : null}
          </>
        ) : (
          <>
            <div className="draft__settings">
              <span className="pill">{draft.form.name}</span>
              {draft.assumptions
                .filter((entry) => !["intent", "latitude"].includes(entry.id))
                .map((entry) => (
                  <span key={entry.id} className="pill" title={entry.by === "assumed" ? "Assumed. Change it under Reshape." : undefined}>
                    {entry.label}: {entry.value}
                    {entry.by === "assumed" ? " (assumed)" : ""}
                  </span>
                ))}
              <LevelSelect value={latitude} disabled={writing || level.isPending} onChange={(value) => level.mutate({ value, confirm: false })} />
              <Button size="small" disabled={writing} onClick={() => setReshaping(true)}>
                Reshape
              </Button>
            </div>
            {stricter ? (
              <div className="draft-confirm" role="alertdialog" aria-label="Remove added sentences">
                <p>
                  {stricter.remove.length === 1 ? "This added sentence" : `These ${stricter.remove.length} added sentences`} would be removed:
                </p>
                <ul>
                  {stricter.remove.map((entry) => (
                    <li key={entry.id}>{entry.text}</li>
                  ))}
                </ul>
                <FormActions>
                  <Button size="small" variant="primary" pending={level.isPending} onClick={() => level.mutate({ value: stricter.level, confirm: true })}>
                    Remove and switch
                  </Button>
                  <Button size="small" onClick={() => setStricter(null)}>
                    Keep them
                  </Button>
                </FormActions>
              </div>
            ) : null}
            {draft.proposals?.length ? (
              <div className="draft-confirm">
                <p>Thin sections that could use additions: {draft.proposals.map((entry) => entry.title).join(", ")}.</p>
                <Button
                  size="small"
                  data-permission="artifacts.manage"
                  onClick={() => act.mutate(() => drafts.write(id, { sections: draft.proposals?.map((entry) => entry.section), additions_only: true, ...who }))}
                >
                  Add to them
                </Button>
              </div>
            ) : null}
            {written && !writing ? (
              <div className="msg__actions">
                <Listen
                  key={draft.revision}
                  item={{ kind: "artifact", id }}
                  target={textRef}
                  pages={Object.fromEntries(draft.sources.map((source) => [source.index, source.path]))}
                />
              </div>
            ) : null}
            <div className="draft__text" ref={textRef}>{draft.sections.map(sectionView)}</div>
            {draft.conflicts.length ? (
              <div className="draft-confirm" role="note">
                <strong>Sources disagree</strong>
                <ul>
                  {draft.conflicts.map((conflict, at) => (
                    <li key={at}>
                      {conflict.text} {conflict.between.map((n) => `[${n}]`).join(" ")}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
            {!writing && (missed.length || draft.follow_ups.length || draft.removed.length) ? (
              <aside className="draft-next" aria-label="What to do next">
                {draft.follow_ups.length ? (
                  <div className="draft-fixes" role="group" aria-label="Suggested next steps">
                    {draft.follow_ups.map((item) => (
                      <Button key={`${item.section}-${item.action}`} size="small" data-permission="artifacts.manage" disabled={fix.isPending || act.isPending} onClick={() => follow(item)}>
                        {item.text}
                      </Button>
                    ))}
                  </div>
                ) : null}
                {missed.length ? (
                  <>
                    <strong>Not there yet</strong>
                    <ul>
                      {missed.map((rule) => (
                        <li key={rule.id}>{rule.text}</li>
                      ))}
                    </ul>
                  </>
                ) : null}
                {draft.removed.length ? (
                  <details>
                    <summary>{draft.removed.length} left out while writing</summary>
                    <ul>
                      {draft.removed.map((entry, at) => (
                        <li key={at}>
                          {entry.text} <span className="draft-note">{entry.reason}</span>
                        </li>
                      ))}
                    </ul>
                  </details>
                ) : null}
              </aside>
            ) : null}
          </>
        )}
      </div>
      {sentence && !shaping ? (
        <DraftEvidence
          draft={draft}
          sentence={sentence}
          pending={fix.isPending ? fix.variables.action : null}
          error={fix.error}
          note={note}
          onFix={(change) => fix.mutate({ sentence: sentence.id, ...change })}
          onClose={() => {
            setSelected(null);
            document.querySelector<HTMLElement>(`[data-sentence="${sentence.id}"]`)?.focus();
          }}
          onChanged={refresh}
        />
      ) : null}
    </section>
  );
}

function LevelSelect({ value, disabled, onChange }: { value: Latitude; disabled: boolean; onChange: (value: Latitude) => void }) {
  const catalog = useQuery({ queryKey: ["draft-forms"], queryFn: drafts.catalog, staleTime: Infinity });
  return (
    <Field label="Additions" className="draft-level">
      <Select compact value={value} disabled={disabled} onChange={(event) => onChange(event.target.value as Latitude)}>
        {(catalog.data?.latitude ?? [{ id: value, label: value }]).map((entry) => (
          <option key={entry.id} value={entry.id}>
            {entry.label}
          </option>
        ))}
      </Select>
    </Field>
  );
}

function SectionEditor({ section, pending, onSave, onCancel }: { section: DraftSection; pending: boolean; onSave: (markdown: string, opened: string) => void; onCancel: () => void }) {
  const [text, setText] = useState(section.markdown);
  const [opened] = useState(section.markdown);
  return (
    <div className="draft-edit">
      <Field label={`Text of ${section.title}`} hint="Markdown. Write [1] to cite source 1. Only the sentences you change are checked again.">
        <TextArea autoFocus rows={Math.min(16, Math.max(5, text.split("\n").length + 2))} value={text} onChange={(event) => setText(event.target.value)} />
      </Field>
      {section.markdown !== opened ? (
        <p className="draft-note" role="status">
          This section changed after you opened it. Saving replaces that change with your text. Cancel to see it.
        </p>
      ) : null}
      <FormActions>
        <Button variant="primary" size="small" pending={pending} onClick={() => onSave(text, opened)}>
          {section.markdown !== opened ? "Replace section" : "Save section"}
        </Button>
        <Button size="small" onClick={onCancel}>
          Cancel
        </Button>
      </FormActions>
    </div>
  );
}
