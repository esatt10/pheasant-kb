import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { media, type MediaRecord, type MediaUnit } from "../../api/media";
import { Button, Checkbox } from "../../components/form";
import { clock, leftOut, momentAt, progressSays, skipTo, sponsorSays, timed } from "../moments";
import { useViewerKnowledgeBase } from "../viewerScope";
import { ViewerLoading } from "./MediaViews";
import { Still } from "./StillView";

export function RecordingView({ document, video, startMs, transcript }: {
  document: string;
  video: boolean;
  startMs: number | null;
  transcript: string | null;
}) {
  const base = useViewerKnowledgeBase();
  const record = useQuery({
    queryKey: ["media-record", document, base ?? ""],
    queryFn: () => media.record(document, base),
  });
  const link = useQuery({
    queryKey: ["media-play", document, base ?? ""],
    queryFn: () => media.playLink(document, base),
    staleTime: 3 * 3600_000,
    gcTime: 3 * 3600_000,
    refetchOnWindowFocus: false,
    retry: false,
  });
  if (record.isLoading) return <ViewerLoading label="Opening the recording…" />;
  if (!record.data) return <p className="error small viewer-pad">{(record.error as Error).message}</p>;
  return (
    <Player
      key={document}
      record={record.data}
      video={video}
      src={link.data?.url ?? null}
      problem={link.isError ? (link.error as Error).message : null}
      startMs={startMs}
      transcript={transcript}
    />
  );
}

function Player({ record, video, src, problem, startMs, transcript }: {
  record: MediaRecord;
  video: boolean;
  src: string | null;
  problem: string | null;
  startMs: number | null;
  transcript: string | null;
}) {
  const player = useRef<HTMLVideoElement & HTMLAudioElement>(null);
  const list = useRef<HTMLOListElement>(null);
  const [now, setNow] = useState(startMs ?? 0);
  const [skips, setSkips] = useState(true);
  const [follow, setFollow] = useState(true);
  const [skipped, setSkipped] = useState<number | null>(null);
  const units = useMemo(() => timed(record.units), [record.units]);
  const active = momentAt(units, now);

  const jump = useCallback((ms: number, play: boolean) => {
    setNow(ms);
    setFollow(true);
    const held = player.current;
    if (!held) return;
    held.currentTime = ms / 1000;
    if (play) void held.play().catch(() => undefined);
  }, []);

  useEffect(() => {
    if (startMs !== null) jump(startMs, false);
  }, [startMs, src, jump]);

  useEffect(() => {
    if (!follow || active < 0) return;
    const row = list.current?.children[active] as HTMLElement | undefined;
    const box = list.current;
    if (row && box) box.scrollTop = row.offsetTop - box.offsetTop - box.clientHeight / 4;
  }, [active, follow]);

  const moved = () => {
    const held = player.current;
    if (!held) return;
    const at = held.currentTime * 1000;
    const next = skips && !held.paused ? skipTo(record.sponsors, at) : null;
    if (next !== null) {
      held.currentTime = next / 1000;
      setSkipped(next);
      setNow(next);
      return;
    }
    setNow(at);
  };

  const shared = {
    ref: player,
    src: src ?? undefined,
    controls: true,
    preload: "metadata" as const,
    onTimeUpdate: moved,
    onLoadedMetadata: () => {
      if (startMs !== null && player.current) player.current.currentTime = startMs / 1000;
    },
    "aria-label": record.document.name,
  };
  const marked = record.sponsors.some((one) => leftOut(one.mark));
  const notes = [record.notes ?? []].flat();
  const failed = record.reading?.state === "unreadable";
  return (
    <div className={`recording${video ? "" : " recording--sound"}`}>
      <div className="recording__stage">
        {src ? (
          video ? <video {...shared} playsInline /> : <audio {...shared} />
        ) : problem ? (
          <p className="muted small">It can't be played here: {problem}</p>
        ) : (
          <ViewerLoading label="Loading the recording…" />
        )}
        {marked ? (
          <Checkbox label="Skip sponsor parts" checked={skips} onChange={(event) => setSkips(event.target.checked)} />
        ) : null}
        <p className="muted small" role="status">
          {skipped !== null ? `Skipped a sponsor part to ${clock(skipped)}.` : ""}
        </p>
        {notes.map((note) => <p key={note} className="muted small">{note}</p>)}
        <PageLinks record={record} />
      </div>
      <div className="recording__words">
        {record.reading && !record.read ? (
          <p className={failed ? "error small" : "muted small"}>{progressSays(record.reading.state, record.reading.reason)}</p>
        ) : null}
        {units.length ? (
          <>
            <ol ref={list} className="recording__list" onWheel={() => setFollow(false)} onTouchMove={() => setFollow(false)}>
              {units.map((unit, index) => (
                <Moment
                  key={unit.chunk_id}
                  document={record.document.id}
                  unit={unit}
                  active={index === active}
                  now={index === active ? now : null}
                  onPlay={(ms) => jump(ms, true)}
                />
              ))}
            </ol>
            {follow ? null : <Button size="small" onClick={() => setFollow(true)}>Follow the recording</Button>}
          </>
        ) : (
          <div className="prose-view">{(transcript ?? "").trim() || <span className="muted">No words were read.</span>}</div>
        )}
      </div>
    </div>
  );
}

function Moment({ document, unit, active, now, onPlay }: {
  document: string;
  unit: MediaUnit;
  active: boolean;
  now: number | null;
  onPlay: (ms: number) => void;
}) {
  const sponsor = unit.sponsor;
  const said = unit.said ?? [];
  return (
    <li className="moment" data-active={active || undefined} data-sponsor={sponsor?.mark} aria-current={active || undefined}>
      <Button variant="plain" className="moment__time" onClick={() => onPlay(unit.start_ms ?? 0)} aria-label={`Play from ${clock(unit.start_ms ?? 0)}`}>
        {clock(unit.start_ms ?? 0)}
      </Button>
      <div className="moment__body">
        {said.map((row, index) => (
          <p key={row.start_ms}>
            {row.speaker && row.speaker !== said[index - 1]?.speaker ? <strong className="small">{row.speaker}: </strong> : null}
            <Button
              variant="plain"
              className="moment__line"
              aria-label={`Play from ${clock(row.start_ms)}: ${row.text}`}
              aria-current={(now !== null && now >= row.start_ms && now < row.end_ms) || undefined}
              onClick={() => onPlay(row.start_ms)}
            >
              {row.text}
            </Button>
          </p>
        ))}
        {unit.shown ? <p className="muted small"><strong>On screen:</strong> {unit.shown}</p> : null}
        {unit.seen ? <p className="muted small"><strong>Picture:</strong> {unit.seen}</p> : null}
        {said.length || unit.shown || unit.seen ? null : <p>{unit.text}</p>}
        <SponsorChoice document={document} unit={unit} />
      </div>
      {unit.still ? <Still document={document} name={unit.still} alt={unit.seen ?? `Picture at ${clock(unit.start_ms ?? 0)}`} /> : null}
    </li>
  );
}

function SponsorChoice({ document, unit }: { document: string; unit: MediaUnit }) {
  const base = useViewerKnowledgeBase();
  const queries = useQueryClient();
  const mark = useMutation({
    mutationFn: (verdict: "ad" | "not_an_ad") =>
      media.mark(document, unit.start_ms ?? 0, unit.end_ms ?? 0, verdict, base),
    onSuccess: () => queries.invalidateQueries({ queryKey: ["media-record", document] }),
  });
  const found = unit.sponsor;
  const out = leftOut(found?.mark);
  return (
    <div className="moment__sponsor">
      {found ? (
        <span className={`state-chip state-chip--${out ? "warn" : "off"}`}>
          {sponsorSays({ start_ms: 0, end_ms: 0, sponsor: "", certainty: null, by: "", ...found })}
          {out ? ", left out of answers" : ""}
        </span>
      ) : null}
      <Button variant="ghost" size="small" data-permission="sources.manage" disabled={mark.isPending} onClick={() => mark.mutate(out ? "not_an_ad" : "ad")}>
        {out ? "Put back" : "Mark as sponsor"}
      </Button>
      {mark.isError ? <span className="error small" role="alert">{(mark.error as Error).message}</span> : null}
    </div>
  );
}

export function PageLinks({ record }: { record: MediaRecord }) {
  const link = record.link;
  if (!link && !record.pages?.length) return null;
  return (
    <div className="recording__links small">
      {link ? <p><a href={link.url} target="_blank" rel="noopener noreferrer">Open on {link.site || "its site"}</a></p> : null}
      {record.pages?.length ? (
        <>
          <p className="muted">Shown on these pages:</p>
          <ul>
            {record.pages.map((page) => (
              <li key={page.document}><a href={page.url} target="_blank" rel="noopener noreferrer">{page.title}</a></li>
            ))}
          </ul>
        </>
      ) : null}
    </div>
  );
}
