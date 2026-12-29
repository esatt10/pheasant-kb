import { useQuery } from "@tanstack/react-query";
import { api, type SettingScope } from "../api/client";
import { capLine, missingProviderNote } from "./exaUsage";

export function WebResearchPanel({ scope }: { scope?: SettingScope } = {}) {
  const settings = useQuery({ queryKey: ["web-research", scope?.knowledgeBase ?? null], queryFn: () => api.webResearch(scope) });
  if (settings.isLoading) return <p className="muted small">Loading…</p>;
  if (settings.isError) return <div className="banner banner--error">{(settings.error as Error).message}</div>;
  const data = settings.data!;
  const providers = data.providers ?? data.settings.providers ?? [data.provider];
  const note = missingProviderNote({ connected: data.connected, searxng: data.searxng_connected, key: data.key, providers, exa: data.exa });
  return (
    <section className="section controls-card" aria-labelledby="web-research-title">
      <div className="controls-card__head">
        <h2 className="section__title" id="web-research-title">
          Web search
        </h2>
        <span className={`pill ${data.settings.mode === "off" ? "" : "pill--accent"}`}>{data.settings.mode === "off" ? "Off" : "On"}</span>
      </div>
      <p className="muted small">
        Only the question&apos;s own words are sent, never text from your documents. Pages an answer cites are kept in
        the <code>{data.source}</code> source when you keep them.
      </p>
      {note ? (
        <div className="banner banner--info" role="note">
          {note}
        </div>
      ) : null}
      <p className="muted small">{capLine(data.exa)}</p>
      {data.updated_at ? (
        <p className="muted small">
          Changed {new Date(data.updated_at).toLocaleString()}
          {data.updated_by ? ` by ${data.updated_by}` : ""}.
        </p>
      ) : null}
    </section>
  );
}
