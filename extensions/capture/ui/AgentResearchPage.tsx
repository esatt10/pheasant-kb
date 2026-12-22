import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Field, TextInput, serviceErrorMessage } from "@pheasant/ui/components/form";
import { captureApi } from "./api";
import { EmptyTab } from "./EmptyTab";
import { dayLabel, hasAgentFilters, safeHref } from "./model";
import type { AgentFilters, AgentSearch } from "./types";

const FIELDS: { key: keyof AgentFilters; label: string }[] = [
  { key: "agent", label: "Agent" },
  { key: "repo", label: "Repository" },
  { key: "knowledge_base", label: "Knowledge base" },
  { key: "tool", label: "Tool" },
  { key: "query", label: "Query" },
];

export function AgentResearchPage() {
  const [draft, setDraft] = useState<AgentFilters>({});
  const [applied, setApplied] = useState<AgentFilters>({});
  const [confirming, setConfirming] = useState(false);
  const queryClient = useQueryClient();
  const searches = useQuery({
    queryKey: ["agent-searches", applied],
    queryFn: () => captureApi.agentSearches(applied),
    retry: false,
  });
  const refresh = () => {
    setConfirming(false);
    void queryClient.invalidateQueries({ queryKey: ["agent-searches"] });
  };
  const deleteOne = useMutation({ mutationFn: (eventId: string) => captureApi.deleteAgentSearch(eventId), onSuccess: refresh });
  const deleteMatching = useMutation({ mutationFn: () => captureApi.deleteAgentSearches(applied), onSuccess: refresh });
  const rows = searches.data?.searches ?? [];
  const filtered = hasAgentFilters(applied);
  const failure = deleteOne.isError
    ? serviceErrorMessage(deleteOne.error, "That search was not deleted.")
    : deleteMatching.isError
      ? serviceErrorMessage(deleteMatching.error, "The searches were not deleted.")
      : null;
  return (
    <div className="agent-research-page">
      <p className="muted">
        What your agents searched and fetched through pheasant, with the pages they kept. Filter by agent, repository
        or knowledge base; delete what you filtered.
      </p>
      {rows.length > 0 || filtered ? <form
        className="agent-research-page__filters"
        onSubmit={(event) => {
          event.preventDefault();
          setApplied(draft);
        }}
      >
        {FIELDS.map(({ key, label }) => (
          <Field key={key} label={label}>
            <TextInput
              value={String(draft[key] ?? "")}
              onChange={(event) => setDraft({ ...draft, [key]: event.target.value })}
            />
          </Field>
        ))}
        <Button type="submit" variant="primary" size="small">
          Apply filters
        </Button>
      </form> : null}
      {searches.isLoading ? <p className="muted">Loading…</p> : null}
      {searches.isError ? <p className="error">{serviceErrorMessage(searches.error, "Agent research could not be loaded.")}</p> : null}
      {failure ? <p className="error">{failure}</p> : null}
      {searches.data && rows.length === 0 && filtered ? <p className="muted">No agent searches match.</p> : null}
      {searches.data && rows.length === 0 && !filtered ? (
        <EmptyTab title="No agent searches yet">
          <p>
            When an agent such as Claude Code searches the web for you, each search and the pages it found are kept
            here. Agents check this log before searching again, so the same ground is not covered twice.
          </p>
          <p>Connect your agent with the plugin under Get started, then let it search once. Only you can see this log.</p>
        </EmptyTab>
      ) : null}
      {filtered && rows.length > 0 ? (
        <div className="agent-research-page__bulk">
          {confirming ? (
            <>
              <span className="small">Delete the {rows.length} searches shown by these filters? This cannot be undone.</span>
              <Button size="small" variant="danger" pending={deleteMatching.isPending} onClick={() => deleteMatching.mutate()}>
                Yes, delete them
              </Button>
              <Button size="small" variant="ghost" onClick={() => setConfirming(false)}>
                Keep them
              </Button>
            </>
          ) : (
            <Button size="small" variant="danger" onClick={() => setConfirming(true)}>
              Delete searches matching these filters
            </Button>
          )}
        </div>
      ) : null}
      <ul className="agent-research-page__list" aria-label="Agent searches">
        {rows.map((search) => (
          <SearchRow
            key={search.event_id}
            search={search}
            pending={deleteOne.isPending && deleteOne.variables === search.event_id}
            onDelete={() => deleteOne.mutate(search.event_id)}
          />
        ))}
      </ul>
    </div>
  );
}

function SearchRow({ search, pending, onDelete }: { search: AgentSearch; pending: boolean; onDelete: () => void }) {
  const title = search.query || search.title || search.url || search.kind;
  return (
    <li className="agent-search">
      <div className="agent-search__head">
        <h2 className="agent-search__title">{title}</h2>
        {search.agent ? <span className="pill">{search.agent}</span> : null}
        <span className="pill">{search.tool}</span>
        {search.repo ? <span className="pill">{search.repo}</span> : null}
      </div>
      <p className="small muted">
        {dayLabel(search.at)} · {search.knowledge_base}
        {search.kept.length > 0 ? ` · ${search.kept.length} kept` : ""}
      </p>
      {search.results.length > 0 ? (
        <ol className="agent-search__results">
          {search.results.map((result) => {
            const href = safeHref(result.url);
            return (
              <li key={result.url}>
                {href ? (
                  <a href={href} target="_blank" rel="noopener noreferrer">
                    {result.title || result.url}
                  </a>
                ) : (
                  <span>{result.title || result.url}</span>
                )}
                {result.kept ? <span className="pill">Kept</span> : null}
              </li>
            );
          })}
        </ol>
      ) : null}
      <div className="agent-search__actions">
        <Button size="small" variant="ghost" pending={pending} onClick={onDelete}>
          Delete
        </Button>
      </div>
    </li>
  );
}
