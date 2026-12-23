import { isReadOnlySource } from "../sources/composed";
import type { BrowseFolder, SourceRecord } from "../api/types";
import { Button } from "../components/form";
import { colorForNode } from "../graph/graphStyles";
import { useSession } from "../state/session";
import { scopeSentence, selectedSources, sourceCheck } from "../state/sourceScope";
import { SourceCard } from "./SourceCard";

export interface SourceListing {
  sources: SourceRecord[];
  waiting: boolean;
  error: string | null;
  readOnly: boolean;
  onAdd: () => void;
}

export function SourceLevel({
  listing: { sources, waiting, error, readOnly },
  folders,
  counted,
  needle,
  onOpen,
}: {
  listing: SourceListing;
  folders: BrowseFolder[];
  counted: boolean;
  needle: string;
  onOpen: (source: string) => void;
}) {
  const { state, dispatch } = useSession();
  const type = state.sourceTypeFilter;
  const bySource = new Map(folders.map((folder) => [folder.source, folder]));
  const types = Array.from(new Set(sources.map((source) => source.type).filter(Boolean))).sort();
  const shown = sources.filter(
    (source) =>
      (!type || source.type === type) &&
      (!needle ||
        [source.name, source.type, source.path, ...(source.uploaded_archives ?? [])].some((text) =>
          (text ?? "").toLowerCase().includes(needle),
        )),
  );
  const documents = shown.reduce((total, source) => total + (bySource.get(source.name)?.documents ?? 0), 0);
  const names = shown.map((source) => source.name);
  const chosen = selectedSources(state);
  const everyShown = names.length > 0 && !state.pathScope && names.every((name) => chosen.includes(name));
  const scoped = chosen.length > 0 || state.pathScope !== null || type !== null;
  const narrowed = shown.length < sources.length;

  return (
    <>
      {types.length > 1 ? (
        <div className="source-types" role="group" aria-label="Filter sources by type">
          <Button variant="plain"
            className={`chip${type === null ? " chip--active" : ""}`}
            aria-pressed={type === null}
            onClick={() => dispatch({ type: "filter-source-type", sourceType: null })}
            title="Every kind of source"
          >
            all types
          </Button>
          {types.map((name) => (
            <Button variant="plain"
              key={name}
              className={`chip${type === name ? " chip--active" : ""}`}
              aria-pressed={type === name}
              onClick={() => dispatch({ type: "filter-source-type", sourceType: type === name ? null : name })}
              title={`Ask only what came from ${name} sources`}
            >
              {name}
            </Button>
          ))}
        </div>
      ) : null}
      <div className="source-list">
        <div className={`source-item source-all${scoped ? "" : " active"}`} role="group" aria-label="What is asked">
          <div className="source-item__top">
            <span className="source-dot" style={{ background: colorForNode("knowledge_base") }} />
            <span className="source-item__name">All sources</span>
            <span className="source-item__count">
              {error ? "" : waiting ? "…" : type ? `${sources.filter((s) => s.type === type).length} ${type}` : `${sources.length} indexed`}
              {counted ? ` · ${documents.toLocaleString()} docs` : ""}
            </span>
          </div>
          <span className={`source-item__meta${error ? " error" : ""}`} role="status">
            {error ?? (waiting ? "waiting for the knowledge base…" : scopeSentence(state, sources.length, type))}
          </span>
          <div className="source-item__actions">
            <Button variant="ghost" size="small"
              disabled={!names.length || everyShown}
              onClick={() =>
                dispatch({
                  type: "select-sources",
                  sources: narrowed && !state.pathScope ? [...chosen, ...names] : names,
                })
              }
              title={narrowed ? "Ask every source the filter shows, beside those already ticked" : "Tick every source"}
            >
              {narrowed ? `Select ${names.length} shown` : "Select all"}
            </Button>
            <Button variant="ghost" size="small"
              disabled={!scoped}
              onClick={() => dispatch({ type: "clear-scope" })}
              title="Ask every source again"
            >
              Clear
            </Button>
          </div>
        </div>
        {shown.map((source) => (
          <SourceCard
            key={source.id ?? source.name}
            source={source}
            metrics={bySource.get(source.name)}
            counted={counted}
            shownDocuments={documents}
            check={sourceCheck(state, source.name)}
            readOnly={isReadOnlySource(readOnly, source)}
            onToggle={() => dispatch({ type: "toggle-source", source: source.name })}
            onOpen={() => onOpen(source.name)}
          />
        ))}
        {!shown.length && !waiting && !error ? (
          <p className="muted small browser__state">
            {sources.length ? "Nothing here matches the filter." : "No sources yet."}
          </p>
        ) : null}
      </div>
    </>
  );
}
