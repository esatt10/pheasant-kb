import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type SettingScope } from "../api/client";
import type { WebResearchMode, WebResearchSettings } from "../api/types";

const MODE_LABEL: Record<WebResearchMode, string> = {
  off: "Off",
  fallback: "When the knowledge base falls short",
  always: "Every answer",
  agentic: "Inside the answer: every search asks the web too",
};

/**
 * Web research for this knowledge base: whether an answer searches the web,
 * and whether the pages it cited are kept as a source. The same operation as
 * MCP `configure_web_research`, `PUT /research/settings` and the chat's
 * `@web on|off`; one person's question can still say `@web` or `@noweb`, or
 * pick in the composer, for that answer alone.
 *
 * `scope` picks whose setting this is: the workspace default (`knowledgeBase:
 * null`) or one pooled knowledge base's own, chosen on the Admin page.
 */
export function WebResearchPanel({ scope }: { scope?: SettingScope } = {}) {
  const queryClient = useQueryClient();
  const key = ["web-research", scope?.knowledgeBase ?? null];
  const settings = useQuery({ queryKey: key, queryFn: () => api.webResearch(scope) });
  const change = useMutation({
    mutationFn: (body: Partial<WebResearchSettings["settings"]>) => api.configureWebResearch(body, scope),
    onSuccess: (data) => {
      queryClient.setQueryData(key, data);
      // Another knowledge base may inherit what changed, and the scope bar
      // names what this one sets for itself.
      void queryClient.invalidateQueries({ queryKey: ["web-research"] });
      void queryClient.invalidateQueries({ queryKey: ["setting-scopes"] });
    },
  });

  if (settings.isLoading) return <p className="muted small">Loading…</p>;
  if (settings.isError)
    return <div className="banner banner--error">{(settings.error as Error).message}</div>;
  const data = settings.data!;
  const { mode, keep, max_pages: maxPages } = data.settings;
  return (
    <section className="section controls-card" aria-labelledby="web-research-title">
      <div className="controls-card__head">
        <h2 className="section__title" id="web-research-title">
          Web research
        </h2>
        <span className={`pill ${mode === "off" ? "" : "pill--accent"}`}>{MODE_LABEL[mode]}</span>
      </div>
      <p className="muted small">
        When it is on, an answer the sources cannot support searches the web, reads up to{" "}
        {maxPages} public pages and cites them beside your documents. Only pages an answer cites
        are kept, in the <code>{data.source}</code> source, so they are searched like anything
        else next time.
      </p>
      {!data.connected ? (
        <div className="banner banner--info" role="note">
          No web search service is connected yet. Set <code>{data.key}</code> to a SearXNG
          instance (free, no account or key); until then an answer says web research is not
          connected and keeps its knowledge base answer.
        </div>
      ) : null}
      {change.isError ? (
        <div className="banner banner--error">{(change.error as Error).message}</div>
      ) : null}
      <fieldset className="controls-card__form" disabled={change.isPending}>
        <legend className="muted small">Default for every answer</legend>
        {data.modes.map((value) => (
          <label key={value} className="small">
            <input
              type="radio"
              name="web-research-mode"
              checked={mode === value}
              onChange={() => change.mutate({ mode: value })}
            />{" "}
            {MODE_LABEL[value]}
          </label>
        ))}
        <label className="small">
          <input type="checkbox" checked={keep} onChange={(event) => change.mutate({ keep: event.target.checked })} />{" "}
          Keep the pages an answer cites as a source
        </label>
      </fieldset>
      {data.updated_at ? (
        <p className="muted small">
          Changed {new Date(data.updated_at).toLocaleString()}
          {data.updated_by ? ` by ${data.updated_by}` : ""}.
        </p>
      ) : null}
    </section>
  );
}
