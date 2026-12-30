import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { media } from "../../api/media";
import { Button, Field, TextInput } from "../../components/form";
import { clock, readClock } from "../moments";
import { useViewerKnowledgeBase } from "../viewerScope";
import { ViewerLoading } from "./MediaViews";
import { PageLinks } from "./RecordingView";

function startAt(embed: string, ms: number | null): string {
  if (!ms) return embed;
  const seconds = Math.floor(ms / 1000);
  return embed.includes("vimeo.com") ? `${embed}#t=${seconds}s` : `${embed}?start=${seconds}`;
}

export function LinkCardView({ document, startMs }: { document: string; startMs: number | null }) {
  const base = useViewerKnowledgeBase();
  const queries = useQueryClient();
  const [at, setAt] = useState(startMs);
  const [time, setTime] = useState("");
  const [text, setText] = useState("");
  const record = useQuery({ queryKey: ["media-record", document, base ?? ""], queryFn: () => media.record(document, base) });
  const settings = useQuery({ queryKey: ["media-settings", base ?? ""], queryFn: () => media.settings(base), retry: false });
  const done = () => queries.invalidateQueries({ queryKey: ["media-record", document] });
  const add = useMutation({
    mutationFn: () => media.note(document, readClock(time) ?? 0, text.trim(), base),
    onSuccess: () => {
      setText("");
      setTime("");
      return done();
    },
  });
  const drop = useMutation({ mutationFn: (id: string) => media.dropNote(document, id, base), onSuccess: done });
  const google = useMutation({ mutationFn: () => media.google(document, base), onSuccess: done });
  if (record.isLoading) return <ViewerLoading label="Opening the video…" />;
  const link = record.data?.link;
  if (!link || !record.data) return <p className="error small viewer-pad">{(record.error as Error)?.message ?? "This link is gone."}</p>;
  const failed = add.error ?? drop.error ?? google.error;
  const wrong = time.trim() !== "" && readClock(time) === null;
  return (
    <div className="recording">
      <div className="recording__stage">
        {link.embed ? (
          <iframe
            className="recording__embed"
            key={at ?? 0}
            src={startAt(link.embed, at)}
            title={link.title}
            allow="fullscreen; picture-in-picture"
            referrerPolicy="strict-origin-when-cross-origin"
          />
        ) : null}
        <h3>{link.title}</h3>
        <p className="muted small">{[link.channel, link.duration_ms ? clock(link.duration_ms) : null].filter(Boolean).join(" · ")}</p>
        <p className="muted small">pheasant has not watched or listened to this video. Its title and the notes here can be searched.</p>
        {link.problem ? <p className="error small">{link.problem}</p> : null}
        <PageLinks record={record.data} />
      </div>
      <div className="recording__words">
        <h4>Notes</h4>
        <ol className="recording__list">
          {link.notes.map((note) => (
            <li key={note.id} className="moment">
              <Button variant="plain" className="moment__time" onClick={() => setAt(note.at_ms)} aria-label={`Play from ${clock(note.at_ms)}`}>{clock(note.at_ms)}</Button>
              <div className="moment__body">
                <p>{note.text}</p>
                <span className="muted small">{note.noted_by}</span>
                <Button variant="ghost" size="small" data-permission="sources.manage" disabled={drop.isPending} aria-label={`Delete the note at ${clock(note.at_ms)}`} onClick={() => drop.mutate(note.id)}>Delete</Button>
              </div>
            </li>
          ))}
        </ol>
        <form className="recording__note" data-permission="sources.manage" onSubmit={(event) => { event.preventDefault(); if (text.trim() && readClock(time) !== null) add.mutate(); }}>
          <Field label="Time" error={wrong ? "Type a time like 2:10." : undefined}><TextInput value={time} placeholder="2:10" onChange={(event) => setTime(event.target.value)} /></Field>
          <Field label="Note"><TextInput value={text} maxLength={2000} onChange={(event) => setText(event.target.value)} /></Field>
          <Button type="submit" size="small" variant="primary" disabled={!text.trim() || readClock(time) === null || add.isPending}>Add note</Button>
        </form>
        {link.kind === "youtube" && settings.data?.settings.online_video === "google" ? (
          <Button size="small" data-permission="sources.manage" disabled={google.isPending} onClick={() => google.mutate()}>
            {google.isPending ? "Google is reading it…" : "Ask Google for timed notes"}
          </Button>
        ) : null}
        {failed ? <p className="error small" role="alert">{(failed as Error).message}</p> : null}
      </div>
    </div>
  );
}
