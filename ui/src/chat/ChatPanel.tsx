import { Button, Checkbox, Select, TextArea } from "../components/form";
import { trackWrite } from "../state/receipts";
import { recordUI } from "../telemetry";
import { sourceLabel } from "../util/sourceLabel";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, collectAnswer, getActiveKnowledgeBase, onKnowledgeBaseChanged } from "../api/client";
import { knowledgeBases } from "../api/knowledgeBases";
import type {
  AnswerDepth,
  AssistantStatus,
  ChatAnswer,
  Citation,
  VisualResponse,
  WorkflowStep,
} from "../api/types";
import { useArchiveRefresh } from "../browser/archive";
import { browsedFrom, excludedInScope, historyFor, useSession } from "../state/session";
import { AnswerScope } from "./AnswerScope";
import { AnswerBody } from "./AnswerBody";
import { InventoryListing, listingText } from "./InventoryListing";
import {
  KeywordReference,
  insertKeyword,
  keywordMatches,
  useKeywordReference,
} from "./KeywordReference";
import { ArtifactCard } from "../artifacts/ArtifactsPanel";
import { artifactToast } from "../components/Toast";
import { McpAppFrame } from "./McpAppFrame";
import { forgetPending, newAnswerId, pendingAnswer, rememberPending } from "./pendingAnswer";
import { MicButton, useDictation } from "./MicButton";
import { AttachButton } from "./AttachButton";
import {
  AttachmentChips,
  AttachmentStatus,
  NextQuestions,
  attachFiles,
  useStarterQuestions,
  type PendingAttachment,
} from "./AskAsYouAdd";
import { ConflictCard, ReceiptPopover, ResearchPlanCard, ReuseNote } from "./AnswerExtras";
import { startUpload, useBackground } from "../state/background";
import { dictationUnsupported, spliceAtCaret } from "./dictation";
import { SourceStrip, citedFile, openable } from "./SourceStrip";
import type { OpenFile } from "../state/browserNavigation";
import { ModelRoutingSettings, routingSummary } from "./ModelRoutingSettings";
import { EntityCard, EntityChips } from "../graph/EntityCard";
import { HowAnswered, TrustLine } from "./AnswerChrome";
import { settingsLabel } from "./trustModel";
import { useLiveSources } from "../sources/LiveSources";

export type { ChatTurn } from "../state/session";

interface ChatPanelProps {
  status?: AssistantStatus;
  sessionId: string | null;
  hasContent: boolean;
  contentKnown?: boolean;
  onCitationClick: (nodeId: string | undefined) => void;
  onConnectModel: () => void;
}

const STEP_LABELS: Record<string, string> = {
  plan: "Planning the search…",
  retrieve: "Searching your sources…",
  hybrid: "Broadening the search with hybrid retrieval…",
  expand: "Following links in the graph…",
  grade: "Checking the evidence…",
  decide: "Judging the evidence…",
  replan: "Evidence was thin — searching again…",
  prune: "Setting aside passages that do not bear on it…",
  synthesize: "Writing the answer…",
  verify: "Verifying citations…",
  accept: "Checking the answer against its sources…",
  context: "Reading the question in context…",
  classify: "Reading the question…",
  inventory: "Listing from the index…",
  search: "Ranking the search hits…",
  outline: "Outlining a long answer…",
  sections: "Writing the sections…",
  visual: "Drawing the visual…",
};

const DEPTHS: { value: AnswerDepth | "auto"; label: string; title: string }[] = [
  { value: "auto", label: "Auto length", title: "Let each question decide how long its answer is" },
  { value: "short", label: "Short", title: "A direct answer" },
  { value: "medium", label: "Medium", title: "An overview in a few sections" },
  {
    value: "long",
    label: "Detailed",
    title: "Deep research: searches every aspect, then a sectioned write-up (takes minutes)",
  },
];

const SUGGESTIONS = [
  "What is this knowledge base about?",
  "Summarize the main themes across my sources.",
  "What decisions are recorded here, and why?",
  "@pheasant what's in this knowledge base?",
  "@pheasant how are my sources linked?",
];

export function ChatPanel({
  status,
  sessionId,
  hasContent,
  contentKnown = true,
  onCitationClick,
  onConnectModel,
}: ChatPanelProps) {
  const { state, dispatch } = useSession();
  const { turns, draft, sourceFilter, sourceTypeFilter, workflow, answerDepth, pathScope, browser } = state;
  const scopedSources =
    !pathScope && sourceFilter && state.alsoSources.length ? [sourceFilter, ...state.alsoSources] : null;
  const omitted = excludedInScope(state.excluded, pathScope?.source ?? sourceFilter, pathScope);
  const history = historyFor(state);
  const queryClient = useQueryClient();
  const topicTurns = state.turns.slice(state.contextFrom).filter((turn) => turn.answer);
  const saveThread = useMutation({
    mutationFn: () =>
      api.saveArtifact({
        kind: "thread",
        conversation_id: state.conversationId,
        turns: topicTurns.map((turn) => ({
          question: turn.question,
          answer: turn.answer,
          answer_id: turn.answerId,
          visual: turn.drawn?.visual?.status === "ok" ? turn.drawn.visual : undefined,
        })),
      }),
    onSuccess: (saved) => {
      queryClient.invalidateQueries({ queryKey: ["artifacts"] });
      dispatch({ type: "open-artifact", id: saved.id });
      artifactToast(saved.id, "Thread saved");
    },
  });
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const chatRef = useRef<HTMLDivElement>(null);
  const [uploadNote, setUploadNote] = useState<string | null>(null);
  const [attached, setAttached] = useState<PendingAttachment[]>([]);
  const [attaching, setAttaching] = useState(false);
  const [unionKbs, setUnionKbs] = useState<string[]>([]);
  const [unionOpen, setUnionOpen] = useState(false);
  const kbList = useQuery({
    queryKey: ["knowledge-bases"],
    queryFn: knowledgeBases.list,
    staleTime: 30_000,
    retry: false,
  });
  useEffect(() => onKnowledgeBaseChanged(() => setAttached([])), []);
  const { transfers } = useBackground();
  const uploading = attaching || transfers.some((t) => t.source === "uploads" && t.knowledgeBase === getActiveKnowledgeBase() && t.status === "uploading");
  const note = (text: string) => {
    setUploadNote(text);
    window.setTimeout(() => setUploadNote(null), 8000);
  };
  const uploadFromChat = async (files: File[]) => {
    const knowledgeBase = getActiveKnowledgeBase();
    setAttaching(true);
    try {
      const { added, rejected, tooLarge } = await attachFiles(files, knowledgeBase);
      if (knowledgeBase === getActiveKnowledgeBase()) setAttached((previous) => [
        ...previous,
        ...added.filter((a) => !previous.some((p) => p.receipt_id === a.receipt_id)),
      ]);
      const parts: string[] = [];
      if (added.length) parts.push(knowledgeBase === getActiveKnowledgeBase()
        ? `${added.length} file${added.length === 1 ? "" : "s"} ready to ask about now.`
        : `${added.length} file${added.length === 1 ? "" : "s"} added to the previous knowledge base.`);
      if (rejected.length) parts.push(`Not added: ${rejected.join("; ")}.`);
      if (tooLarge.length) {
        const started = startUpload(tooLarge, "uploads", knowledgeBase);
        parts.push(
          started
            ? `${tooLarge.length} large file${tooLarge.length === 1 ? "" : "s"} added to uploads; searchable once indexed (see the jobs tray).`
            : "Those large files are already uploading.",
        );
      }
      note(parts.join(" "));
    } catch (failure) {
      note(`Could not add the files: ${(failure as Error).message}`);
    } finally {
      setAttaching(false);
    }
  };
  const reference = useKeywordReference();
  const keywords = status?.keywords ?? [];
  const turnRefs = useRef(new Map<string, HTMLDivElement>());
  const [progress, setProgress] = useState<WorkflowStep[]>([]);
  const [answerPreview, setAnswerPreview] = useState("");
  const [useArtifacts, setUseArtifacts] = useState(true);
  const [useLive, setUseLive] = useState(true);
  const liveSources = useLiveSources();
  const hasLive = Boolean(liveSources.data?.enabled && liveSources.data.sources.length);
  const [webMode, setWebMode] = useState<"auto" | "fallback" | "always" | "agentic" | "off">("auto");
  const [optionsOpen, setOptionsOpen] = useState(false);
  const settingsAnchor = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!optionsOpen) return;
    const onKey = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") setOptionsOpen(false);
    };
    const onPointer = (event: PointerEvent) => {
      if (settingsAnchor.current && !settingsAnchor.current.contains(event.target as Node)) {
        setOptionsOpen(false);
      }
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onPointer);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onPointer);
    };
  }, [optionsOpen]);
  const [decisionModel, setDecisionModel] = useState<string | null>(null);
  const catalog = useQuery({ queryKey: ["models"], queryFn: api.models, staleTime: 60_000 });
  const pickable = catalog.data?.selectable ? catalog.data : undefined;
  const routingPolicy = state.modelRouting ?? pickable?.routing.settings;
  const routingReady = !routingPolicy || (routingPolicy.criteria.trim().length > 0 && (
    routingPolicy.mode !== "custom" || routingPolicy.models.length > 0
  ));
  const settingsText = settingsLabel({
    depth: answerDepth ?? null,
    sources: (scopedSources ?? (sourceFilter ? [sourceFilter] : [])).map((name) => sourceLabel(name)),
    path: pathScope?.path ?? null,
    web: webMode,
    model: routingPolicy && pickable ? routingSummary(routingPolicy, pickable) : null,
  });
  const refreshArchive = useArchiveRefresh();

  const voice = useQuery({
    queryKey: ["assistant-voice", sessionId],
    queryFn: () => api.voiceStatus(sessionId),
    staleTime: 60_000,
  });
  const draftRef = useRef(draft);
  draftRef.current = draft;
  const caretRef = useRef<number | null>(null);
  const writeDictated = (text: string, separate: boolean) => {
    const el = textareaRef.current;
    const value = draftRef.current;
    const start = caretRef.current ?? el?.selectionStart ?? value.length;
    const end = caretRef.current ?? el?.selectionEnd ?? value.length;
    const next = spliceAtCaret(value, start, end, text, separate);
    draftRef.current = next.value;
    caretRef.current = next.caret;
    dispatch({ type: "set-draft", text: next.value });
  };
  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!el || caretRef.current === null) return;
    el.setSelectionRange(caretRef.current, caretRef.current);
    caretRef.current = null;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  }, [draft]);
  const dictation = useDictation({
    sessionId,
    maxSeconds: voice.data?.max_seconds ?? 60,
    onText: writeDictated,
    onLive: () => textareaRef.current?.focus(),
  });
  const micUnavailable = voice.data
    ? voice.data.available
      ? dictationUnsupported()
      : voice.data.reason || "not configured on the server"
    : "checking…";

  const askAbortRef = useRef<AbortController | null>(null);
  const askEpochRef = useRef(0);
  const stopAsk = () => {
    askEpochRef.current += 1;
    askAbortRef.current?.abort();
    askAbortRef.current = null;
    setProgress([]);
    setAnswerPreview("");
    const latest = state.turns[state.turns.length - 1];
    if (latest && !latest.answer && !latest.error) {
      forgetPending(latest.id);
      dispatch({ type: "ask-failed", id: latest.id, error: "Stopped." });
    }
  };
  const ask = useMutation({
    mutationFn: ({
      id,
      question,
      answerId,
      resume = false,
      attachments,
    }: {
      id: string;
      question: string;
      answerId: string;
      resume?: boolean;
      attachments?: string[];
    }) => {
      askAbortRef.current?.abort();
      const controller = new AbortController();
      askAbortRef.current = controller;
      const epoch = ++askEpochRef.current;
      setProgress([]);
      setAnswerPreview("");
      const onAnswer = (answer: ChatAnswer) => {
        if (askEpochRef.current !== epoch) return;
        setProgress([]);
        setAnswerPreview("");
        dispatch({ type: "answered", id, answer });
      };
      const onStep = (step: WorkflowStep) => {
        if (askEpochRef.current !== epoch) return;
        setProgress((prev) => [...prev, step]);
      };
      if (resume) return collectAnswer(answerId, { onStep, onAnswer, signal: controller.signal });
      return api.chatStream(
        {
          question,
          answer_id: answerId,
          session_id: sessionId,
          attachments: attachments?.length ? attachments : null,
          source_name: scopedSources ? null : (pathScope?.source ?? sourceFilter),
          source_names: unionKbs.length ? null : scopedSources,
          knowledge_bases: unionKbs.length ? [...unionKbs] : null,
          composition_v1: unionKbs.length > 0 ? true : undefined,
          path_prefix: pathScope?.path ?? null,
          exclude_documents: omitted.length ? omitted : null,
          current_document: browser.open && browser.file ? `${browser.file.source}/${browser.file.path}` : null,
          current_directory:
            browser.open && browser.source ? (browser.path ? `${browser.source}/${browser.path}` : browser.source) : null,
          source_types: sourceTypeFilter ? [sourceTypeFilter] : null,
          workflow,
          artifact_policy: null,
          conversation_id: state.conversationId,
          artifacts: useArtifacts ? null : "exclude",
          live: hasLive && !useLive ? "exclude" : null,
          web: webMode === "auto" ? null : webMode,
          history,
          depth: answerDepth,
          model_routing: state.modelRouting,
          decision_model: decisionModel,
        },
        onStep,
        controller.signal,
        onAnswer,
        (delta) => {
          if (askEpochRef.current === epoch) setAnswerPreview((previous) => previous + delta);
        },
      );
    },
    onSuccess: (answer, { id }) => {
      if (askAbortRef.current === null) return;
      askAbortRef.current = null;
      forgetPending(id);
      setProgress([]);
      setAnswerPreview("");
      dispatch({ type: "answered", id, answer });
      if (answer.archive) refreshArchive();
    },
    onError: (error: Error, { id }) => {
      if (error.name === "AbortError" || askAbortRef.current === null) return;
      askAbortRef.current = null;
      forgetPending(id);
      setProgress([]);
      setAnswerPreview("");
      dispatch({ type: "ask-failed", id, error: error.message });
    },
  });

  const resumed = useRef(false);
  useEffect(() => {
    if (resumed.current) return;
    resumed.current = true;
    const pending = pendingAnswer();
    if (!pending || turns.some((turn) => turn.id === pending.id)) return;
    dispatch({ type: "ask", id: pending.id, question: pending.question, answerId: pending.answerId });
    ask.mutate({ ...pending, resume: true });
  }, []);

  useEffect(() => {
    const latest = turns[turns.length - 1];
    if (!latest) return;
    turnRefs.current.get(latest.id)?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [turns, ask.isPending]);

  const submit = (text: string) => {
    const question = text.trim();
    if (!question || ask.isPending || !routingReady) return;
    recordUI("ask", window.location.pathname);
    if (/^@(taxonomy|browse|folders)$/i.test(question)) {
      dispatch({ type: "open-browser", source: sourceFilter, path: "" });
    }
    dictation.cancel();
    const id = `${Date.now()}-${turns.length}`;
    const answerId = newAnswerId();
    rememberPending({ id, question, answerId, askedAt: Date.now() });
    dispatch({ type: "ask", id, question, answerId });
    if (textareaRef.current) textareaRef.current.style.height = "auto";
    const attachments = attached.map((a) => a.receipt_id);
    setAttached([]);
    ask.mutate({ id, question, answerId, attachments });
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "/" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      reference.toggle();
      return;
    }
    const completions = event.key === "Tab" ? keywordMatches(draft, keywords) : [];
    if (completions.length > 0) {
      event.preventDefault();
      dispatch({ type: "set-draft", text: `${completions[0].keyword} ` });
      return;
    }
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submit(draft);
    }
  };

  const extractive = status ? !status.ready : false;
  const starters = useStarterQuestions(Boolean(hasContent) && turns.length === 0, SUGGESTIONS);

  return (
    <div className="chat" ref={chatRef}>
      <div className="chat__scroll">
        {turns.length === 0 ? (
          <div className="chat-empty">
            <h2>Ask your knowledge base</h2>
            <p>
              {!contentKnown
                ? "Waiting for the knowledge base to answer. If it was idle it is waking up; the banner above says what is still starting."
                : hasContent
                  ? "Answers are grounded in your indexed sources and cite the passages they came from."
                  : "Nothing is indexed yet. Add a source and it becomes answerable here."}
            </p>
            {hasContent ? (
              <div className="suggestions">
                {starters.map((suggestion) => (
                  <Button variant="plain"
                    key={suggestion}
                    className="suggestion"
                    onClick={() => submit(suggestion)}
                  >
                    {suggestion}
                  </Button>
                ))}
              </div>
            ) : null}
          </div>
        ) : null}

        {turns.map((turn) => (
          <div
            key={turn.id}
            ref={(el) => {
              if (el) turnRefs.current.set(turn.id, el);
              else turnRefs.current.delete(turn.id);
            }}
          >
            <div className="msg msg--user">
              <div className="msg__bubble">{turn.question}</div>
            </div>
            {turn.error ? (
              <div className="msg">
                <div className="banner banner--error" style={{ marginBottom: 0 }}>
                  {turn.error}
                </div>
              </div>
            ) : turn.answer ? (
              <AnswerTurn
                answer={turn.answer}
                drawn={turn.drawn ?? null}
                onDrawn={(drawn) => dispatch({ type: "visual-drawn", id: turn.id, drawn })}
                onCitationClick={onCitationClick}
                onAsk={submit}
                onUpdated={(answer) => dispatch({ type: "answered", id: turn.id, answer })}
                sessionId={sessionId}
                sourceName={sourceFilter}
                answerId={turn.answerId ?? null}
                asked={turn.question}
              />
            ) : (
              <div className="msg">
                <span className="thinking">
                  <span className="spinner" />{" "}
                  {progress.length > 0
                    ? STEP_LABELS[progress[progress.length - 1].name] ??
                      progress[progress.length - 1].name
                    : workflow === "simple"
                      ? "Searching your sources…"
                      : "Planning the search…"}
                </span>
                {answerPreview ? (
                  <div className="msg__bubble" style={{ whiteSpace: "pre-wrap", marginTop: 12 }}>
                    <small>Draft answer · checking citations</small>
                    <div>{answerPreview}</div>
                  </div>
                ) : null}
                {progress.length > 0 ? (
                  <ol className="progress">
                    {progress.map((step, index) => (
                      <li
                        key={`${step.name}-${index}`}
                        className={index === progress.length - 1 ? "progress__now" : undefined}
                      >
                        <span className="progress__name">
                          {STEP_LABELS[step.name] ?? step.name}
                        </span>
                        <span className="progress__detail">{step.detail}</span>
                      </li>
                    ))}
                  </ol>
                ) : null}
              </div>
            )}
          </div>
        ))}
      </div>

      <div className="chat__composer">
        <KeywordReference
          keywords={keywords}
          draft={draft}
          pinned={reference.open}
          anchorRef={chatRef}
          onClose={() => {
            reference.setOpen(false);
            textareaRef.current?.focus();
          }}
          onInsert={(text) => {
            dispatch({ type: "set-draft", text: insertKeyword(draft, text) });
            textareaRef.current?.focus();
          }}
        />
        <AttachmentChips
          attachments={attached}
          onRemove={(receiptId) => setAttached((previous) => previous.filter((a) => a.receipt_id !== receiptId))}
        />
        <div className="composer">
          <AttachButton
            onFiles={(files) => void uploadFromChat(files)}
            label="Add files to ask about"
            permission="sources.manage"
            busy={uploading}
          />
          <TextArea plain
            ref={textareaRef}
            rows={1}
            value={draft}
            placeholder={
              pathScope
                ? `Ask about ${pathScope.source}/${pathScope.path}…`
                : scopedSources
                ? `Ask about ${scopedSources.join(", ")}…`
                : sourceFilter
                ? `Ask about ${sourceFilter}…`
                : sourceTypeFilter
                  ? `Ask about your ${sourceTypeFilter} sources…`
                  : "Ask anything — or start with @ for @pheasant, @table, @doc, @search…"
            }
            onChange={(event) => {
              dispatch({ type: "set-draft", text: event.target.value });
              const el = event.target;
              el.style.height = "auto";
              el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
            }}
            onKeyDown={onKeyDown}
            aria-label="Ask a question"
          />
          {voice.data?.available || dictation.state !== "off" ? (
            <MicButton control={dictation} unavailable={dictation.state === "off" ? micUnavailable : null} />
          ) : null}
          {ask.isPending ? (
            <Button variant="plain"
              type="button"
              className="composer__send composer__stop"
              onClick={stopAsk}
              aria-label="Stop"
              title="Stop answering"
            >
              ■
            </Button>
          ) : (
            <Button variant="plain"
              className="composer__send"
              onClick={() => submit(draft)}
              disabled={!draft.trim() || !routingReady}
              aria-label="Send"
              title="Send (Enter)"
            >
              ↑
            </Button>
          )}
        </div>
        <div className="composer__hint">
          {uploadNote ? (
            <span className="composer__note" role="status">{uploadNote}</span>
          ) : null}
          {dictation.state === "live" ? (
            <span className="composer__note composer__mic-note" role="status">
              Listening — words go where the cursor is
            </span>
          ) : dictation.notice ? (
            <span className="composer__note composer__mic-note" role="status">
              {dictation.notice}
            </span>
          ) : null}
          {unionKbs.length ? (
            <span
              className="pill pill--accent scope-pill"
              title={`Answered across union: ${unionKbs.join(", ")}`}
            >
              <span className="scope-pill__label">union: {unionKbs.join(" + ")}</span>
              <Button variant="plain"
                type="button"
                className="scope-pill__clear"
                onClick={() => setUnionKbs([])}
                aria-label="Clear KB union"
                title="Return to active knowledge base"
              >
                ✕
              </Button>
            </span>
          ) : null}
          {kbList.data && kbList.data.knowledge_bases.filter((k) => k.lifecycle !== "purged").length > 1 ? (
            <span style={{ position: "relative", display: "inline-flex", gap: 4, alignItems: "center" }}>
              <Button variant="plain"
                type="button"
                className="pill"
                aria-expanded={unionOpen}
                onClick={() => setUnionOpen((open) => !open)}
              >
                Union KBs…
              </Button>
              {unionKbs.length ? (
                <Link className="pill" to={`/builder?union=${encodeURIComponent(unionKbs.join(","))}`}>
                  Save union in Builder
                </Link>
              ) : null}
              <Link
                className="pill"
                to={`/graph?mode=canvas&union=${encodeURIComponent(
                  (unionKbs.length ? unionKbs : [getActiveKnowledgeBase() || kbList.data.configured]).join(","),
                )}&q=${encodeURIComponent(draft.trim())}&from=ask`}
              >
                Open in Graph
              </Link>
              {unionOpen ? (
                <div
                  role="dialog"
                  aria-label="Select knowledge bases to union"
                  style={{
                    position: "absolute",
                    bottom: "100%",
                    left: 0,
                    marginBottom: 6,
                    padding: 8,
                    minWidth: 220,
                    background: "var(--surface, #fff)",
                    border: "1px solid var(--border, #ccc)",
                    borderRadius: 8,
                    boxShadow: "0 4px 16px rgba(0,0,0,0.12)",
                    zIndex: 30,
                  }}
                >
                  {kbList.data.knowledge_bases
                    .filter((k) => k.lifecycle !== "purged")
                    .map((kb) => {
                      const checked = unionKbs.includes(kb.id);
                      return (
                        <label
                          key={kb.id}
                          className="small"
                          style={{ display: "flex", gap: 6, alignItems: "center", padding: "3px 0", cursor: "pointer" }}
                        >
                          <Checkbox
                            checked={checked}
                            onChange={() =>
                              setUnionKbs((prev) =>
                                checked ? prev.filter((id) => id !== kb.id) : [...prev, kb.id],
                              )
                            }
                          />
                          <span>
                            {kb.kind === "composed" || kb.composition_mode === "reference"
                              ? "◇ "
                              : kb.kind === "task"
                                ? "⏱ "
                                : ""}
                            {kb.name}
                          </span>
                        </label>
                      );
                    })}
                </div>
              ) : null}
            </span>
          ) : null}
          {pathScope ? (
            <span
              className="pill pill--accent scope-pill"
              title={`Questions are answered only from ${pathScope.source}/${pathScope.path}`}
            >
              <span className="scope-pill__label">
                only {pathScope.kind === "file" ? "from" : "in"} {sourceLabel(pathScope.source)}/{pathScope.path}
              </span>
              <Button variant="plain"
                type="button"
                className="scope-pill__clear"
                onClick={() => dispatch({ type: "set-path-scope", scope: null })}
                aria-label="Stop searching only here"
                title={`Search all of ${pathScope.source} again`}
              >
                ✕
              </Button>
            </span>
          ) : scopedSources ? (
            <span
              className="pill pill--accent scope-pill"
              title={`Answered from every selected source: ${scopedSources.join(", ")}`}
            >
              <span className="scope-pill__label">
                scoped to {scopedSources.length} sources: {scopedSources.map((name) => sourceLabel(name)).join(", ")}
              </span>
              <Button variant="plain"
                type="button"
                className="scope-pill__clear"
                onClick={() => dispatch({ type: "filter-source", source: null })}
                aria-label="Stop scoping to these sources"
                title="Search every source again"
              >
                ✕
              </Button>
            </span>
          ) : sourceFilter ? (
            <span className="pill pill--accent scope-pill" title={`Answered only from ${sourceFilter}`}>
              <span className="scope-pill__label">scoped to {sourceLabel(sourceFilter)}</span>
              <Button variant="plain"
                type="button"
                className="scope-pill__clear"
                onClick={() => dispatch({ type: "filter-source", source: null })}
                aria-label={`Stop scoping to ${sourceFilter}`}
                title="Search every source again"
              >
                ✕
              </Button>
            </span>
          ) : null}
          {sourceTypeFilter ? (
            <span className="pill pill--accent scope-pill" title={`Answered only from ${sourceTypeFilter} sources`}>
              <span className="scope-pill__label">only {sourceTypeFilter}</span>
              <Button variant="plain"
                type="button"
                className="scope-pill__clear"
                onClick={() => dispatch({ type: "filter-source-type", sourceType: null })}
                aria-label={`Stop limiting answers to ${sourceTypeFilter} sources`}
                title="Search every kind of source again"
              >
                ✕
              </Button>
            </span>
          ) : null}
          {omitted.length ? (
            <span className="pill scope-pill" title={`Left out of every answer:\n${omitted.join("\n")}`}>
              <span className="scope-pill__label">
                omitting {omitted.length === 1 ? omitted[0].split("/").pop() : `${omitted.length} documents`}
              </span>
              <Button variant="plain"
                type="button"
                className="scope-pill__clear"
                onClick={() => dispatch({ type: "clear-excluded", source: pathScope?.source ?? sourceFilter })}
                aria-label="Stop omitting documents"
                title="Search the omitted documents again"
              >
                ✕
              </Button>
            </span>
          ) : null}
          {history.length > 0 ? (
            <span className="composer__context" title="Earlier turns sent with your next question">
              continuing from {history.length} earlier turn{history.length === 1 ? "" : "s"}
              <Button size="small"
                type="button"
                onClick={() => dispatch({ type: "new-topic" })}
                title="Answer the next question on its own; the thread stays visible"
              >
                New topic
              </Button>
            </span>
          ) : null}
          <span className="settings-anchor" ref={settingsAnchor}>
          <Button variant="plain"
            type="button"
            className="settings-chip"
            aria-expanded={optionsOpen}
            aria-controls="composer-options"
            aria-haspopup="dialog"
            onClick={() => setOptionsOpen((open) => !open)}
            title="Answer settings: length, scope, web research, model and more"
          >
            <span className="settings-chip__label">{settingsText}</span>
            <span aria-hidden="true">{optionsOpen ? "▴" : "▾"}</span>
          </Button>
          {optionsOpen ? (
            <Button variant="plain"
              type="button"
              className="answer-settings__scrim"
              aria-label="Close answer settings"
              onClick={() => setOptionsOpen(false)}
            />
          ) : null}
          <div
            id="composer-options"
            role="dialog"
            aria-label="Answer settings"
            className={`answer-settings${optionsOpen ? " answer-settings--open" : ""}`}
          >
            <div className="answer-settings__head">
              <strong>Answer settings</strong>
              <Button variant="ghost" size="small"
                type="button"
                onClick={() => setOptionsOpen(false)}
                aria-label="Close answer settings"
              >
                Done
              </Button>
            </div>
            {keywords.length > 0 ? (
              <Button variant="plain"
                type="button"
                className={`btn btn--small${reference.open ? " btn--active" : ""}`}
                aria-pressed={reference.open}
                onClick={reference.toggle}
                title="Keyword quick reference (Ctrl+/)"
              >
                @ keywords
              </Button>
            ) : null}
            <Select plain
              className="composer__depth"
              value={answerDepth ?? "auto"}
              title={DEPTHS.find((d) => d.value === (answerDepth ?? "auto"))?.title}
              onChange={(event) =>
                dispatch({
                  type: "set-answer-depth",
                  depth: event.target.value === "auto" ? null : (event.target.value as AnswerDepth),
                })
              }
              aria-label="Answer length"
            >
              {DEPTHS.map((depth) => (
                <option key={depth.value} value={depth.value} title={depth.title}>
                  {depth.label}
                </option>
              ))}
            </Select>
            {pickable && pickable.chat.some((model) => model.id !== "configured") ? (
              <ModelRoutingSettings
                catalog={pickable}
                value={state.modelRouting}
                onChange={(routing) => dispatch({ type: "set-model-routing", routing })}
                decisionModel={decisionModel}
                onDecisionModel={setDecisionModel}
              />
            ) : null}
            {topicTurns.length > 0 ? (
              <Button size="small" data-permission="artifacts.manage"
                type="button"
                onClick={() => saveThread.mutate()}
                disabled={saveThread.isPending}
                title="Keep this conversation -- every question, answer, source and trace -- as one artifact"
              >
                {saveThread.isPending ? "Saving…" : saveThread.isSuccess ? "Thread saved" : "Save thread"}
              </Button>
            ) : null}
            {saveThread.isError ? <span className="error small">{(saveThread.error as Error).message}</span> : null}
            <label className="composer__memory" title="Let knowledge records, saved reports and composed work inform the answer">
              <Checkbox
                checked={useArtifacts}
                onChange={(event) => setUseArtifacts(event.target.checked)}
              />
              use artifacts
            </label>
            {hasLive ? (
              <label className="composer__memory live-toggle" title="Ask the live sources too (start a question with @name to ask one)">
                <Checkbox checked={useLive} onChange={(event) => setUseLive(event.target.checked)} />
                use live sources
              </label>
            ) : null}
            <label
              className="composer__memory"
              title="Search the web when the sources fall short: the region's default, only when the knowledge base is thin, every answer, inside every search of the answer, or never"
            >
              web
              <Select plain
                aria-label="Web research for this answer"
                value={webMode}
                onChange={(event) => setWebMode(event.target.value as typeof webMode)}
              >
                <option value="auto">default</option>
                <option value="fallback">if needed</option>
                <option value="always">always</option>
                <option value="agentic">while researching</option>
                <option value="off">off</option>
              </Select>
            </label>
            {extractive ? (
              <>
                <span className="composer__note">No model connected — answers are extracted passages, not synthesis.</span>
                <Button size="small"
                  onClick={onConnectModel}
                  title="No model connected — answers are extracted passages, not synthesis."
                >
                  Connect a model
                </Button>
              </>
            ) : status?.credential_source === "session" ? (
              <span>
                Using {status.session?.provider} · key held for this session only
              </span>
            ) : status?.credential_source === "environment" ? (
              <span>Using {status.configured_provider} from the server environment</span>
            ) : null}
          </div>
          </span>
        </div>
      </div>
    </div>
  );
}

function AgentTrace({ steps }: { steps: NonNullable<ChatAnswer["steps"]> }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="trace">
      <Button variant="plain" className="trace__toggle" onClick={() => setOpen((v) => !v)}>
        {open ? "\u25be" : "\u25b8"} {steps.length} steps
      </Button>
      {open ? (
        <ol className="trace__list">
          {steps.map((step, index) => (
            <li key={`${step.name}-${index}`}>
              <span className="trace__name">{step.name}</span>
              <div className="trace__detail">
                <div>
                  {step.detail}
                  {step.model ? (
                    <span className="trace__model" title="Model this step used">
                      {step.model}
                    </span>
                  ) : null}
                </div>
                <FanoutBreakdown timings={step.fanout_timings} />
              </div>
              <span className="trace__metrics">
                {step.passages > 0 ? (
                  <span>{step.passages} {step.name === "read" ? "files" : "passages"}</span>
                ) : null}
                <span>in {step.input_tokens == null ? "—" : step.input_tokens} tokens</span>
                <span>out {step.output_tokens == null ? "—" : step.output_tokens} tokens</span>
                <span>
                  {step.duration_seconds == null ? "—" : `${step.duration_seconds.toFixed(3)}s`}
                </span>
              </span>
            </li>
          ))}
        </ol>
      ) : null}
    </div>
  );
}

function FanoutBreakdown({ timings }: { timings?: WorkflowStep["fanout_timings"] }) {
  if (!timings?.length) return null;
  return (
    <div className="trace__fanouts">
      {timings.map((timing, index) => {
        const evidence = timing.phase === "facts" || timing.phase === "figures";
        const label =
          timing.phase === "embedding"
            ? `${timing.mode} embeddings · ${timing.query_count ?? 0} queries`
            : evidence
              ? `${timing.mode} · ${timing.phase}`
              : `${timing.mode} · ${timing.query_label ?? `query ${(timing.query_index ?? 0) + 1}`}`;
        return (
          <span className="trace__fanout" key={`${timing.mode}-${timing.phase}-${index}`}>
            <span>{label}</span>
            {timing.passages == null ? null : <span>{timing.passages} passages</span>}
            {evidence && timing.items != null ? <span>{timing.items} found</span> : null}
            <span className="trace__fanout-time">{timing.duration_seconds.toFixed(3)}s</span>
          </span>
        );
      })}
    </div>
  );
}

function routingTitle(routing: NonNullable<ChatAnswer["model_routing"]>): string {
  const shape = routing.answer_shape;
  const answer = shape ? `; a ${shape.depth} ${shape.intent} answer (${shape.depth_why})` : "";
  const why = routing.reason ? ` — ${routing.reason}` : "";
  return `${routing.selected ?? "default"} from ${routing.candidates.join(", ")}${answer}${why}`;
}

function AnswerTurn({
  answer,
  drawn,
  onDrawn,
  onCitationClick,
  onAsk,
  onUpdated,
  sessionId,
  sourceName,
  answerId,
  asked,
}: {
  answer: ChatAnswer;
  onUpdated: (answer: ChatAnswer) => void;
  drawn: VisualResponse | null;
  onDrawn: (drawn: VisualResponse) => void;
  onCitationClick: (nodeId: string | undefined) => void;
  onAsk: (text: string) => void;
  sessionId: string | null;
  sourceName: string | null;
  answerId: string | null;
  asked?: string;
}) {
  const byIndex = new Map(answer.citations.map((c) => [c.index, c]));
  const queryClient = useQueryClient();
  const composed = answer.route?.intent === "compose";
  const question = answer.question || asked || "";
  const written = answer.mode === "llm" || answer.mode === "extractive";
  const saveReport = useMutation({
    mutationFn: () =>
      api.saveArtifact({
        answer_id: answerId ?? undefined,
        conversation_id: state.conversationId,
        ...(drawn?.visual?.status === "ok" ? { visual: drawn.visual, citations: drawn.citations } : {}),
      }),
    onSuccess: (saved) => {
      if (saved.visibility) trackWrite({ label: "Report", source: saved.visibility.source_id, token: saved.visibility });
      queryClient.invalidateQueries({ queryKey: ["artifacts"] });
      dispatch({ type: "open-artifact", id: saved.id });
      artifactToast(saved.id, composed ? "Files saved" : "Report saved");
    },
  });
  const notAnswered = useMutation({
    mutationFn: () =>
      api.markUnanswered(answerId ?? "", {
        question,
        session_id: state.conversationId ?? undefined,
      }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["gaps"] }),
  });
  const watchedAlready = Boolean(answer.watch && "id" in answer.watch);
  const watch = useMutation({
    mutationFn: () =>
      api.watch({
        question,
        answer_id: answerId ?? undefined,
        conversation_id: state.conversationId,
      }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["watches"] }),
  });
  const draw = useMutation({
    mutationFn: (citations: Citation[]) =>
      api.visualize({
        request: question,
        node_ids: citations
          .map((citation) => citation.chunk_id ?? citation.node_id)
          .filter((id): id is string => Boolean(id))
          .slice(0, 12),
        session_id: sessionId,
        source_name: sourceName,
        conversation_id: state.conversationId,
      }),
    onSuccess: onDrawn,
  });
  const cited = answer.citations.filter((citation) => citation.used);
  const [entityId, setEntityId] = useState<string | null>(null);
  const chosen = drawn?.visual ?? answer.visual ?? null;
  const visual =
    chosen?.type === "images" && (chosen.figures ?? []).every((figure) => figure.shown)
      ? null
      : chosen;
  const visualCitations = drawn ? drawn.citations : answer.citations;
  const figures = answer.figures;
  const frameResult = useMemo(
    () => ({ visual, citations: visualCitations, figures: figures ?? [] }),
    [visual, visualCitations, figures],
  );
  const { state, dispatch } = useSession();
  const browsed = browsedFrom(answer);
  const listing =
    answer.inventory?.page && answer.inventory.page.total > 0 && !browsed
      ? listingText(answer.answer)
      : null;
  const openFile = (file: OpenFile) => dispatch({ type: "open-file", file });
  const selectCitation = (citation: Citation | undefined) => {
    onCitationClick(citation?.node_id);
    if (citation && state.browser.open && openable(citation)) {
      openFile(citedFile(citation));
    }
  };
  const onCite = (index: number) => selectCitation(byIndex.get(index));
  const canDraw = answer.citations.length > 0;
  return (
    <div className="msg">
      <TrustLine answer={answer} />
      <div className="msg__answer">
        {listing && answer.inventory ? (
          <>
            {listing.body ? <AnswerBody text={listing.body} onCite={onCite} /> : null}
            <InventoryListing
              inventory={answer.inventory}
              lead={listing.lead}
              onSelect={onCitationClick}
              onOpen={openFile}
            />
            {listing.footer ? <AnswerBody text={listing.footer} onCite={onCite} /> : null}
          </>
        ) : (
          <AnswerBody
            text={answer.answer}
            onCite={onCite}
            figures={answer.figures ?? []}
            onFigure={(figure) => onCitationClick(figure.node_id)}
          />
        )}
      </div>
      {answer.entities?.length ? (
        <div className="msg__entities">
          <EntityChips entities={answer.entities} onPick={(id) => setEntityId(id === entityId ? null : id)} />
          {entityId ? (
            <EntityCard
              id={entityId}
              onOpenFile={(source, path) => openFile({ source, path })}
              onClose={() => setEntityId(null)}
            />
          ) : null}
        </div>
      ) : null}
      {answer.artifact ? (
        <ArtifactCard
          artifact={answer.artifact}
          onOpen={() => dispatch({ type: "open-artifact", id: answer.artifact?.id ?? null })}
        />
      ) : null}
      {visual ? (
        <div className="msg__visual">
          <McpAppFrame
            result={frameResult}
            onRedrawn={onDrawn}
            onAsk={onAsk}
            onSaved={(id) => {
              queryClient.invalidateQueries({ queryKey: ["artifacts"] });
              dispatch({ type: "open-artifact", id });
              artifactToast(id, "Diagram saved");
            }}
            title={visual.diagram?.title ?? "Visual"}
          />
        </div>
      ) : null}
      {answer.citations.length > 0 ? (
        <SourceStrip
          citations={answer.citations}
          activeChunkId={state.browser.open ? (state.browser.file?.chunkId ?? null) : null}
          onSelect={selectCitation}
          onVisualize={(citation) => draw.mutate([citation])}
          onOpen={(citation) =>
            openFile(citedFile(citation))
          }
        />
      ) : null}
      {answer.attachments?.length ? (
        <AttachmentStatus
          answer={answer}
          sessionId={sessionId}
          conversationId={state.conversationId}
          onUpdated={onUpdated}
        />
      ) : null}
      {answer.conflicts?.pairs?.length ? <ConflictCard pairs={answer.conflicts.pairs} onCite={onCite} /> : null}
      <ReuseNote answer={answer} onAsk={onAsk} />
      {browsed ? (
        <p className="msg__hint">
          <Button size="small"
            type="button"
            onClick={() => dispatch({ type: "open-browser", source: browsed.source, path: browsed.path })}
            title="Show this folder in the source browser beside the chat"
          >
            Open in the taxonomy view
          </Button>
        </p>
      ) : null}
      {answer.scope ? <AnswerScope scope={answer.scope} /> : null}
      {answer.inventory_hint ? <p className="msg__hint">{answer.inventory_hint}</p> : null}
      {answer.withheld ? (
        <p className="msg__hint">
          {answer.withheld} document{answer.withheld === 1 ? " that is" : "s that are"} not shared with you{" "}
          {answer.withheld === 1 ? "was" : "were"} left out of this answer.
        </p>
      ) : null}
      {answer.keywords?.unknown ? (
        <p className="msg__hint">
          {answer.keywords.unknown} is not a keyword, so it was searched as written. Type @ at the
          start of a message to see the keywords.
        </p>
      ) : null}
      {answer.error ? <p className="error small">{answer.error}</p> : null}
      {question || canDraw ? (
        <div className="msg__actions" role="group" aria-label="This answer">
          {question && answer.route?.intent !== "unwatch" && (written || watchedAlready) ? (
            <Button size="small"
              type="button"
              onClick={() => watch.mutate()}
              disabled={watchedAlready || watch.isPending || watch.isSuccess}
              title="Ask this question again after a sync when the documents behind the answer change, and tell me what changed"
            >
              {watchedAlready || watch.isSuccess ? "Watching" : watch.isPending ? "Watching…" : "Watch"}
            </Button>
          ) : null}
          {question && !answer.artifact && written && answerId ? (
            <Button size="small" data-permission="artifacts.manage"
              type="button"
              onClick={() => saveReport.mutate()}
              disabled={saveReport.isPending || saveReport.isSuccess}
              title={
                composed
                  ? "Keep the files this answer wrote in the Artifacts tab, with their sources and trace"
                  : "Keep this answer as a report in the Artifacts tab, with its diagram and sources"
              }
            >
              {saveReport.isSuccess ? "Saved" : saveReport.isPending ? "Saving…" : composed ? "Save files" : "Save as report"}
            </Button>
          ) : null}
          {canDraw ? (
            <Button size="small"
              type="button"
              disabled={draw.isPending}
              onClick={() => draw.mutate(cited.length ? cited : answer.citations)}
              title="A diagram whose every element cites one of these passages"
            >
              {draw.isPending ? "Drawing…" : "Draw a diagram"}
            </Button>
          ) : null}
          {question && answerId ? (
            <Button variant="ghost" size="small"
              type="button"
              onClick={() => notAnswered.mutate()}
              disabled={notAnswered.isPending || notAnswered.isSuccess}
              title="Report that this did not answer the question, so it shows up in Knowledge gaps"
            >
              {notAnswered.isSuccess ? "Reported unanswered" : notAnswered.isPending ? "Reporting…" : "Report unanswered"}
            </Button>
          ) : null}
          {watch.isError ? <span className="error small">{(watch.error as Error).message}</span> : null}
          {saveReport.isError ? <span className="error small">{(saveReport.error as Error).message}</span> : null}
          {draw.isError ? <span className="error small">{(draw.error as Error).message}</span> : null}
          {notAnswered.isError ? <span className="error small">{(notAnswered.error as Error).message}</span> : null}
        </div>
      ) : null}
      <NextQuestions suggestions={answer.suggestions} onAsk={onAsk} />
      <HowAnswered answer={answer}>
        <div className="msg__meta">
          {answer.model_routing && answer.model_routing.outcome !== "not_needed" ? <span className="pill"
            title={routingTitle(answer.model_routing)}>
            {answer.model_routing.outcome === "fallback" ? "routing fallback" : "auto selected"}
          </span> : null}
          {answer.workflow ? <span className="pill">{answer.workflow}</span> : null}
          {(answer.keywords?.used ?? []).map((keyword) => (
            <span className="pill pill--accent" key={keyword} title="Asked with this keyword">
              {keyword}
            </span>
          ))}
          {answer.route ? (
            <span className="pill" title={answer.route.why?.depth}>
              {answer.route.depth}
            </span>
          ) : null}
          {answer.mode === "inventory" ? (
            <span title="Answered from the index directly, without searching">
              from the index{answer.inventory ? ` · ${answer.inventory.tool}` : ""}
            </span>
          ) : answer.mode === "search" ? (
            <span title="The ranked hits, with no model writing an answer">search hits · no model</span>
          ) : answer.mode === "llm" ? (
            <span>
              {answer.provider}
              {answer.model ? ` · ${answer.model}` : ""}
            </span>
          ) : (
            <span>extracted passages</span>
          )}
          {answer.facts.length > 0 ? (
            <>
              <span>·</span>
              <span>{answer.facts.length} graph facts</span>
            </>
          ) : null}
        </div>
        {answer.steps && answer.steps.length > 1 ? <AgentTrace steps={answer.steps} /> : null}
        <ResearchPlanCard plan={answer.research_plan} />
        <ReceiptPopover receipt={answer.receipt} />
      </HowAnswered>
    </div>
  );
}
