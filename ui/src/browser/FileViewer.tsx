import { ARTIFACTS_SOURCE } from "../artifacts/ArtifactsPanel";
import { useCallback, useMemo, useRef, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { DocumentContent, DocumentViewer } from "../api/types";
import { CodeView } from "./views/CodeView";
import { DataTable, SpreadsheetView, StructuredTree, parseDelimited, parseStructured } from "./views/DataViews";
import { MarkdownView, splitSections } from "./views/MarkdownView";
import { HtmlView, ImageView, PageView, SvgView, ViewerLoading } from "./views/MediaViews";
import { PdfView } from "./views/PdfView";
import { LinkCardView } from "./views/LinkCardView";
import { RecordingView } from "./views/RecordingView";
import { StillPages } from "./views/StillView";
import { media, type MediaPlace } from "../api/media";
import { NotebookView, parseNotebook } from "./views/NotebookView";
import { ProseView, SlidesView } from "./views/ProseViews";
import { fileIcon, formatBytes } from "./fileIcons";
import { OmitToggle } from "./OmitToggle";
import { RemoveButton } from "./RemoveButton";
import { focusFromPassage, passageText, useCaptureHighlights, usePassageHighlight } from "./passage";
import { sourceLabel } from "../util/sourceLabel";
import { MoreButton } from "./MoreButton";
import { ScopeToggle } from "./ScopeToggle";
import { useViewerKnowledgeBase } from "./viewerScope";
import { UsedBy } from "./UsedBy";
import { PageVideos } from "./PageVideos";
import { DocumentUse } from "../learning/SourceUse";
import { PastBanner, VersionPicker } from "./VersionPicker";
import { Button, TextInput } from "../components/form";

type Mode = "rendered" | "source";

const RENDERED_LABEL: Partial<Record<DocumentViewer, string>> = {
  markdown: "Rendered",
  json: "Tree",
  yaml: "Tree",
  table: "Table",
  notebook: "Notebook",
  html: "Preview",
  svg: "Image",
  pdf: "PDF",
  spreadsheet: "Sheets",
  slides: "Slides",
  document: "Reading",
};

const NO_PASSAGE_HIGHLIGHT = new Set<string>(["source", "pdf", "html", "page", "svg", "image", "recording", "link-card", "stills"]);

const FINDABLE = new Set<string>(["source", "json", "yaml", "table", "spreadsheet", "slides", "document", "pdf-text"]);

interface OutlineItem {
  key: string;
  title: string;
  level: number;
  line?: number | null;
  section?: string;
}

export function FileViewer({
  source,
  path,
  chunkId,
  anchor,
  passage,
  highlights,
  awaitIndex,
  asOf,
  place,
  onClose,
  onOpenPath,
  onBrowse,
  onAsk,
  onShowInGraph,
}: {
  source: string;
  path: string;
  chunkId?: string | null;
  anchor?: string | null;
  passage?: string | null;
  highlights?: readonly string[] | null;
  awaitIndex?: boolean;
  asOf?: string | null;
  place?: MediaPlace | null;
  onClose: () => void;
  onOpenPath: (path: string, anchor?: string) => void;
  onBrowse: (folder: string) => void;
  onAsk: (text: string) => void;
  onShowInGraph: (nodeId: string) => void;
}) {
  const knowledgeBase = useViewerKnowledgeBase();
  const opened = `${source}/${path}/${asOf ?? ""}`;
  const [picked, setPicked] = useState<{ file: string; asOf: string | null } | null>(null);
  const shown = picked?.file === opened ? picked.asOf : (asOf ?? null);
  const pick = (instant: string | null) => setPicked({ file: opened, asOf: instant });
  const content = useQuery({
    queryKey: ["document-content", source, path, chunkId ?? null, shown, ...(knowledgeBase ? [knowledgeBase] : [])],
    queryFn: () => api.documentContent({ source, path, chunkId, asOf: shown, knowledgeBase }),
    retry: (failures) => Boolean(awaitIndex) && failures < 30,
    retryDelay: 2000,
  });

  if (content.isLoading) {
    return (
      <ViewerLoading
        label={awaitIndex && content.failureCount > 0 ? "Indexing this page, it opens in a moment…" : `Opening ${path}…`}
      />
    );
  }
  if (content.isError || !content.data) {
    return (
      <div className="viewer viewer--empty">
        <p className="error small">{(content.error as Error | null)?.message ?? "This file could not be opened."}</p>
        <VersionPicker source={source} path={path} asOf={shown} onPick={pick} />
        <Button size="small" onClick={onClose}>
          Close
        </Button>
      </div>
    );
  }
  return (
    <LoadedViewer
      key={`${source}/${path}/${chunkId ?? ""}/${shown ?? ""}`}
      data={content.data}
      asOf={shown}
      onPickVersion={pick}
      anchor={anchor ?? null}
      hint={chunkId ? null : (passage ?? null)}
      captures={highlights ?? null}
      place={place ?? null}
      onClose={onClose}
      onOpenPath={onOpenPath}
      onBrowse={onBrowse}
      onAsk={onAsk}
      onShowInGraph={onShowInGraph}
    />
  );
}

function LoadedViewer({
  data,
  asOf,
  onPickVersion,
  anchor,
  hint,
  captures,
  place,
  onClose,
  onOpenPath,
  onBrowse,
  onAsk,
  onShowInGraph,
}: {
  data: DocumentContent;
  asOf: string | null;
  onPickVersion: (instant: string | null) => void;
  anchor: string | null;
  hint: string | null;
  captures: readonly string[] | null;
  place: MediaPlace | null;
  onClose: () => void;
  onOpenPath: (path: string, anchor?: string) => void;
  onBrowse: (folder: string) => void;
  onAsk: (text: string) => void;
  onShowInGraph: (nodeId: string) => void;
}) {
  const { document: doc, viewer } = data;
  const knowledgeBase = useViewerKnowledgeBase();
  const text = data.content ?? "";
  const linkCard = doc.type === "video_link";
  const recording = viewer === "video" || viewer === "audio";
  const mediaOnly = viewer === "image" || recording || linkCard;
  const page = data.page?.available ? data.page : null;
  const renderable = Boolean(page) || Boolean(RENDERED_LABEL[viewer]);
  const renderedLabel = page
    ? "Page"
    : viewer === "pdf" && !data.raw.available
      ? "Reading"
      : (RENDERED_LABEL[viewer] ?? "Rendered");
  const [mode, setMode] = useState<Mode>(
    (renderable || mediaOnly) && !(page && (data.focus || hint)) ? "rendered" : "source",
  );
  const [wrap, setWrap] = useState(viewer === "text" || viewer === "document");
  const [find, setFind] = useState("");
  const [findIndex, setFindIndex] = useState(0);
  const [findCount, setFindCount] = useState(0);
  const [details, setDetails] = useState(false);
  const [showOutline, setShowOutline] = useState(false);
  const [jump, setJump] = useState<{ item: OutlineItem; nonce: number } | null>(null);
  const [copied, setCopied] = useState(false);
  const [focusCleared, setFocusCleared] = useState(false);
  const cited = useMemo(() => data.focus ?? focusFromPassage(text, hint), [data.focus, text, hint]);
  const focus = focusCleared ? null : cited;
  const passage = useMemo(() => passageText(text, focus), [text, focus]);
  const contentRef = useRef<HTMLDivElement>(null);

  const outline = useMemo<OutlineItem[]>(() => {
    if (viewer === "markdown" && text) {
      return splitSections(text)
        .sections.filter((section) => section.level > 0)
        .map((section) => ({
          key: section.id,
          title: section.title,
          level: section.level,
          line: section.line,
          section: section.id,
        }));
    }
    return data.outline.map((entry, index) => ({
      key: `${index}-${entry.path}`,
      title: entry.title,
      level: entry.level,
      line: entry.line,
    }));
  }, [viewer, text, data.outline]);

  const view =
    mode === "source" ? "source" : linkCard ? "link-card" : recording && !asOf ? "recording" : page ? "page" : viewer === "pdf" && !data.raw.available ? "pdf-text" : viewer;
  const findable = FINDABLE.has(view) || (mode === "source" && Boolean(text));
  const lineFocus =
    focus?.start_line && focus.end_line ? { start: focus.start_line, end: focus.end_line } : null;

  const onFindCount = useCallback((count: number) => setFindCount(count), []);
  usePassageHighlight(contentRef, NO_PASSAGE_HIGHLIGHT.has(view) ? null : passage, view);
  useCaptureHighlights(contentRef, captures, view);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
    }
  };

  const download = async () => {
    if (!data.raw.mime_type) return;
    const url = await api.documentRawObjectUrl({ source: doc.source, path: doc.path, mimeType: data.raw.mime_type, asOf, knowledgeBase });
    const anchor = window.document.createElement("a");
    anchor.href = url;
    anchor.download = doc.name;
    anchor.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
  };

  const crumbs = data.breadcrumbs;

  return (
    <div className={`viewer${details ? " viewer--details" : ""}`}>
      <header className="viewer__header">
        <div className="viewer__title-row">
          <span className="viewer__icon" aria-hidden>
            {fileIcon(viewer)}
          </span>
          <div className="viewer__title">
            <div className="viewer__name" title={`${doc.source}/${doc.path}`}>
              {doc.name}
            </div>
            <nav className="viewer__crumbs" aria-label="Location">
              {crumbs.map((crumb, index) => (
                <span key={`${crumb.path}-${index}`}>
                  {index > 0 ? <span className="viewer__sep">/</span> : null}
                  <Button variant="plain" className="link-button" onClick={() => onBrowse(crumb.path)}>
                    {crumb.path ? crumb.name : sourceLabel(crumb.name)}
                  </Button>
                </span>
              ))}
            </nav>
          </div>
          {knowledgeBase ? null : (
            <div className="viewer__acts">
              <ScopeToggle source={doc.source} path={doc.path} kind="file" />
              <OmitToggle source={doc.source} path={doc.path} />
              <RemoveButton source={doc.source} path={doc.path} onRemoved={onClose} />
            </div>
          )}
          <MoreButton open={details} label="File details and actions" onToggle={setDetails} />
          <Button variant="ghost" size="small" onClick={onClose} aria-label="Close file" title="Close file">
            ✕
          </Button>
        </div>
        <div className="viewer__meta">
          <span className="pill">{viewer}</span>
          {data.language && data.language !== viewer ? <span className="pill">{data.language}</span> : null}
          {doc.size_bytes != null ? <span>{formatBytes(doc.size_bytes)}</span> : null}
          {doc.last_indexed_at ? <span>indexed {doc.last_indexed_at.replace("T", " ").slice(0, 16)}</span> : null}
          {data.content_origin === "chunks" ? (
            <span
              className="pill pill--warn"
              title="The original file is not readable from this replica, or it changed since it was indexed. This is the text the index holds."
            >
              reassembled from the index
            </span>
          ) : null}
          {data.page ? (
            <a className="pill" href={data.page.url} target="_blank" rel="noopener noreferrer" title={data.page.url}>
              web page ↗
            </a>
          ) : null}
          {data.page && !data.page.available ? (
            <span
              className="pill pill--warn"
              title="This page was indexed before page snapshots were kept, or it is larger than the store holds. A full sync of its source, or the page changing, stores one."
            >
              no page snapshot
            </span>
          ) : null}
          {data.content_origin === "masked" ? (
            <span
              className="pill pill--warn"
              title="The content guard masked sensitive values in this document when it was indexed. This is the text the index holds; the original is not served."
            >
              values masked by the content guard
            </span>
          ) : null}
          {data.content_origin === "extracted" && text ? (
            <span className="pill" title="The text extracted from this file when it was indexed">
              extracted text
            </span>
          ) : null}
          {data.truncated ? <span className="pill pill--warn">truncated</span> : null}
          <VersionPicker source={doc.source} path={doc.path} asOf={asOf} onPick={onPickVersion} />
        </div>
        {asOf ? null : <UsedBy id={doc.id} />}
        {data.page && !asOf ? <PageVideos document={doc.id} /> : null}
        {asOf ? null : <DocumentUse source={doc.source} path={doc.path} />}
        {data.as_of ? <PastBanner data={data} onLatest={() => onPickVersion(null)} /> : null}
        <div className="viewer__toolbar">
          {renderable && (text !== "" || page) ? (
            <div className="segmented" role="group" aria-label="View">
              <Button variant="plain"
                className={mode === "rendered" ? "active" : undefined}
                onClick={() => setMode("rendered")}
              >
                {renderedLabel}
              </Button>
              <Button variant="plain"
                className={mode === "source" ? "active" : undefined}
                onClick={() => setMode("source")}
              >
                {page || viewer === "pdf" || viewer === "spreadsheet" || viewer === "slides" || viewer === "document"
                  ? "Text"
                  : "Source"}
              </Button>
            </div>
          ) : null}
          {outline.length > 0 ? (
            <Button variant="plain"
              className={`btn btn--small${showOutline ? " btn--active" : ""}`}
              aria-pressed={showOutline}
              onClick={() => setShowOutline((value) => !value)}
            >
              Outline · {outline.length}
            </Button>
          ) : null}
          {mode === "source" && text ? (
            <Button variant="plain"
              className={`btn btn--small${wrap ? " btn--active" : ""}`}
              aria-pressed={wrap}
              onClick={() => setWrap((value) => !value)}
            >
              Wrap
            </Button>
          ) : null}
          {findable && text ? (
            <div className="viewer__find">
              <TextInput
                className="text-input"
                value={find}
                placeholder="Find in file"
                aria-label="Find in file"
                onChange={(event) => {
                  setFind(event.target.value);
                  setFindIndex(0);
                }}
                onKeyDown={(event) => {
                  if (event.key === "Enter") setFindIndex((index) => index + (event.shiftKey ? -1 : 1));
                  if (event.key === "Escape") setFind("");
                }}
              />
              {find && view === "source" ? (
                <span className="muted small viewer__find-count">
                  {findCount ? `${(((findIndex % findCount) + findCount) % findCount) + 1}/${findCount}` : "0"}
                </span>
              ) : null}
            </div>
          ) : null}
          <span className="viewer__spacer" />
          {text ? (
            <Button variant="ghost" size="small" onClick={copy} title="Copy the text">
              {copied ? "Copied" : "Copy"}
            </Button>
          ) : null}
          {data.raw.available ? (
            <Button variant="ghost" size="small" onClick={download} title="Download the original file">
              Download
            </Button>
          ) : null}
          {knowledgeBase ? null : (
            <>
              <Button variant="ghost" size="small"
                onClick={() => onAsk(`@doc ${JSON.stringify(`${doc.source}/${doc.path}`)}`)}
                title="Describe this document in the chat: outline, symbols, links in and out"
              >
                Ask
              </Button>
              <Button variant="ghost" size="small"
                onClick={() => onShowInGraph(doc.id)}
                title="Center the graph on this document"
              >
                Graph
              </Button>
            </>
          )}
        </div>
        {focus ? (
          <div className="viewer__focus">
            <span>
              Opened at the cited passage
              {focus.start_line ? ` · lines ${focus.start_line}–${focus.end_line ?? focus.start_line}` : ""}
              {focus.heading_path ? ` · ${focus.heading_path.split(">").pop()?.trim()}` : ""}
            </span>
            <Button variant="plain" className="link-button" onClick={() => setFocusCleared(true)}>
              clear
            </Button>
          </div>
        ) : null}
      </header>

      <div className={`viewer__body${showOutline ? " viewer__body--outline" : ""}`}>
        {showOutline ? (
          <nav className="viewer__outline" aria-label="Outline">
            {outline.map((item) => (
              <Button variant="plain"
                key={item.key}
                className="viewer__outline-item"
                style={{ paddingLeft: 8 + Math.max(0, item.level - 1) * 12 }}
                onClick={() => setJump({ item, nonce: Date.now() })}
                title={item.line ? `line ${item.line}` : undefined}
              >
                {item.title}
              </Button>
            ))}
          </nav>
        ) : null}
        <div className="viewer__content" ref={contentRef}>
          {renderView({
            view,
            data,
            text,
            wrap,
            find,
            findIndex,
            onFindCount,
            lineFocus,
            focusExcerpt: focus?.excerpt ?? null,
            passage,
            jump,
            anchor,
            asOf,
            place,
            onOpenPath,
            onBrowse,
          })}
        </div>
      </div>
    </div>
  );
}

function renderView({
  view,
  data,
  text,
  wrap,
  find,
  findIndex,
  onFindCount,
  lineFocus,
  focusExcerpt,
  passage,
  jump,
  anchor,
  asOf,
  place,
  onOpenPath,
  onBrowse,
}: {
  view: string;
  data: DocumentContent;
  text: string;
  wrap: boolean;
  find: string;
  findIndex: number;
  onFindCount: (count: number) => void;
  lineFocus: { start: number; end: number } | null;
  focusExcerpt: string | null;
  passage: string | null;
  jump: { item: OutlineItem; nonce: number } | null;
  anchor: string | null;
  asOf: string | null;
  place: MediaPlace | null;
  onOpenPath: (path: string, anchor?: string) => void;
  onBrowse: (folder: string) => void;
}) {
  const doc = data.document;
  const source = () => (
    <CodeView
      text={text}
      language={data.language}
      extension={doc.extension}
      focus={lineFocus}
      wrap={wrap}
      find={find}
      findIndex={findIndex}
      onFindCount={onFindCount}
      scrollToLine={jump?.item.line ? { line: jump.item.line, nonce: jump.nonce } : null}
    />
  );
  switch (view) {
    case "markdown":
      return (
        <MarkdownView
          text={text}
          documentId={doc.id}
          source={doc.source}
          path={doc.path}
          focusLine={lineFocus?.start ?? null}
          scrollTo={
            jump?.item.section
              ? { id: jump.item.section, nonce: jump.nonce }
              : anchor
                ? { id: anchor, nonce: 0 }
                : null
          }
          onOpenPath={onOpenPath}
          onBrowse={onBrowse}
        />
      );
    case "json":
    case "yaml": {
      const parsed = parseStructured(text, view);
      if (parsed.error) {
        return (
          <>
            <p className="viewer__notice">Could not parse as {view.toUpperCase()}: {parsed.error}</p>
            {source()}
          </>
        );
      }
      return <StructuredTree value={parsed.value} find={find} />;
    }
    case "table":
      return <DataTable rows={parseDelimited(text, doc.extension === ".tsv" ? "\t" : ",")} find={find} passage={passage} />;
    case "spreadsheet":
      return <SpreadsheetView text={text} find={find} passage={passage} />;
    case "slides":
      return data.media?.read ? (
        <SeenPages data={data} place={place} below={<SlidesView text={text} find={find} />} />
      ) : (
        <SlidesView text={text} find={find} />
      );
    case "notebook":
      return parseNotebook(text) ? <NotebookView text={text} /> : source();
    case "html":
      return <HtmlView html={text} scripts={doc.source === ARTIFACTS_SOURCE} />;
    case "page":
      return data.page ? <PageView source={doc.source} path={doc.path} url={data.page.url} asOf={asOf} /> : source();
    case "svg":
      return <SvgView text={text} />;
    case "pdf":
      return (
        <PdfView
          source={doc.source}
          path={doc.path}
          asOf={asOf}
          passage={passage}
          page={place?.page ?? null}
          boxes={place?.boxes}
          passageAt={lineFocus ? (lineFocus.start - 1) / Math.max(1, text.split("\n").length - 1) : null}
        />
      );
    case "pdf-text":
    case "document":
      return (
        <>
          {view === "pdf-text" ? (
            <p className="viewer__notice">
              The original PDF is not readable from this replica, so this is its extracted text.
            </p>
          ) : null}
          <ProseView
            text={text}
            outline={data.outline}
            focusExcerpt={focusExcerpt}
            find={find}
            scrollTo={jump ? { title: jump.item.title, nonce: jump.nonce } : null}
          />
        </>
      );
    case "image":
      return data.media?.read ? (
        <SeenPages data={data} place={place} />
      ) : (
        <ImageView documentId={doc.id} name={doc.name} caption={data.content} />
      );
    case "recording":
      return (
        <RecordingView document={doc.id} video={viewerIsVideo(data)} startMs={place?.start_ms ?? null} transcript={data.content} />
      );
    case "link-card":
      return <LinkCardView document={doc.id} startMs={place?.start_ms ?? null} />;
    default:
      return text ? source() : <p className="muted small viewer-pad">This file holds no indexed text.</p>;
  }
}

function viewerIsVideo(data: DocumentContent): boolean {
  return data.media?.kind ? data.media.kind === "video" : data.viewer === "video";
}

function SeenPages({ data, place, below }: { data: DocumentContent; place: MediaPlace | null; below?: ReactNode }) {
  const knowledgeBase = useViewerKnowledgeBase();
  const doc = data.document;
  const record = useQuery({
    queryKey: ["media-record", doc.id, knowledgeBase ?? ""],
    queryFn: () => media.record(doc.id, knowledgeBase),
  });
  if (record.isLoading) return <ViewerLoading label="Loading the pictures…" />;
  const units = record.data?.units ?? [];
  if (!units.some((unit) => unit.still)) return below ?? <ImageView documentId={doc.id} name={doc.name} caption={data.content} />;
  return (
    <>
      <StillPages document={doc.id} units={units} page={place?.page ?? null} boxes={place?.boxes ?? []} caption={data.content} />
      {below}
    </>
  );
}
