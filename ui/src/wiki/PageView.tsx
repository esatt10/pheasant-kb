import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Suspense, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { api, request } from "../api/client";
import type { Watch } from "../api/types";
import { Button, Field, TextArea, serviceErrorMessage } from "../components/form";
import { useUiExtensions } from "../extensions";
import { useSession } from "../state/session";
import { logSays, markOf, type WikiBlock, type WikiPageData, type WikiSentence, type WikiSource } from "./wikiModel";

const when = (at: string) => new Date(at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

export function PageView({
  slug,
  canEdit,
  canRemove,
  onOpen,
  onChanged,
}: {
  slug: string;
  canEdit: boolean;
  canRemove: boolean;
  onOpen: (slug: string | null) => void;
  onChanged: () => void;
}) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const { dispatch } = useSession();
  const extensions = useUiExtensions();
  const [editing, setEditing] = useState<WikiSentence | null>(null);
  const [fixing, setFixing] = useState(false);
  const [removing, setRemoving] = useState(false);
  const path = `/kb/-/wiki/${encodeURIComponent(slug)}`;
  const held = useQuery({
    queryKey: ["wiki", "page", slug],
    queryFn: () => request<WikiPageData>(path),
    retry: false,
  });
  const page = held.data;
  const settled = () => {
    void client.invalidateQueries({ queryKey: ["wiki", "page", slug] });
    onChanged();
  };
  const change = useMutation({
    mutationFn: (body: object) => request(path, { method: "PATCH", body: JSON.stringify({ revision: page?.revision, ...body }) }),
    onSuccess: () => {
      setEditing(null);
      settled();
    },
  });
  const remove = useMutation({
    mutationFn: () => request("/kb/-/wiki/remove", { method: "POST", body: JSON.stringify({ pages: [slug] }) }),
    onSuccess: () => {
      onChanged();
      onOpen(null);
    },
  });
  if (held.isError) return <p className="error" role="alert">{serviceErrorMessage(held.error)}</p>;
  if (!page) return <p className="muted">Loading…</p>;

  const openSource = (source: WikiSource) => {
    dispatch({ type: "open-file", file: { source: source.source, path: source.path, chunkId: source.chunk_id } });
    navigate("/");
  };
  const sentence = (unit: WikiSentence, as: "span" | "cell" = "span"): ReactNode => (
    <Sentence
      key={unit.id}
      unit={unit}
      words={as === "span"}
      sources={page.sources}
      onSource={openSource}
      onEdit={fixing && !unit.cells ? () => setEditing(unit) : undefined}
    />
  );
  const failed = change.error ?? remove.error;
  const extra = extensions.flatMap((one) => one.wikiSections ?? []).filter((one) => one.applies?.(page) ?? true);

  return (
    <article className="wiki__page" aria-label={page.title}>
      <Button size="small" className="wiki__back" onClick={() => onOpen(null)}>All pages</Button>
      <h2>{page.title}</h2>
      <p className="muted small">
        {page.written_by} · {when(page.updated_at)}
        {page.withheld ? ` · ${page.withheld} ${page.withheld === 1 ? "sentence is" : "sentences are"} left out: you can't open their documents` : ""}
      </p>
      <div className="button-row">
        <WatchPage id={page.id} />
        <Button size="small" onClick={() => { dispatch({ type: "set-draft", text: `@wiki ${page.title}: ` }); navigate("/"); }}>
          Ask about this
        </Button>
        {canEdit ? (
          <Button size="small" aria-pressed={fixing} onClick={() => { setFixing(!fixing); setEditing(null); }}>
            {fixing ? "Done editing" : "Edit"}
          </Button>
        ) : null}
        {canEdit && page.can_undo ? (
          <Button size="small" disabled={change.isPending} onClick={() => change.mutate({ undo: true })}>Undo last change</Button>
        ) : null}
        {canRemove && fixing ? <Button size="small" onClick={() => setRemoving(true)}>Delete page</Button> : null}
      </div>
      {removing ? (
        <div className="fixcard" role="group" aria-label="Delete this page">
          <p>Delete “{page.title}”? It is kept for 14 days, then deleted for good. It isn't written again.</p>
          <div className="fixcard__actions">
            <Button size="small" variant="danger" disabled={remove.isPending} onClick={() => remove.mutate()}>Delete page</Button>
            <Button size="small" onClick={() => setRemoving(false)}>Keep it</Button>
          </div>
        </div>
      ) : null}
      {failed ? <p className="error" role="alert">{serviceErrorMessage(failed)}</p> : null}
      {page.sections.map((section) => (
        <section key={section.id} aria-label={section.heading}>
          <h3>{section.heading}</h3>
          {section.blocks.map((block, place) => (
            <Block key={place} block={block} sentence={sentence} />
          ))}
          {editing && section.blocks.some((block) => block.sentences.some((unit) => unit.id === editing.id)) ? (
            <EditSentence
              key={editing.id}
              unit={editing}
              busy={change.isPending}
              onSave={(text) => change.mutate({ sentence: editing.id, text })}
              onCancel={() => setEditing(null)}
            />
          ) : null}
        </section>
      ))}
      {extra.map(({ id, title, Section }) => (
        <section key={id} aria-label={title}>
          <h3>{title}</h3>
          <Suspense fallback={<p className="muted small">Loading…</p>}><Section page={page} /></Suspense>
        </section>
      ))}
      <section aria-label="Sources">
        <h3>Sources</h3>
        <ol className="wiki__sources">
          {page.sources.map((source) => (
            <li key={source.index} value={source.index}>
              <Button variant="plain" className="wiki__source" onClick={() => openSource(source)}>
                {source.path}
              </Button>{" "}
              <span className="muted small">{source.source}{source.section ? ` · ${source.section}` : ""}</span>
            </li>
          ))}
        </ol>
      </section>
      {page.related.length ? (
        <section aria-label="Related">
          <h3>Related</h3>
          <div className="button-row">
            {page.related.map((one) => (
              <Button
                key={one.slug ?? one.company}
                size="small"
                onClick={() => (one.slug ? onOpen(one.slug) : navigate(`/gtm?company=${encodeURIComponent(one.company ?? "")}`))}
              >
                {one.title}
              </Button>
            ))}
          </div>
        </section>
      ) : null}
      <details className="wiki__log">
        <summary>What changed</summary>
        <ul>
          {page.log.map((entry, place) => (
            <li key={`${entry.at}-${place}`}>
              <span className="muted small">{when(entry.at)}</span> {logSays(entry)}
              {entry.superseded?.length ? (
                <ul className="wiki__old">{entry.superseded.map((text) => <li key={text}>Before: {text}</li>)}</ul>
              ) : null}
            </li>
          ))}
        </ul>
      </details>
    </article>
  );
}

function Block({ block, sentence }: { block: WikiBlock & { columns?: string[]; language?: string }; sentence: (unit: WikiSentence, as?: "span" | "cell") => ReactNode }) {
  if (block.type === "table") {
    return (
      <div className="wiki__table">
        <table>
          <thead><tr>{(block.columns ?? []).map((name) => <th key={name}>{name}</th>)}<th>Sources</th></tr></thead>
          <tbody>
            {block.sentences.map((unit) => (
              <tr key={unit.id}>
                {(unit.cells ?? []).map((cell, place) => <td key={place}>{cell}</td>)}
                <td>{sentence(unit, "cell")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  if (block.type === "code") return <pre><code>{block.sentences[0]?.text}</code></pre>;
  if (block.type === "paragraph") return <p>{block.sentences.map((unit) => sentence(unit))}</p>;
  const items = block.sentences.map((unit) => <li key={unit.id}>{sentence(unit)}</li>);
  return block.type === "steps" ? <ol>{items}</ol> : <ul>{items}</ul>;
}

function Sentence({
  unit,
  words,
  sources,
  onSource,
  onEdit,
}: {
  unit: WikiSentence;
  words: boolean;
  sources: WikiSource[];
  onSource: (source: WikiSource) => void;
  onEdit?: () => void;
}) {
  const mark = markOf(unit);
  return (
    <span className="wiki__sentence" data-state={unit.state}>
      {words ? unit.text : null}
      {unit.citations.map((number) => {
        const source = sources.find((one) => one.index === number);
        return source ? (
          <Button
            key={number}
            variant="plain"
            className="wiki__cite"
            aria-label={`Source ${number}: ${source.path}`}
            title={source.path}
            onClick={() => onSource(source)}
          >
            {number}
          </Button>
        ) : null;
      })}
      {mark ? <span className="wiki__mark" title={mark.says}>{mark.label}</span> : null}
      {onEdit ? <Button size="small" className="wiki__edit" aria-label={`Edit: ${unit.text.slice(0, 60)}`} onClick={onEdit}>Edit</Button> : null}{" "}
    </span>
  );
}

function EditSentence({ unit, busy, onSave, onCancel }: { unit: WikiSentence; busy: boolean; onSave: (text: string) => void; onCancel: () => void }) {
  const [text, setText] = useState(unit.text);
  return (
    <form
      className="fixcard"
      aria-label="Edit a sentence"
      onSubmit={(event) => {
        event.preventDefault();
        onSave(text.trim());
      }}
    >
      <Field label="Sentence" hint="It is checked against its documents when you save.">
        <TextArea autoFocus maxLength={1000} value={text} onChange={(event) => setText(event.target.value)} />
      </Field>
      <div className="fixcard__actions">
        <Button type="submit" size="small" variant="primary" disabled={busy || !text.trim() || text.trim() === unit.text}>
          {busy ? "Checking…" : "Save"}
        </Button>
        <Button size="small" disabled={busy} onClick={() => onSave("")}>Remove sentence</Button>
        <Button size="small" disabled={busy} onClick={onCancel}>Cancel</Button>
      </div>
    </form>
  );
}

function WatchPage({ id }: { id: string }) {
  const client = useQueryClient();
  const watches = useQuery({ queryKey: ["watches"], queryFn: () => api.watches(), retry: false });
  const mine = watches.data?.watches.find((one: Watch) => one.id === id);
  const refresh = () => client.invalidateQueries({ queryKey: ["watches"] });
  const toggle = useMutation({
    mutationFn: () =>
      mine ? api.unwatch(id) : request(`/artifacts/${encodeURIComponent(id)}/watch`, { method: "POST", body: "{}" }),
    onSuccess: refresh,
  });
  const seen = mine?.unread;
  const markSeen = useMutation({ mutationFn: () => api.updateWatch(id, { seen: true }), onSuccess: refresh });
  if (watches.isError || watches.data?.enabled === false) return null;
  return (
    <>
      <Button size="small" aria-pressed={Boolean(mine)} disabled={toggle.isPending || watches.isLoading} onClick={() => toggle.mutate()}>
        {mine ? "Stop watching" : "Watch"}
      </Button>
      {seen ? <Button size="small" onClick={() => markSeen.mutate()}>Changed since you looked. Mark as seen</Button> : null}
      {toggle.isError ? <span className="error small" role="alert">{serviceErrorMessage(toggle.error)}</span> : null}
    </>
  );
}
