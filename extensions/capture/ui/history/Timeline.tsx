import { useMemo } from "react";
import { useInfiniteQuery, useMutation, useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { Button, Select } from "@pheasant/ui/components/form";
import { historyApi } from "./api";
import {
  FILTERS, VOICES, byDay, changeText, changeTitle, clock, dayKey, dayTitle, lanes, plural, rangeText, shiftDays, shownLine,
  validDay, weekOf, type Filters, type Sitting,
} from "./model";
import { Failure, OpenConversation, TurnLine, useRefresh } from "./parts";
import type { Change, Session } from "./types";

export function Timeline() {
  const [params, setParams] = useSearchParams();
  const today = dayKey(new Date().toISOString());
  const picked = validDay(params.get("week"));
  const first = picked ?? shiftDays(today, -6);
  const week = useMemo(() => weekOf(first), [first]);
  const filters: Filters = Object.fromEntries(FILTERS.flatMap((name) => (params.get(name) ? [[name, params.get(name) as string]] : [])));
  const change = (name: string, value: string | null) =>
    setParams((held) => {
      const next = new URLSearchParams(held);
      if (value) next.set(name, value);
      else next.delete(name);
      return next;
    });
  const channels = useQuery({ queryKey: ["ai-history", "channels", {}], queryFn: () => historyApi.channels() });
  const topics = useQuery({ queryKey: ["ai-history", "topics", {}], queryFn: () => historyApi.topics() });
  const sessions = useQuery({
    queryKey: ["ai-history", "sessions", filters, week.since],
    queryFn: () => historyApi.sessions({ ...filters, session: undefined, since: week.since, until: week.until }),
  });
  const range = picked ? { since: week.since, until: week.until } : {};
  const lines = useInfiniteQuery({
    queryKey: ["ai-history", "timeline", filters, range],
    queryFn: ({ pageParam }) => historyApi.timeline({ ...filters, ...range }, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next,
    refetchInterval: 30_000,
  });
  const days = useMemo(() => byDay(lines.data?.pages.flatMap((page) => page.items) ?? []), [lines.data]);
  const held = useMemo(() => new Map((sessions.data?.items ?? []).map((session) => [session.id, session])), [sessions.data]);
  const narrowed = Object.keys(filters).length > 0 || picked !== null;
  return (
    <section aria-label="Timeline">
      <div className="aih-filters">
        <div className="aih-week" role="group" aria-label="Week">
          <Button size="small" aria-label="The week before" onClick={() => change("week", shiftDays(first, -7))}>‹</Button>
          <span>{rangeText(week.days)}</span>
          <Button size="small" aria-label="The week after" disabled={shiftDays(first, 6) >= today} onClick={() => change("week", shiftDays(first, 7))}>›</Button>
        </div>
        <Select compact aria-label="Channel" value={filters.channel ?? ""} onChange={(event) => change("channel", event.target.value)}>
          <option value="">All channels</option>
          {(channels.data?.items ?? []).map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
        </Select>
        <Select compact aria-label="Topic" value={filters.topic ?? ""} onChange={(event) => change("topic", event.target.value)}>
          <option value="">All topics</option>
          {(topics.data?.items ?? []).map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
        </Select>
        <Select compact aria-label="Who spoke" value={filters.voice ?? ""} onChange={(event) => change("voice", event.target.value)}>
          <option value="">Everyone who spoke</option>
          {Object.entries(VOICES).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </Select>
        {narrowed ? <Button size="small" variant="ghost" onClick={() => setParams({})}>Clear</Button> : null}
      </div>
      <Lanes
        days={week.days}
        since={week.since}
        until={week.until}
        sessions={sessions.data?.items ?? []}
        open={filters.session ?? null}
        onOpen={(id) => change("session", filters.session === id ? null : id)}
      />
      <Failure error={lines.error} fallback="The timeline could not be loaded." />
      {lines.isLoading ? <p className="muted">Loading…</p> : null}
      {lines.data && days.length === 0 ? <p className="muted">Nothing here for these filters.</p> : null}
      {days.map((day) => (
        <section key={day.key} aria-label={dayTitle(day.key)}>
          <h2 className="aih-day">{dayTitle(day.key)}</h2>
          <ol className="aih-events">
            {day.entries.map((entry) =>
              entry.kind === "change" ? (
                <ChangeRow key={entry.id} change={entry} />
              ) : (
                <SittingRow key={entry.id} sitting={entry} session={held.get(entry.id)} />
              ),
            )}
          </ol>
        </section>
      ))}
      {lines.hasNextPage ? (
        <Button pending={lines.isFetchingNextPage} onClick={() => void lines.fetchNextPage()}>Show older</Button>
      ) : null}
    </section>
  );
}

function Lanes({
  days,
  since,
  until,
  sessions,
  open,
  onOpen,
}: {
  days: string[];
  since: string;
  until: string;
  sessions: Session[];
  open: string | null;
  onOpen: (id: string) => void;
}) {
  const rows = useMemo(() => lanes(sessions, since, until), [sessions, since, until]);
  if (rows.length === 0) return <p className="small muted">No sessions in this week.</p>;
  return (
    <div className="aih-lanes" role="group" aria-label={`Sessions from ${rangeText(days)}, by channel`}>
      <div className="aih-lanes__days" aria-hidden="true">
        {days.map((day) => {
          const [name, number] = [dayTitle(day).slice(0, 3), Number(day.slice(-2))];
          return <span key={day}>{name}<i> {number}</i></span>;
        })}
      </div>
      {rows.map((lane) => (
        <div key={lane.id} className="aih-lane">
          <b>{lane.name}</b>
          <div className="aih-lane__track">
            {lane.bars.map(({ session, left, width }) => (
              <Button
                key={session.id}
                variant="plain"
                className="aih-lane__bar"
                style={{ left: `${left}%`, width: `${width}%` }}
                aria-pressed={open === session.id}
                aria-label={`${session.conversation.title ?? "Conversation"}, ${session.product_name}, ${dayTitle(dayKey(session.started_at))} at ${clock(session.started_at)}, ${plural(session.exchanges, "exchange")}`}
                title={`${session.conversation.title ?? "Conversation"} · ${clock(session.started_at)}`}
                onClick={() => onOpen(session.id)}
              />
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

function SittingRow({ sitting, session }: { sitting: Sitting; session: Session | undefined }) {
  const line = shownLine(sitting);
  const topics = new Map(sitting.turns.flatMap((turn) => turn.topics).map((topic) => [topic.id, topic]));
  return (
    <li className="aih-event">
      <time dateTime={sitting.at}>{clock(sitting.at)}</time>
      <div>
        <p className="aih-event__head">
          <OpenConversation id={line.conversation.id} turn={line.id}>{line.conversation.title ?? "Conversation"}</OpenConversation>
          <span className="small muted">
            {line.product_name}
            {line.channel.name ? ` · ${line.channel.name}` : ""}
            {session ? ` · session ${session.number}` : ""} · {plural(session?.exchanges ?? sitting.exchanges, "exchange")}
            {line.session.guessed ? " · session guessed from a pause" : ""}
          </span>
        </p>
        {topics.size > 0 ? (
          <p className="aih-topics">
            {[...topics.values()].map((topic) => (
              <span key={topic.id} className={`aih-topic${topic.set_by === "you" ? "" : " aih-topic--suggested"}`}>
                {topic.name}
                {topic.set_by === "you" ? "" : " · suggested"}
              </span>
            ))}
          </p>
        ) : null}
        <TurnLine turn={line} />
      </div>
    </li>
  );
}

function ChangeRow({ change }: { change: Change }) {
  const refresh = useRefresh();
  const undo = useMutation({ mutationFn: () => historyApi.undo(change.id), onSuccess: refresh });
  return (
    <li className="aih-event">
      <time dateTime={change.at}>{clock(change.at)}</time>
      <div>
        <p className="aih-event__head">
          <b>{changeTitle(change)}</b>
          <span className="small muted">{changeText(change)}</span>
          {change.undone ? <span className="pill">Undone</span> : null}
          {change.can_undo ? <Button size="small" pending={undo.isPending} onClick={() => undo.mutate()}>Undo</Button> : null}
        </p>
        <Failure error={undo.error} fallback="That could not be undone." />
      </div>
    </li>
  );
}
