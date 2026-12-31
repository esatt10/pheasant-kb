import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import type { CSSProperties, KeyboardEvent } from "react";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, getActiveKnowledgeBase, onApiAuthChanged } from "../api/client";
import type { BrowseFile, BrowseFolder, BrowseResponse, FileQuality } from "../api/types";
import { HealthPill, healthClass } from "./HealthPill";
import { DEFAULT_TREE_WIDTH, useSession } from "../state/session";
import { TileDock, TileFold, TileGrip } from "../components/Tiles";
import { useUiExtensions } from "../extensions";
import { ArchivedList } from "./ArchivedList";
import { DragHandle } from "./DragHandle";
import { ExportButton } from "./ExportButton";
import { PastPagesButton } from "./PastPages";
import { FolderMark } from "./FolderMark";
import { builderFolderLink } from "./builderLink";
import { RemoveButton } from "./RemoveButton";
import { MoreButton } from "./MoreButton";
import { sourceLabel } from "../util/sourceLabel";
import { ScopeToggle } from "./ScopeToggle";
import { SourceLevel, type SourceListing } from "./SourceLevel";
import { FileViewer } from "./FileViewer";
import { fileIcon, formatBytes } from "./fileIcons";
import { Button, TextInput } from "../components/form";
import { FloatingButton } from "../shell/Floating";

const PAGE_SIZE = 200;

export function SourceBrowser({
  sourceListing,
  onAsk,
  onShowInGraph,
  fullScreen = false,
  onToggleFullScreen,
  onBackToChat,
}: {
  sourceListing: SourceListing;
  onAsk: (text: string) => void;
  onShowInGraph: (nodeId: string) => void;
  fullScreen?: boolean;
  onToggleFullScreen?: () => void;
  onBackToChat?: () => void;
}) {
  const { state, dispatch } = useSession();
  const { browser, browserCollapsed, browserTreeWidth } = state;
  const bodyRef = useRef<HTMLDivElement>(null);
  const [filter, setFilter] = useState("");
  const [actions, setActions] = useState(false);
  const sourceExtensions = useUiExtensions().flatMap((entry) => entry.sources ?? []);
  const sources = useQuery({
    queryKey: ["sources"], queryFn: api.sources,
    enabled: browser.open && !browserCollapsed && Boolean(browser.source && browser.path)
      && sourceExtensions.some((entry) => entry.FolderDetails !== undefined),
  });
  const source = sources.data?.find((entry) => entry.name === browser.source);
  const FolderDetails = sourceExtensions.find((entry) => entry.type === source?.type)?.FolderDetails;

  const listing = useInfiniteQuery({
    queryKey: browser.source ? ["browse", browser.source, browser.path] : ["source-rail-summary"],
    queryFn: ({ pageParam }) =>
      api.browse({ source: browser.source, path: browser.path, offset: pageParam, limit: PAGE_SIZE }),
    initialPageParam: 0,
    getNextPageParam: (last: BrowseResponse) =>
      last.page.has_more ? last.page.offset + last.page.returned : undefined,
    enabled: browser.open && !browserCollapsed,
  });

  const client = useQueryClient();
  useEffect(() => onApiAuthChanged(() => {
    void client.resetQueries({ queryKey: ["source-rail-summary"] });
  }), [client]);

  const first = listing.data?.pages[0];
  const emptySourceRoot = browser.source && !browser.path
    && (first?.totals.documents === 0 || listing.isError);
  const atSources = !browser.source;
  const registered = new Set(sourceListing.sources.map((entry) => entry.name));
  const folders = (first?.directories ?? []).filter(
    (folder) => !atSources || (!sourceListing.waiting && !registered.has(folder.source ?? folder.name)),
  );
  const files = useMemo(() => listing.data?.pages.flatMap((page) => page.files) ?? [], [listing.data]);
  const needle = filter.trim().toLowerCase();
  const shownFolders = needle ? folders.filter((f) => f.name.toLowerCase().includes(needle)) : folders;
  const shownFiles = needle ? files.filter((f) => f.name.toLowerCase().includes(needle)) : files;

  useEffect(() => setFilter(""), [browser.source, browser.path, browser.reveal]);
  useEffect(() => setActions(false), [browser.source, browser.path, browser.file]);

  const sectionRef = useRef<HTMLElement>(null);
  const revealed = useRef<number | undefined>(undefined);
  useEffect(() => {
    if (!browser.reveal || revealed.current === browser.reveal || !listing.isSuccess) return;
    revealed.current = browser.reveal;
    sectionRef.current?.scrollIntoView({ block: "nearest" });
    sectionRef.current?.querySelector(".browser-row--active")?.scrollIntoView({ block: "nearest" });
  }, [browser.reveal, listing.isSuccess, files]);

  const go = (source: string | null, path: string) => {
    setFilter("");
    dispatch({ type: "open-browser", source, path, within: true });
  };
  const up = () => {
    if (!browser.source) return;
    if (!browser.path) go(null, "");
    else go(browser.source, browser.path.includes("/") ? browser.path.slice(0, browser.path.lastIndexOf("/")) : "");
  };
  const openFolder = (folder: BrowseFolder) =>
    folder.source && !browser.source ? go(folder.source, "") : go(browser.source, folder.path);
  const openFile = (file: BrowseFile) => {
    if (!browser.source || file.id === null) return;
    dispatch({ type: "open-file", file: { source: browser.source, path: file.path }, within: true });
  };

  const scopes = (source: string | null | undefined, path: string) =>
    path
      ? state.pathScope?.source === source && state.pathScope?.path === path
      : !state.pathScope && Boolean(source) && state.sourceFilter === source && !browser.source;

  const title = browser.source ? [browser.source, ...browser.path.split("/").filter(Boolean)].join(" / ") : "All sources";

  const onListKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const rows = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>(".browser-row, .source-item__select"));
    const index = rows.findIndex((row) => row === document.activeElement);
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const next = rows[Math.max(0, Math.min(rows.length - 1, index + (event.key === "ArrowDown" ? 1 : -1)))];
      next?.focus();
    } else if ((event.key === "ArrowLeft" || event.key === "Backspace") && index >= 0) {
      event.preventDefault();
      up();
    } else if (event.key === "ArrowRight" && index >= 0) {
      event.preventDefault();
      rows[index].click();
    }
  };

  return (
    <section className="pane browser" aria-label="Source browser" ref={sectionRef}>
      <header className={`pane__header browser__header${actions ? " browser__header--open" : ""}${browser.source ? " browser__header--inside" : ""}`}>
        {onBackToChat ? <FloatingButton icon="back" label="Back to chat" text="Chat" onClick={onBackToChat} /> : null}
        <TileGrip />
        <span className="pane__title">Taxonomy</span>
        <nav className="browser__crumbs" aria-label="Folder">
          <Button variant="plain" className="link-button" onClick={() => go(null, "")}>
            All sources
          </Button>
          {(first?.breadcrumbs ?? []).map((crumb) => (
            <span key={`${crumb.source}:${crumb.path}`}>
              <span className="viewer__sep">›</span>
              <Button variant="plain" className="link-button" onClick={() => go(crumb.source, crumb.path)}>
                {crumb.path ? crumb.name : sourceLabel(crumb.name)}
              </Button>
            </span>
          ))}
        </nav>
        {browser.source && !browser.file ? <MoreButton open={actions} label="Folder actions" onToggle={setActions} /> : null}
        <div className="pane__actions">
          {atSources && !sourceListing.readOnly ? (
            <Button variant="primary" size="small" data-permission="sources.manage"
              onClick={sourceListing.onAdd}
              title="Add a folder, repo or URL"
            >
              + Add
            </Button>
          ) : null}
          {browser.source && first?.source === browser.source ? (
            <ScopeToggle source={browser.source} path={first.path} kind="folder" />
          ) : null}
          {browser.source && first?.source === browser.source ? (
            <ExportButton key={`export:${browser.source}/${first.path}`} source={browser.source} path={first.path} />
          ) : null}
          {browser.source && first?.source === browser.source && !first.path ? (
            <PastPagesButton key={`past:${browser.source}`} source={browser.source} />
          ) : null}
          {browser.source && first?.source === browser.source && first.path ? (
            <FolderMark key={`mark:${browser.source}/${first.path}`} source={browser.source} path={first.path} />
          ) : null}
          {browser.source && first?.source === browser.source && first.path && getActiveKnowledgeBase() ? (
            <Link className="small" data-permission="knowledge.build" to={builderFolderLink(getActiveKnowledgeBase(), browser.source, first.path)}>
              Open in Builder
            </Link>
          ) : null}
          {emptySourceRoot && browser.source ? (
            <RemoveButton
              key={`source:${browser.source}`}
              kind="source"
              source={browser.source}
              path=""
              onRemoved={() => go(null, "")}
            />
          ) : browser.source && first?.source === browser.source && first.path ? (
            <RemoveButton
              key={`${browser.source}/${first.path}`}
              kind="folder"
              source={browser.source}
              path={first.path}
              onRemoved={() => go(browser.source, first.path.split("/").slice(0, -1).join("/"))}
            />
          ) : null}
          {onBackToChat ? null : (
          <Button variant="ghost" size="small"
            onClick={() => dispatch({ type: "close-browser" })}
            aria-label="Close the source browser"
            title="Close"
          >
            ✕
          </Button>
          )}
          {onToggleFullScreen ? (
            <Button variant="ghost" size="small"
              onClick={onToggleFullScreen}
              aria-pressed={fullScreen}
              title={fullScreen ? "Return to the Ask layout" : "Give the taxonomy the whole window"}
            >
              {fullScreen ? "Restore" : "Full Screen"}
            </Button>
          ) : null}
          <TileDock />
          <TileFold />
        </div>
      </header>
      <div
        className={`browser__body${browser.file ? " browser__body--file" : ""}`}
        ref={bodyRef}
        style={{ "--tree": `${browserTreeWidth}px` } as CSSProperties}
      >
        <div className="browser__list">
          <div className="browser__tools">
            <Button variant="icon" size="small"
              onClick={up}
              disabled={!browser.source}
              aria-label="Up one folder"
              title="Up one folder (← or Backspace)"
            >
              ↑
            </Button>
            <TextInput
              className="text-input browser__filter"
              value={filter}
              onChange={(event) => setFilter(event.target.value)}
              placeholder={browser.source ? "Filter this folder" : "Filter sources"}
              aria-label={browser.source ? "Filter this folder" : "Filter sources"}
            />
          </div>
          {listing.isLoading && !atSources ? (
            <div className="centered muted small browser__state">
              <span className="spinner" />
            </div>
          ) : listing.isError && !atSources ? (
            <div className="browser__state">
              <p className="error small">{(listing.error as Error).message}</p>
              <Button size="small" onClick={() => go(browser.source, "")}>
                {browser.source ? `Back to the root of ${browser.source}` : "Retry"}
              </Button>
            </div>
          ) : (
            <div
              className={`browser__rows${atSources ? " browser__rows--sources" : ""}`}
              role={atSources ? "group" : "listbox"}
              aria-label={atSources ? "Sources" : "Folders and files"}
              onKeyDown={onListKeyDown}
            >
              {atSources ? (
                <SourceLevel
                  listing={sourceListing}
                  folders={first?.directories ?? []}
                  counted={listing.isSuccess}
                  needle={needle}
                  onOpen={(name) => go(name, "")}
                />
              ) : null}
              {shownFolders.map((folder) => (
                <Button variant="plain"
                  role={atSources ? undefined : "option"}
                  aria-selected={atSources ? undefined : false}
                  key={`d:${folder.source ?? ""}:${folder.path}`}
                  className="browser-row browser-row--folder"
                  onClick={() => openFolder(folder)}
                  title={folder.source && !browser.source ? `Open the ${folder.name} source` : `Open ${folder.path}/`}
                >
                  <span className="browser-row__icon" aria-hidden>
                    {browser.source ? "📁" : "🗃"}
                  </span>
                  <span className="browser-row__name">{folder.name}</span>
                  {scopes(folder.source ?? browser.source, folder.path) ? (
                    <span className="browser-row__scope" title="Questions are answered only from here">
                      ⌖
                    </span>
                  ) : null}
                  {folder.source_type ? <span className="pill">{folder.source_type}</span> : null}
                  <HealthPill health={folder.health} />
                  <span className="browser-row__count" title={`${folder.documents} documents beneath`}>
                    {folder.documents.toLocaleString()}
                  </span>
                  <span className="browser-row__chevron" aria-hidden>
                    ›
                  </span>
                </Button>
              ))}
              {shownFiles.map((file) => {
                const active = browser.file?.source === browser.source && browser.file?.path === file.path;
                return (
                  <Button variant="plain"
                    role="option"
                    aria-selected={active}
                    key={`f:${file.id ?? file.path}`}
                    className={`browser-row browser-row--file${active ? " browser-row--active" : ""}${
                      file.id === null ? " browser-row--unread" : ""
                    }`}
                    onClick={() => openFile(file)}
                    aria-disabled={file.id === null}
                    title={qualityTitle(file)}
                  >
                    <span className="browser-row__icon" aria-hidden>
                      {file.viewer ? fileIcon(file.viewer) : "⛔"}
                    </span>
                    <span className="browser-row__name">{file.name}</span>
                    <QualityMark quality={file.quality} />
                    {scopes(browser.source, file.path) ? (
                      <span className="browser-row__scope" title="Questions are answered only from this file">
                        ⌖
                      </span>
                    ) : null}
                    {state.excluded.includes(`${browser.source}/${file.path}`) ? (
                      <span className="browser-row__scope browser-row__omitted" title="Left out of every answer">
                        ⊘
                      </span>
                    ) : null}
                    <span className="browser-row__size">{formatBytes(file.size_bytes)}</span>
                  </Button>
                );
              })}
              {!atSources && !shownFolders.length && !shownFiles.length ? (
                <p className="muted small browser__state">
                  {needle ? "Nothing here matches the filter." : "This folder holds nothing indexed."}
                </p>
              ) : null}
              {browser.source ? <ArchivedList source={browser.source} path={browser.path} /> : null}
              {listing.hasNextPage ? (
                <Button size="small"
                  className="browser__more"
                  disabled={listing.isFetchingNextPage}
                  onClick={() => listing.fetchNextPage()}
                >
                  {listing.isFetchingNextPage
                    ? "Loading…"
                    : `Load more files (${((first?.totals.files ?? 0) - files.length).toLocaleString()} left)`}
                </Button>
              ) : null}
            </div>
          )}
          {FolderDetails && source && listing.isSuccess && browser.path && !browser.file ? (
            <FolderDetails key={`${source.name}/${browser.path}`} source={source} path={browser.path} />
          ) : null}
        </div>

        <DragHandle
          axis="x"
          variable="--tree"
          containerRef={bodyRef}
          min={180}
          max={(box) => box.width - 320}
          defaultSize={DEFAULT_TREE_WIDTH}
          label="Resize the folder list"
          onCommit={(width) => dispatch({ type: "set-pane-width", pane: "tree", width })}
        />

        <div className="browser__viewer">
          {browser.file ? (
            <FileViewer
              source={browser.file.source}
              path={browser.file.path}
              chunkId={browser.file.chunkId}
              anchor={browser.file.anchor}
              passage={browser.file.passage}
              highlights={browser.file.highlights}
              awaitIndex={browser.file.awaitIndex}
              asOf={browser.file.asOf}
              place={browser.file.place}
              onClose={() => dispatch({ type: "close-file" })}
              onOpenPath={(path, anchor) =>
                dispatch({ type: "open-file", file: { source: browser.file!.source, path, anchor }, within: true })
              }
              onBrowse={(folder) => go(browser.file!.source, folder)}
              onAsk={onAsk}
              onShowInGraph={onShowInGraph}
            />
          ) : (
            <FolderSummary listing={first} />
          )}
        </div>
      </div>
    </section>
  );
}

function FolderSummary({ listing }: { listing?: BrowseResponse }) {
  if (!listing) return null;
  const { totals } = listing;
  const kinds = new Map<string, number>();
  for (const file of listing.files) {
    if (file.viewer) kinds.set(file.viewer, (kinds.get(file.viewer) ?? 0) + 1);
  }
  return (
    <div className="folder-summary">
      <div className="folder-summary__icon" aria-hidden>
        {listing.source ? "📂" : "🗃"}
      </div>
      <h3>{listing.source ? listing.breadcrumbs[listing.breadcrumbs.length - 1]?.name : "All sources"}</h3>
      <p className="muted">
        {listing.source
          ? `${count(totals.directories, "folder")} · ${count(totals.files, "file")} here · ${count(totals.documents, "document")} beneath`
          : `${count(totals.directories, "source")} · ${count(totals.documents, "document")}`}
      </p>
      {listing.health && listing.health.percent !== null ? (
        <p className={`small ${healthClass(listing.health)}`}>
          {listing.health.percent}% readable
          {listing.health.ok !== undefined
            ? ` · ${listing.health.ok} ok · ${listing.health.warning} warning · ${listing.health.error} error`
            : ""}
        </p>
      ) : null}
      {kinds.size ? (
        <div className="folder-summary__kinds">
          {[...kinds.entries()]
            .sort((a, b) => b[1] - a[1])
            .map(([kind, count]) => (
              <span className="pill" key={kind}>
                {fileIcon(kind)} {kind} · {count}
              </span>
            ))}
        </div>
      ) : null}
      <p className="muted small">
        {listing.source ? "Select a file to open it here." : "Tick the sources to ask, or open one to walk its folders."}
      </p>
    </div>
  );
}

function QualityMark({ quality }: { quality?: FileQuality }) {
  if (!quality || quality.status === "ok") return null;
  return (
    <span
      className={`browser-row__quality ${quality.status === "error" ? "error" : "source-status--partial"}`}
      aria-label={quality.flags.map((flag) => flag.code).join(", ")}
    >
      {quality.status === "error" ? "✕" : "⚠"}
    </span>
  );
}

function qualityTitle(file: BrowseFile): string {
  const reasons = (file.quality?.flags ?? []).map((flag) => `${flag.code}: ${flag.reason}`);
  return [file.url ?? file.path, ...reasons].join("\n");
}

function count(n: number, noun: string): string {
  return `${n.toLocaleString()} ${noun}${n === 1 ? "" : "s"}`;
}
