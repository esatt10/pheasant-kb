import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Button, serviceErrorMessage } from "@pheasant/ui/components/form";
import { builderFolderLink } from "@pheasant/ui/browser/builderLink";
import { captureApi } from "./api";
import { EmptyTab } from "./EmptyTab";
import { TRAIL_SETTINGS_KEY, TrailSettings, useTrailSettings } from "./TrailSettings";
import { dayLabel, decisionText, eventActions, hostOf, reasonText, safeHref, withEntry } from "./model";
import type { TrailEvent, TrailSession } from "./types";

export function TrailPage() {
  const queryClient = useQueryClient();
  const sessions = useQuery({
    queryKey: ["trail-sessions"],
    queryFn: () => captureApi.trailSessions(),
    retry: false,
  });
  const settings = useTrailSettings();
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["trail-sessions"] });
    void queryClient.invalidateQueries({ queryKey: ["captures"] });
  };
  const notWork = useMutation({ mutationFn: (eventId: string) => captureApi.notWork(eventId), onSuccess: refresh });
  const remove = useMutation({ mutationFn: (captureId: string) => captureApi.remove(captureId), onSuccess: refresh });
  const makePrivate = useMutation({
    mutationFn: (captureId: string) => captureApi.setPrivate(captureId, true),
    onSuccess: refresh,
  });
  const neverSite = useMutation({
    mutationFn: (host: string) => {
      const current = settings.data;
      return captureApi.putTrailSettings({ never_collect: withEntry(current?.never_collect ?? [], host) });
    },
    onSuccess: (next) => {
      queryClient.setQueryData(TRAIL_SETTINGS_KEY, next);
      refresh();
    },
  });
  const failures = [notWork, remove, makePrivate, neverSite].find((mutation) => mutation.isError);
  const list = sessions.data?.sessions ?? [];
  return (
    <div className="trail-page">
      <p className="muted">
        What you read and what your agents read, by session. Remove and Make private act on what was captured;
        Not work teaches the trail to leave similar pages out.
      </p>
      {sessions.isLoading ? <p className="muted">Loading…</p> : null}
      {sessions.isError ? <p className="error">{serviceErrorMessage(sessions.error, "The trail could not be loaded.")}</p> : null}
      {failures ? <p className="error">{serviceErrorMessage(failures.error, "That change was not saved.")}</p> : null}
      {sessions.data && list.length === 0 ? (
        <EmptyTab title={Object.values(settings.data?.collectors ?? {}).some(Boolean) ? "Nothing on your trail yet" : "Your trail is off"}>
          <p>
            The trail is a private list of what you and your agents read. Pages that match your knowledge base are kept
            and become searchable; the rest are only listed here, and forgotten after{" "}
            {settings.data?.retention_days ?? 14} days.
          </p>
          <p>
            To fill it, switch on work folders or agent reads below. It stays off until you do, and nobody else can see
            it, Admins included.
          </p>
        </EmptyTab>
      ) : null}
      {list.map((session) => (
        <SessionBlock
          key={session.session_id}
          session={session}
          onRemove={(captureId) => remove.mutate(captureId)}
          onNotWork={(eventId) => notWork.mutate(eventId)}
          onMakePrivate={(captureId) => makePrivate.mutate(captureId)}
          onNeverSite={(host) => neverSite.mutate(host)}
        />
      ))}
      <TrailSettings />
    </div>
  );
}

function SessionBlock({
  session,
  onRemove,
  onNotWork,
  onMakePrivate,
  onNeverSite,
}: {
  session: TrailSession;
  onRemove: (captureId: string) => void;
  onNotWork: (eventId: string) => void;
  onMakePrivate: (captureId: string) => void;
  onNeverSite: (host: string) => void;
}) {
  const knowledgeBase = session.events[0]?.knowledge_base;
  return (
    <section className="trail-session" aria-label={`Session on ${dayLabel(session.started_at)}`}>
      <div className="trail-session__head">
        <h2>
          {dayLabel(session.started_at)}
          {session.folder ? ` · ${session.folder}` : ""}
        </h2>
        {knowledgeBase && session.uploads.length > 0 ? (
          <Link className="small" to={session.folder ? builderFolderLink(knowledgeBase, "captures", session.folder) : `/builder?kb=${encodeURIComponent(knowledgeBase)}`}>
            Open in Builder
          </Link>
        ) : null}
      </div>
      <p className="small muted">
        {session.events.length} item{session.events.length === 1 ? "" : "s"}
        {session.uploads.length > 0 ? ` · ${session.uploads.length} uploaded` : ""}
        {session.topic.length > 0 ? ` · ${session.topic.join(", ")}` : ""}
      </p>
      <ul className="trail-session__events">
        {session.events.map((event) => (
          <TrailRow
            key={event.event_id}
            event={event}
            onRemove={onRemove}
            onNotWork={onNotWork}
            onMakePrivate={onMakePrivate}
            onNeverSite={onNeverSite}
          />
        ))}
      </ul>
    </section>
  );
}

function TrailRow({
  event,
  onRemove,
  onNotWork,
  onMakePrivate,
  onNeverSite,
}: {
  event: TrailEvent;
  onRemove: (captureId: string) => void;
  onNotWork: (eventId: string) => void;
  onMakePrivate: (captureId: string) => void;
  onNeverSite: (host: string) => void;
}) {
  const actions = eventActions(event);
  const href = safeHref(event.url);
  const reason = reasonText(event.reason);
  return (
    <li className="trail-event">
      <div className="trail-event__head">
        {href ? (
          <a href={href} target="_blank" rel="noopener noreferrer">
            {event.title || event.host}
          </a>
        ) : (
          <span>{event.title || event.host}</span>
        )}
        <span className="pill">{decisionText(event)}</span>
        {event.origin === "agent" || event.agent ? <span className="pill">{event.agent ?? "Agent"}</span> : null}
      </div>
      <p className="small muted">
        {hostOf(event.url)} · {dayLabel(event.at)}
        {reason ? ` · ${reason}` : ""}
        {event.score > 0 ? ` · score ${event.score.toFixed(2)}` : ""}
      </p>
      <div className="trail-event__actions">
        {actions.remove && event.capture_id ? (
          <Button size="small" variant="ghost" onClick={() => onRemove(event.capture_id as string)}>
            Remove
          </Button>
        ) : null}
        {actions.makePrivate && event.capture_id ? (
          <Button size="small" variant="ghost" onClick={() => onMakePrivate(event.capture_id as string)}>
            Make private
          </Button>
        ) : null}
        {actions.notWork ? (
          <Button size="small" variant="ghost" onClick={() => onNotWork(event.event_id)}>
            Not work
          </Button>
        ) : null}
        {event.host ? (
          <Button size="small" variant="ghost" onClick={() => onNeverSite(event.host)}>
            Never this site
          </Button>
        ) : null}
      </div>
    </li>
  );
}
