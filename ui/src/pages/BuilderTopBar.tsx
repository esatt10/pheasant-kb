import { useEffect, useRef, useState } from "react";
import { request } from "../api/client";
import type { Member } from "./builderTree";
import {
  compositionAskPayload,
  conceptSearchForScope,
  groupSources,
  type TopBarAskScope,
} from "./builderTopBarModel";

type Scope = TopBarAskScope;
type EvidenceSpan = {
  chunk_id?: string;
  locator?: { kind?: string; start?: number; end?: number };
  excerpt?: string;
  span_digest?: string;
};
type Question = { id: string; question: string; minimal_answer?: string };
type CompanionMatch = Question & {
  origin: string;
  artifact_id: string;
  source: string;
  path: string;
  revision?: number;
  source_digest?: string;
  evidence?: EvidenceSpan[];
};
type Citation = {
  index: number;
  origin: string;
  artifact_id: string;
  chunk_id: string;
  source: string;
  path: string;
  sha256?: string;
  snippet: string;
};
type AnswerData = {
  composition_id: string | null;
  revision: number | null;
  question: string;
  answer: string;
  answer_mode: string;
  citations: Citation[];
  companion_matches?: CompanionMatch[];
  coverage?: { backend?: string; reduced?: boolean; vector?: string };
  limitations?: string[];
  run_id: string | null;
};
type ReceiptData = {
  run_id: string;
  kind: string;
  composition_id: string;
  revision: number;
  occurrences: {
    origin: string;
    document_id: string;
    source: string;
    path: string;
    stages: string[];
    permitted_paths: { source: string; path: string }[];
  }[];
};
type FileHit = Member & { snippet?: string; text?: string };
type SearchData = {
  questions: Question[];
  files: FileHit[];
  sources: ReturnType<typeof groupSources>;
};
type AskScope = "selection" | "draft";
export type ExternalAskRequest = {
  nonce: number;
  question: string;
  scope: AskScope;
  explicitScope?: Scope;
  label?: string;
  fileCount?: number;
};

type Props = {
  draft: { scope: Scope; files: Member[]; label: string };
  selection: { scope: Scope; files: Member[]; label: string } | null;
  query: string;
  onQueryChange: (query: string) => void;
  onInspect: (file: Member) => void;
  onConnect: (files: Member[]) => void;
  onGroupByConcept: (question: string, scope: AskScope) => void;
  askRequest?: ExternalAskRequest | null;
  mutable: boolean;
};

/** Find and Ask are scoped strictly to the exact files behind the selected node or draft. */
export function BuilderTopBar({
  draft,
  selection,
  query,
  onQueryChange,
  onInspect,
  onConnect,
  onGroupByConcept,
  askRequest,
  mutable,
}: Props) {
  const [choice, setChoice] = useState<AskScope>(selection ? "selection" : "draft");
  const [busy, setBusy] = useState<"" | "find" | "ask">("");
  const [error, setError] = useState("");
  const [results, setResults] = useState<SearchData | null>(null);
  const [answer, setAnswer] = useState<{ data: AnswerData; label: string } | null>(null);
  const [receipt, setReceipt] = useState<ReceiptData | null>(null);
  const [receiptBusy, setReceiptBusy] = useState(false);
  const [receiptError, setReceiptError] = useState("");
  const controllerRef = useRef<AbortController | null>(null);
  const receiptControllerRef = useRef<AbortController | null>(null);
  const handledNonceRef = useRef<number | null>(null);
  const skipNextResetRef = useRef(false);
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
  const canAsk = Boolean(
    compositionAskPayload(query, active.scope, members.length),
  );
  const scopeLabel = active.label || (scopedChoice === "selection" ? "Selected node" : "Draft");

  useEffect(() => {
    if (!selection && choice === "selection") setChoice("draft");
  }, [selection, choice]);

  useEffect(() => {
    if (skipNextResetRef.current) {
      skipNextResetRef.current = false;
      return;
    }
    controllerRef.current?.abort();
    controllerRef.current = null;
    receiptControllerRef.current?.abort();
    receiptControllerRef.current = null;
    setBusy("");
    setError("");
    setResults(null);
    setAnswer(null);
    setReceipt(null);
    setReceiptError("");
    setReceiptBusy(false);
  }, [activeKey]);

  useEffect(
    () => () => {
      controllerRef.current?.abort();
      receiptControllerRef.current?.abort();
    },
    [],
  );

  function abortCurrent() {
    controllerRef.current?.abort();
    controllerRef.current = null;
    setBusy("");
  }

  function dismissAnswer() {
    receiptControllerRef.current?.abort();
    receiptControllerRef.current = null;
    setAnswer(null);
    setReceipt(null);
    setReceiptError("");
    setReceiptBusy(false);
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
    dismissAnswer();
    const controller = new AbortController();
    controllerRef.current = controller;
    const requestKey = activeKey;
    const current = () =>
      controllerRef.current === controller &&
      !controller.signal.aborted &&
      activeKeyRef.current === requestKey;

    setBusy("find");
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

      const files = (filePage.results || [])
        .map((raw) => ({
          origin: String(raw.origin ?? ""),
          id: String(raw.id ?? ""),
          source: String(raw.source ?? ""),
          path: String(raw.path ?? ""),
          ...(raw.snippet ? { snippet: String(raw.snippet) } : {}),
          ...(raw.text ? { text: String(raw.text) } : {}),
        }))
        .filter((file) => file.origin && file.id && file.source && file.path);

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
        if (!controller.signal.aborted) setBusy("");
      }
    }
  }

  async function runAsk(
    questionText: string,
    override?: { scope: Scope; label: string; fileCount: number },
  ) {
    const targetScope = override?.scope ?? active.scope;
    const targetLabel = override?.label ?? scopeLabel;
    const targetCount = override?.fileCount ?? members.length;
    const body = compositionAskPayload(questionText, targetScope, targetCount, 4);
    if (!body) return;

    abortCurrent();
    dismissAnswer();
    const controller = new AbortController();
    controllerRef.current = controller;
    const requestKey = activeKey;
    const current = () =>
      controllerRef.current === controller &&
      !controller.signal.aborted &&
      (Boolean(override) || activeKeyRef.current === requestKey);

    setBusy("ask");
    setError("");
    setResults(null);
    try {
      const data = await request<AnswerData>("/compositions/ask", {
        method: "POST",
        signal: controller.signal,
        headers: { "x-pheasant-knowledge-base": "" },
        body: JSON.stringify(body),
      });
      if (!current()) return;
      setAnswer({ data, label: targetLabel });
    } catch (e) {
      if (current()) {
        setError(e instanceof Error ? e.message : "Ask failed in this scope.");
        setAnswer(null);
      }
    } finally {
      if (controllerRef.current === controller) {
        controllerRef.current = null;
        if (!controller.signal.aborted) setBusy("");
      }
    }
  }

  useEffect(() => {
    if (!askRequest || handledNonceRef.current === askRequest.nonce) return;
    handledNonceRef.current = askRequest.nonce;
    if (askRequest.scope !== choice && (askRequest.scope === "draft" || selection)) {
      skipNextResetRef.current = true;
      setChoice(askRequest.scope);
    }
    onQueryChange(askRequest.question);
    const override = askRequest.explicitScope
      ? {
          scope: askRequest.explicitScope,
          label: askRequest.label || "Selected file",
          fileCount: askRequest.fileCount ?? 1,
        }
      : undefined;
    void runAsk(askRequest.question, override);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [askRequest?.nonce]);

  async function loadReceipt(runId: string) {
    if (receipt?.run_id === runId || receiptBusy) return;
    receiptControllerRef.current?.abort();
    const controller = new AbortController();
    receiptControllerRef.current = controller;
    setReceiptBusy(true);
    setReceiptError("");
    try {
      const data = await request<ReceiptData>(
        `/composition-evidence/${encodeURIComponent(runId)}`,
        {
          signal: controller.signal,
          headers: { "x-pheasant-knowledge-base": "" },
        },
      );
      if (!controller.signal.aborted) setReceipt(data);
    } catch (e) {
      if (!controller.signal.aborted) {
        setReceiptError(e instanceof Error ? e.message : "Receipt is unavailable.");
      }
    } finally {
      if (receiptControllerRef.current === controller) {
        receiptControllerRef.current = null;
        if (!controller.signal.aborted) setReceiptBusy(false);
      }
    }
  }

  function changeScope(next: AskScope) {
    abortCurrent();
    dismissAnswer();
    setChoice(next);
    setError("");
    setResults(null);
  }

  const companionMatches = answer?.data.companion_matches ?? [];
  const citations = answer?.data.citations ?? [];

  return (
    <div
      className="builder-topbar"
      role="search"
      aria-label="Find or ask within this Builder scope"
      style={{ display: "grid", flex: "1 1 auto", order: 0, minWidth: 0 }}
      onKeyDown={(event) => {
        if (event.key === "Escape" && (answer || results)) {
          event.stopPropagation();
          dismissAnswer();
          setResults(null);
        }
      }}
    >
      <form
        className="builder-topbar__row"
        onSubmit={(event) => {
          event.preventDefault();
          void find();
        }}
      >
        <label className="builder-topbar__query" title={scopeLabel}>
          <input
            type="search"
            aria-label="Find questions, files, or sources in this scope"
            style={{ minWidth: 0, width: "100%" }}
            value={query}
            onChange={(event) => updateQuery(event.target.value)}
            placeholder="Find or ask in this scope…"
          />
        </label>
        <div className="builder-topbar__scope">
          <select
            aria-label={`Search scope: ${scopeLabel}`}
            title={scopeLabel}
            value={scopedChoice}
            onChange={(event) =>
              changeScope(event.target.value === "selection" ? "selection" : "draft")
            }
          >
            <option value="selection" disabled={!selection?.files.length}>
              Selection
            </option>
            <option value="draft">Draft</option>
          </select>
        </div>
        <button type="submit" className="btn builder-topbar__find" disabled={!canFind || !!busy}>
          {busy === "find" ? "Finding…" : "Find"}
        </button>
        <button
          type="button"
          className="btn builder-topbar__ask"
          disabled={!canAsk || !!busy}
          title={`Answer using verified evidence in ${scopeLabel}.`}
          onClick={() => void runAsk(query)}
        >
          {busy === "ask" ? "Asking…" : "Ask"}
        </button>
      </form>
      {error && <p role="alert">{error}</p>}
      {answer && (
        <div className="builder-topbar__answer" role="region" aria-label={`Answer from ${answer.label}`}>
          <div className="builder-topbar__answer-head">
            <div>
              <span className="builder-scope-chip">
                Answered from {answer.label}
                {answer.data.revision != null ? ` · rev ${answer.data.revision}` : ""}
              </span>
              {answer.data.coverage?.backend && (
                <small className="muted">
                  {" "}
                  · {answer.data.coverage.backend === "lexical_tsvector+vector_exact" ? "Lexical + vector" : "Indexed lexical"}
                  {answer.data.answer_mode ? ` · ${answer.data.answer_mode}` : ""}
                </small>
              )}
            </div>
            <div className="builder-topbar__actions">
              {mutable && (
                <button
                  type="button"
                  className="btn"
                  onClick={() => onGroupByConcept(answer.data.question, scopedChoice)}
                >
                  Group matching files…
                </button>
              )}
              <button type="button" className="btn" onClick={dismissAnswer}>
                Dismiss
              </button>
            </div>
          </div>
          <h3>{answer.data.question}</h3>
          {companionMatches.length > 0 && (
            <section className="builder-topbar__companions" aria-label="Verified question matches">
              <h4>Direct question matches ({companionMatches.length})</h4>
              {companionMatches.map((match) => (
                <article className="builder-topbar__companion" key={match.id}>
                  <strong>{match.question}</strong>
                  {match.minimal_answer && <p>{match.minimal_answer}</p>}
                  <small>
                    {match.origin} · {match.source} / {match.path}
                    {match.revision != null ? ` · rev ${match.revision}` : ""}
                  </small>
                  {match.evidence?.slice(0, 1).map((span, idx) => (
                    <div key={span.chunk_id || idx}>
                      {span.excerpt && <blockquote>{span.excerpt}</blockquote>}
                      <small>
                        {span.locator?.kind === "text_span"
                          ? `Text · bytes ${span.locator.start}–${span.locator.end}`
                          : span.chunk_id || "Verified passage"}
                      </small>
                    </div>
                  ))}
                  <div className="builder-topbar__actions">
                    <button
                      type="button"
                      className="btn"
                      onClick={() =>
                        onInspect({
                          origin: match.origin,
                          id: match.artifact_id,
                          source: match.source,
                          path: match.path,
                        })
                      }
                    >
                      Inspect evidence file
                    </button>
                  </div>
                </article>
              ))}
            </section>
          )}
          <section className="builder-topbar__citations" aria-label="Indexed citations">
            <h4>Source passages ({citations.length})</h4>
            {citations.length ? (
              citations.map((citation) => (
                <article className="builder-topbar__result" key={`${citation.chunk_id}:${citation.index}`}>
                  <strong>
                    [{citation.index}] {citation.path}
                  </strong>
                  <small>
                    {citation.origin} · {citation.source}
                  </small>
                  <p>{citation.snippet}</p>
                  <div className="builder-topbar__actions">
                    <button
                      type="button"
                      className="btn"
                      onClick={() =>
                        onInspect({
                          origin: citation.origin,
                          id: citation.artifact_id,
                          source: citation.source,
                          path: citation.path,
                        })
                      }
                    >
                      Inspect file
                    </button>
                    {mutable && (
                      <button
                        type="button"
                        className="btn"
                        onClick={() =>
                          onConnect([
                            {
                              origin: citation.origin,
                              id: citation.artifact_id,
                              source: citation.source,
                              path: citation.path,
                            },
                          ])
                        }
                      >
                        Connect to draft
                      </button>
                    )}
                  </div>
                </article>
              ))
            ) : (
              <p>
                {companionMatches.length
                  ? "No additional lexical passages matched the full phrasing."
                  : "No eligible indexed passages matched this question in this scope."}
              </p>
            )}
          </section>
          {answer.data.run_id && (
            <details
              className="builder-topbar__receipt"
              onToggle={(event) => {
                if ((event.currentTarget as HTMLDetailsElement).open && answer.data.run_id) {
                  void loadReceipt(answer.data.run_id);
                }
              }}
            >
              <summary>View receipt ({answer.data.run_id.slice(0, 12)})</summary>
              {receiptBusy && <p role="status">Loading receipt…</p>}
              {receiptError && <p role="alert">{receiptError}</p>}
              {receipt && (
                <div>
                  <small>
                    {receipt.kind} · {receipt.composition_id} · revision {receipt.revision}
                  </small>
                  {receipt.occurrences.map((item, idx) => (
                    <div key={`${item.document_id}:${idx}`}>
                      <strong>
                        {item.origin} · {item.source} / {item.path}
                      </strong>
                      <small> ({item.stages.join(", ")})</small>
                    </div>
                  ))}
                </div>
              )}
            </details>
          )}
          {answer.data.limitations?.length ? (
            <small className="muted builder-topbar__limitations">
              {answer.data.limitations.join(" ")}
            </small>
          ) : null}
        </div>
      )}
      {results && (
        <div className="builder-topbar__results">
          <section>
            <h3>Questions ({results.questions.length})</h3>
            {results.questions.length ? (
              results.questions.map((question) => (
                <div className="builder-topbar__result" key={question.id}>
                  <strong>{question.question}</strong>
                  {question.minimal_answer && <small>{question.minimal_answer}</small>}
                  <div className="builder-topbar__actions">
                    <button
                      type="button"
                      className="btn"
                      onClick={() => {
                        onQueryChange(question.question);
                        void runAsk(question.question);
                      }}
                    >
                      Ask
                    </button>
                    <button
                      type="button"
                      className="btn"
                      onClick={() => updateQuery(question.question)}
                    >
                      Use text
                    </button>
                  </div>
                </div>
              ))
            ) : (
              <p>No matching questions in this scope.</p>
            )}
          </section>
          <section>
            <h3>Files ({results.files.length})</h3>
            {results.files.length ? (
              results.files.map((file) => (
                <button
                  type="button"
                  className="builder-topbar__result"
                  key={file.origin + file.id + file.source + file.path}
                  onClick={() => onInspect(file)}
                >
                  <strong>{file.path}</strong>
                  <small>
                    {file.origin} · {file.source} {file.snippet || file.text || ""}
                  </small>
                </button>
              ))
            ) : (
              <p>No matching files in this scope.</p>
            )}
          </section>
          <section>
            <h3>Sources ({results.sources.length})</h3>
            {results.sources.length ? (
              results.sources.map((source) => (
                <div className="builder-topbar__source" key={source.origin + source.source}>
                  <strong>{source.source}</strong>
                  <small>
                    {source.origin} · {source.count} matching file(s)
                  </small>
                  <button
                    type="button"
                    className="btn"
                    onClick={() => source.files[0] && onInspect(source.files[0])}
                  >
                    Inspect a matching file
                  </button>
                </div>
              ))
            ) : (
              <p>No matching sources in this scope.</p>
            )}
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
            {mutable && (
              <button
                type="button"
                className="btn"
                onClick={() => onGroupByConcept(query.trim(), scopedChoice)}
              >
                Group matching files…
              </button>
            )}
            <small>Find searches this scope. Ask returns verified passages and companion answers.</small>
          </section>
        </div>
      )}
    </div>
  );
}
