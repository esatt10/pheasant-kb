import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { KIND_LABEL, PLATFORM_LABEL, workplaceApi } from "./api";
import type { Destination, Link } from "./api";

/**
 * Where a person meets @pheasant in Slack and Teams. The bot's private link
 * lands here with `?code=`, so the first thing shown is "is this you?";
 * below it are the accounts already linked, which notices reach each, and
 * the channels an Admin bound (and to which sources).
 */

function ConfirmLink({ code, onDone }: { code: string; onDone: () => void }) {
  const client = useQueryClient();
  const info = useQuery({ queryKey: ["workplace-code", code], queryFn: () => workplaceApi.describeCode(code), retry: false });
  const claim = useMutation({
    mutationFn: () => workplaceApi.claim(code),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ["workplace-delivery"] });
      onDone();
    },
  });
  if (info.isLoading) return <section className="card"><p className="muted">Checking the link…</p></section>;
  if (info.error) return <section className="card"><p className="error">{(info.error as Error).message}</p></section>;
  const found = info.data!;
  return (
    <section className="card">
      <h2 className="section__title">Link your {PLATFORM_LABEL[found.platform]} account</h2>
      <p>
        <strong>{found.user_name || found.user_id}</strong> in {PLATFORM_LABEL[found.platform]} will ask questions as{" "}
        <strong>{found.you}</strong>, with the same access you have here. Answers there cite only what you may read.
      </p>
      {claim.error ? <p className="error">{(claim.error as Error).message}</p> : null}
      <div className="wp-actions">
        <button type="button" className="btn btn--primary" disabled={claim.isPending} onClick={() => claim.mutate()}>
          Link this account
        </button>
        <button type="button" className="btn btn--ghost" onClick={onDone}>Not me</button>
      </div>
    </section>
  );
}

function DeliveryRow({ link, destination, kinds }: { link: Link; destination?: Destination; kinds: string[] }) {
  const client = useQueryClient();
  const [chosen, setChosen] = useState<string[]>(destination?.kinds ?? kinds);
  const [start, setStart] = useState(destination?.quiet_start ?? "");
  const [end, setEnd] = useState(destination?.quiet_end ?? "");
  const [tz, setTz] = useState(destination?.tz ?? Intl.DateTimeFormat().resolvedOptions().timeZone ?? "");
  const save = useMutation({
    mutationFn: () => workplaceApi.setDelivery({
      platform: link.platform, kinds: chosen, quiet_start: start || undefined, quiet_end: end || undefined, tz: tz || undefined,
    }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["workplace-delivery"] }),
  });
  const unlink = useMutation({
    mutationFn: () => workplaceApi.unlink(link),
    onSuccess: () => client.invalidateQueries({ queryKey: ["workplace-delivery"] }),
  });
  const toggle = (kind: string) => setChosen((now) => (now.includes(kind) ? now.filter((k) => k !== kind) : [...now, kind]));
  return (
    <section className="card wp-account">
      <h3 className="section__title">{PLATFORM_LABEL[link.platform]}: {link.user_name || link.user_id}</h3>
      <fieldset className="wp-kinds">
        <legend className="muted small">Send me a message when</legend>
        {kinds.map((kind) => (
          <label key={kind} className="wp-check">
            <input type="checkbox" checked={chosen.includes(kind)} onChange={() => toggle(kind)} /> {KIND_LABEL[kind] ?? kind}
          </label>
        ))}
      </fieldset>
      <div className="wp-quiet">
        <label className="field">Quiet from <input className="text-input text-input--small" type="time" value={start} onChange={(e) => setStart(e.target.value)} /></label>
        <label className="field">until <input className="text-input text-input--small" type="time" value={end} onChange={(e) => setEnd(e.target.value)} /></label>
        <label className="field">Time zone <input className="text-input text-input--small" value={tz} onChange={(e) => setTz(e.target.value)} /></label>
      </div>
      <p className="muted small">Notices that arrive in quiet hours wait and are sent when they end.</p>
      {save.error ? <p className="error">{(save.error as Error).message}</p> : null}
      {unlink.error ? <p className="error">{(unlink.error as Error).message}</p> : null}
      <div className="wp-actions">
        <button type="button" className="btn btn--small btn--primary" disabled={save.isPending} onClick={() => save.mutate()}>Save</button>
        <button type="button" className="btn btn--small btn--danger" disabled={unlink.isPending} onClick={() => unlink.mutate()}>Unlink</button>
      </div>
    </section>
  );
}

export function WorkplacePage() {
  const [params, setParams] = useSearchParams();
  const code = params.get("code");
  const delivery = useQuery({ queryKey: ["workplace-delivery"], queryFn: workplaceApi.delivery });
  const bindings = useQuery({ queryKey: ["workplace-bindings"], queryFn: workplaceApi.bindings });
  const clearCode = () => {
    const next = new URLSearchParams(params);
    next.delete("code");
    setParams(next, { replace: true });
  };
  return (
    <div className="page wp-page">
      <header className="page__header">
        <h1>Slack &amp; Teams</h1>
        <p className="muted">
          Mention @pheasant in a thread, or message it directly, to get an answer with citations. Reply “save” in a
          thread to keep it in the knowledge base.
        </p>
      </header>
      {code ? <ConfirmLink code={code} onDone={clearCode} /> : null}
      <h2 className="section__title">Your linked accounts</h2>
      {delivery.isLoading ? <p className="muted">Loading…</p> : null}
      {delivery.error ? <p className="error">{(delivery.error as Error).message}</p> : null}
      {delivery.data && !delivery.data.linked.length ? (
        <p className="muted">None yet. Message the bot in Slack or Teams and it sends you a private link to this page.</p>
      ) : null}
      {delivery.data?.linked.map((link) => (
        <DeliveryRow
          key={`${link.platform}:${link.team_id}:${link.user_id}`}
          link={link}
          kinds={delivery.data!.kinds}
          destination={delivery.data!.destinations.find((d) => d.platform === link.platform)}
        />
      ))}
      {delivery.data?.recent.length ? (
        <>
          <h2 className="section__title">Recent messages</h2>
          <ul className="wp-recent">
            {delivery.data.recent.map((item) => (
              <li key={`${item.notice_key}:${item.platform}`}>
                <span>{KIND_LABEL[item.kind] ?? item.kind}</span>{" "}
                <span className="muted small">{PLATFORM_LABEL[item.platform]} · {item.status}{item.error ? ` · ${item.error}` : ""} · {item.created_at}</span>
              </li>
            ))}
          </ul>
        </>
      ) : null}
      <h2 className="section__title">Channels</h2>
      {bindings.data && !bindings.data.bindings.length ? (
        <p className="muted">No channel is bound yet. An Admin binds a channel to the sources it may answer from.</p>
      ) : null}
      {bindings.data?.bindings.length ? (
        <ul className="wp-recent">
          {bindings.data.bindings.map((b) => (
            <li key={`${b.platform}:${b.channel_id}`}>
              <strong>{b.label || b.channel_id}</strong>{" "}
              <span className="muted small">
                {PLATFORM_LABEL[b.platform]} · {b.sources.length ? b.sources.join(", ") : "every source"}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
