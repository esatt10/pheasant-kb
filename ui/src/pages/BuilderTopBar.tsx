import { useEffect, useRef, useState } from "react";
import { request } from "../api/client";
import type { Member } from "./builderTree";
import { conceptSearchForScope, groupSources } from "./builderTopBarModel";

type Scope = { expression?: Record<string, unknown>; composition_id?: string };
type Question = { id: string; question: string; minimal_answer?: string };
type FileHit = Member & { snippet?: string; text?: string };
type SearchData = {
  questions: Question[];
  files: FileHit[];
  sources: ReturnType<typeof groupSources>;
};
type AskScope = "selection" | "draft";

type Props = {
  draft: { scope: Scope; files: Member[]; label: string };
  selection: { scope: Scope; files: Member[]; label: string } | null;
  query: string;
  onQueryChange: (query: string) => void;
  onInspect: (file: Member) => void;
  onConnect: (files: Member[]) => void;
  onAsk: (question: string, scope: AskScope) => void;
  mutable: boolean;
};

/** Find is scoped to the exact files behind the selected node or draft. */
export function BuilderTopBar({
  draft,
  selection,
  query,
  onQueryChange,
  onInspect,
  onConnect,
  onAsk,
  mutable,
}: Props) {
  const [choice, setChoice] = useState<AskScope>(selection ? "selection" : "draft");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [results, setResults] = useState<SearchData | null>(null);
  const controllerRef = useRef<AbortController | null>(null);
  const active = choice === "selection" && selection ? selection : draft;
  const members = active.files;
  const activeKey = JSON.stringify([
    choice,
    active.scope,
    members.map(({ origin, id, source, path }) => [origin, id, source, path]),
  ]);
  const activeKeyRef = useRef(activeKey);
  activeKeyRef.current = activeKey;
  const scopedChoice = choice === "selection" && selection ? choice : "draft";
  const canFind = Boolean(query.trim() && members.length);
  const scopeLabel = active.label || (scopedChoice === "selection" ? "Selected node" : "Draft");

  useEffect(() => {
    if (!selection && choice === "selection") setChoice("draft");
  }, [selection, choice]);

  useEffect(() => {
    controllerRef.current?.abort();
    controllerRef.current = null;
    setBusy(false);
    setError("");
    setResults(null);
  }, [activeKey]);

  useEffect(() => () => controllerRef.current?.abort(), []);

  function abortCurrent() {
    controllerRef.current?.abort();
    controllerRef.current = null;
    setBusy(false);
  }

  function updateQuery(next: string) {
    abortCurrent();
    onQueryChange(next);
    setError("");
    setResults(null);
  }

  async function find() {
    if (!canFind || busy) return;
    const body = conceptSearchForScope(query, members);
    if (!body) return;

    abortCurrent();
    const controller = new AbortController();
    controllerRef.current = controller;
    const requestKey = activeKey;
    const current = () =>
      controllerRef.current === controller &&
      !controller.signal.aborted &&
      activeKeyRef.current === requestKey;

    setBusy(true);
    setError("");
    setResults(null);
    try {
      const [questionPage, filePage] = await Promise.all([
        request<{ questions: Question[] }>("/builder/questions", {
          method: "POST",
          signal: controller.signal,
          headers: { "x-pheasant-knowledge-base": "" },
          body: JSON.stringify({ ...active.scope, query: query.trim(), limit: 8 }),
        }),
        request<{ results: FileHit[] }>("/builder/concepts", {
          method: "POST",
          signal: controller.signal,
          headers: { "x-pheasant-knowledge-base": "" },
          body: JSON.stringify(body),
        }),
      ]);
      if (!current()) return;

      const files = (filePage.results || []).map((raw) => ({
        origin: String(raw.origin ?? ""),
        id: String(raw.id ?? ""),
        source: String(raw.source ?? ""),
        path: String(raw.path ?? ""),
        ...(raw.snippet ? { snippet: String(raw.snippet) } : {}),
        ...(raw.text ? { text: String(raw.text) } : {}),
      })).filter((file) => file.origin && file.id && file.source && file.path);

      setResults({
        questions: questionPage.questions || [],
        files,
        sources: groupSources(files),
      });
    } catch (e) {
      if (current()) {
        setError(e instanceof Error ? e.message : "Find failed in this scope.");
        setResults(null);
      }
    } finally {
      if (controllerRef.current === controller) {
        controllerRef.current = null;
        if (!controller.signal.aborted) setBusy(false);
      }
    }
  }

  function changeScope(next: AskScope) {
    abortCurrent();
    setChoice(next);
    setError("");
    setResults(null);
  }

  return (
    <div
      className="builder-topbar"
      role="search"
      aria-label="Find or ask within this Builder scope"
      style={{ display: "grid", flex: "1 1 auto", order: 0, minWidth: 0 }}
    >
      <form className="builder-topbar__row" onSubmit={(event) => { event.preventDefault(); void find(); }}>
        <label className="builder-topbar__query" title={scopeLabel} style={{ flex: "1 1 110px", minWidth: 100 }}>
          <input
            type="search"
            aria-label="Find questions, files, or sources in this scope"
            style={{ minWidth: 0, width: "100%" }}
            value={query}
            onChange={(event) => updateQuery(event.target.value)}
            placeholder="Questions, files, or sources"
          />
        </label>
        <div className="builder-topbar__scope">
          <select
            aria-label={`Search scope: ${scopeLabel}`}
            title={scopeLabel}
            value={scopedChoice}
            onChange={(event) => changeScope(event.target.value === "selection" ? "selection" : "draft")}
          >
            <option value="selection" disabled={!selection?.files.length}>Selection</option>
            <option value="draft">Draft</option>
          </select>
        </div>
        <button type="submit" className="btn builder-topbar__find" disabled={!canFind || busy}>
          {busy ? "Finding…" : "Find"}
        </button>
        <button
          type="button"
          className="btn builder-topbar__ask"
          disabled={!canFind || busy}
          title={`Prefill an editable question for ${scopeLabel}.`}
          onClick={() => onAsk(query.trim(), scopedChoice)}
        >
          Ask
        </button>
      </form>
      {error && <p role="alert">{error}</p>}
      {results && (
        <div className="builder-topbar__results">
          <section>
            <h3>Questions ({results.questions.length})</h3>
            {results.questions.length ? results.questions.map((question) => (
              <button
                type="button"
                className="builder-topbar__result"
                key={question.id}
                onClick={() => updateQuery(question.question)}
              >
                <strong>{question.question}</strong>
                {question.minimal_answer && <small>{question.minimal_answer}</small>}
              </button>
            )) : <p>No matching questions in this scope.</p>}
          </section>
          <section>
            <h3>Files ({results.files.length})</h3>
            {results.files.length ? results.files.map((file) => (
              <button
                type="button"
                className="builder-topbar__result"
                key={file.origin + file.id + file.source + file.path}
                onClick={() => onInspect(file)}
              >
                <strong>{file.path}</strong>
                <small>{file.origin} · {file.source} {file.snippet || file.text || ""}</small>
              </button>
            )) : <p>No matching files in this scope.</p>}
          </section>
          <section>
            <h3>Sources ({results.sources.length})</h3>
            {results.sources.length ? results.sources.map((source) => (
              <div className="builder-topbar__source" key={source.origin + source.source}>
                <strong>{source.source}</strong>
                <small>{source.origin} · {source.count} matching file(s)</small>
                <button type="button" className="btn" onClick={() => source.files[0] && onInspect(source.files[0])}>
                  Inspect a matching file
                </button>
              </div>
            )) : <p>No matching sources in this scope.</p>}
          </section>
          <section>
            <h3>Actions</h3>
            <button
              type="button"
              className="btn"
              disabled={!mutable || !results.files.length}
              onClick={() => onConnect(results.files)}
            >
              Connect {results.files.length} matching file(s) to draft
            </button>
            <small>Find reads this scope. Ask opens an editable scoped question.</small>
          </section>
        </div>
      )}
    </div>
  );
}
