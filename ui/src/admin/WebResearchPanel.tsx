import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type SettingScope } from "../api/client";
import type { WebResearchMode, WebResearchSettings } from "../api/types";
import { Checkbox, Select, TextInput } from "../components/form";
import { capLine, missingProviderNote, providerChoice, providersFor, type ProviderChoice } from "./exaUsage";

const PROVIDER_LABEL: Record<ProviderChoice, string> = {
  searxng: "SearXNG only",
  exa_first: "Exa first, SearXNG if Exa cannot answer",
  searxng_first: "SearXNG first, Exa if SearXNG cannot answer",
  exa: "Exa only",
};

const EXA_TYPES = ["lite", "auto", "deep-lite", "deep"];

const MODE_LABEL: Record<WebResearchMode, string> = {
  off: "Off",
  fallback: "When the knowledge base falls short",
  always: "Every answer",
  agentic: "Inside the answer: every search asks the web too",
};

export function WebResearchPanel({ scope }: { scope?: SettingScope } = {}) {
  const queryClient = useQueryClient();
  const key = ["web-research", scope?.knowledgeBase ?? null];
  const settings = useQuery({ queryKey: key, queryFn: () => api.webResearch(scope) });
  const change = useMutation({
    mutationFn: (body: Partial<WebResearchSettings["settings"]>) => api.configureWebResearch(body, scope),
    onSuccess: (data) => {
      queryClient.setQueryData(key, data);
      void queryClient.invalidateQueries({ queryKey: ["web-research"] });
      void queryClient.invalidateQueries({ queryKey: ["setting-scopes"] });
    },
  });

  if (settings.isLoading) return <p className="muted small">Loading…</p>;
  if (settings.isError)
    return <div className="banner banner--error">{(settings.error as Error).message}</div>;
  const data = settings.data!;
  const { mode, keep, max_pages: maxPages } = data.settings;
  const providers = data.providers ?? data.settings.providers ?? [data.provider];
  const choice = providerChoice(providers);
  const exaReady = Boolean(data.exa?.connected);
  const note = missingProviderNote({ connected: data.connected, searxng: data.searxng_connected, key: data.key, providers, exa: data.exa });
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
      {note ? (
        <div className="banner banner--info" role="note">
          {note}
        </div>
      ) : null}
      {change.isError ? (
        <div className="banner banner--error">{(change.error as Error).message}</div>
      ) : null}
      <fieldset className="controls-card__form" disabled={change.isPending}>
        <legend className="muted small">Default for every answer</legend>
        {data.modes.map((value) => (
          <label key={value} className="small">
            <TextInput plain
              type="radio"
              name="web-research-mode"
              checked={mode === value}
              onChange={() => change.mutate({ mode: value })}
            />{" "}
            {MODE_LABEL[value]}
          </label>
        ))}
        <label className="small">
          <Checkbox checked={keep} onChange={(event) => change.mutate({ keep: event.target.checked })} />{" "}
          Keep the pages an answer cites as a source
        </label>
      </fieldset>
      <fieldset className="controls-card__form" disabled={change.isPending}>
        <legend className="muted small">Search providers</legend>
        {(Object.keys(PROVIDER_LABEL) as ProviderChoice[]).map((value) => (
          <label key={value} className="small">
            <TextInput plain
              type="radio"
              name="web-research-providers"
              checked={choice === value}
              disabled={value !== "searxng" && !exaReady}
              onChange={() => change.mutate({ providers: providersFor(value) })}
            />{" "}
            {PROVIDER_LABEL[value]}
          </label>
        ))}
        {!exaReady ? (
          <p className="muted small">
            Add the <code>{data.exa?.connection ?? "exa"}</code> connection in Sources &gt; Connections to use Exa.
          </p>
        ) : null}
        <label className="small">
          Exa search type{" "}
          <Select
            value={data.settings.exa_type}
            disabled={!exaReady}
            onChange={(event) => change.mutate({ exa_type: event.target.value })}
          >
            {EXA_TYPES.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </Select>
        </label>
        <p className="muted small">Lite answers fastest; deep searches take several seconds and cost more.</p>
        <label className="small">
          <Checkbox
            checked={data.settings.exa_passages}
            disabled={!exaReady}
            onChange={(event) => change.mutate({ exa_passages: event.target.checked })}
          />{" "}
          Read Exa&apos;s excerpts instead of fetching pages
        </label>
        <label className="small">
          Monthly Exa cap in dollars{" "}
          <TextInput
            type="number"
            min={0}
            step="0.01"
            disabled={!exaReady}
            defaultValue={data.settings.exa_monthly_cap_dollars ?? ""}
            key={String(data.settings.exa_monthly_cap_dollars)}
            onBlur={(event) => {
              const text = event.target.value.trim();
              const next = text === "" ? null : Number(text);
              if (next !== data.settings.exa_monthly_cap_dollars) change.mutate({ exa_monthly_cap_dollars: next });
            }}
          />
        </label>
        {(["fallback", "refuse"] as const).map((value) => (
          <label key={value} className="small">
            <TextInput plain
              type="radio"
              name="web-research-over-cap"
              checked={data.settings.exa_over_cap === value}
              disabled={!exaReady}
              onChange={() => change.mutate({ exa_over_cap: value })}
            />{" "}
            {value === "fallback" ? "Over the cap, fall back to SearXNG" : "Over the cap, refuse web search"}
          </label>
        ))}
        <p className="muted small">{capLine(data.exa)}</p>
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
