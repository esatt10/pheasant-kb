import { SHOW_ARTIFACTS_EVENT } from "../artifacts/ArtifactsPanel";
import { SHOW_DRAFT_EVENT } from "../drafts/open";
import { Button, serviceErrorMessage } from "../components/form";
import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { awaitingFirstAnswer, pollWhile } from "../api/polling";
import { useActiveKnowledgeBase } from "../api/activeKnowledgeBase";
import type { Overview } from "../api/types";
import { isComposed } from "../sources/composed";
import { createPortal } from "react-dom";
import { DragHandle } from "../browser/DragHandle";
import type { CSSProperties } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";
import { ChatPanel } from "../chat/ChatPanel";
import { ModelDialog } from "../chat/ModelDialog";
import { NodeInspector } from "../graph/NodeInspector";
import { useHorizonGraph } from "../graph/useHorizonGraph";
import { QuickAdd } from "../components/QuickAdd";
import { EmptyState } from "../components/EmptyState";
import { PaneResizer } from "../components/PaneResizer";
import { WorkflowPanel } from "../components/WorkflowPanel";
import { useSessionId } from "../hooks/useSessionId";
import {
  TileColumnView,
  TileDock,
  TileDragProvider,
  TileFold,
  TileGrip,
  TileScope,
  TileSlot,
  isTileDrag,
  tileDragProps,
  useMediaQuery,
  useTileHosts,
} from "../components/Tiles";
import type { TileSpec } from "../components/Tiles";
import {
  DEFAULT_BROWSER_HEIGHT,
  DEFAULT_INNER_WIDTH,
  DEFAULT_PANEL_WIDTH,
  DEFAULT_RAIL_WIDTH,
  PANEL_TAB_LABELS,
  isPanelTab,
  useSession,
} from "../state/session";
import type { BrowserState, PanelTab, TileColumn, TileId, TileLayout } from "../state/session";

type MobileTab = "chat" | "taxonomy" | "draft";
const PHONE_PANEL_TABS: PanelTab[] = ["node"];

const DEFAULT_SIDE_STACK = 360;

const SourceBrowser = lazy(() =>
  import("../browser/SourceBrowser").then((module) => ({ default: module.SourceBrowser })),
);

const DraftPane = lazy(() => import("../drafts/DraftPane").then((module) => ({ default: module.DraftPane })));

export function Notebook() {
  const [sessionId, setSessionId] = useSessionId();
  const { state, dispatch } = useSession();
  const queryClient = useQueryClient();
  const [adding, setAdding] = useState(false);
  const [showModelDialog, setShowModelDialog] = useState(false);
  const [showWorkflowDialog, setShowWorkflowDialog] = useState(false);
  const layoutRef = useRef<HTMLDivElement>(null);
  const innerRef = useRef<HTMLDivElement>(null);

  const overview = useQuery({
    queryKey: ["overview"],
    queryFn: api.overview,
    refetchInterval: pollWhile<Overview>((data) => (data?.sources?.some((s) => s.syncing) ? 1500 : false)),
  });
  const active = useActiveKnowledgeBase();
  const composed = isComposed(active.entry);
  useEffect(() => {
    if (!overview.data) return;
    if (state.sourceFilter && !overview.data.sources.some((s) => s.name === state.sourceFilter)) {
      dispatch({ type: "filter-source", source: null });
    }
    for (const name of state.alsoSources) {
      if (!overview.data.sources.some((s) => s.name === name)) {
        dispatch({ type: "toggle-source", source: name });
      }
    }
    if (
      state.sourceTypeFilter &&
      !overview.data.sources.some((s) => s.type === state.sourceTypeFilter)
    ) {
      dispatch({ type: "filter-source-type", sourceType: null });
    }
  }, [overview.data, state.sourceFilter, state.alsoSources, state.sourceTypeFilter, dispatch]);
  const status = useQuery({
    queryKey: ["assistant-status", sessionId],
    queryFn: () => api.assistantStatus(sessionId),
  });

  const centerId = state.centerId ?? (composed ? null : (overview.data?.knowledge_base ?? null));

  const { graph } = useHorizonGraph({
    centerId,
    depth: state.depth,
    showAll: state.showAll,
    surfacedIds: state.surfacedIds,
    hiddenTypes: state.hiddenTypes,
    sourceFilter: state.sourceFilter,
    selectedId: state.selectedId,
    enabled: overview.isSuccess,
  });

  const nodeById = useMemo(
    () => new Map(graph.nodes.map((node) => [node.id, node])),
    [graph.nodes],
  );

  const focusNode = useCallback(
    (nodeId: string | undefined) => {
      if (!nodeId) return;
      dispatch({ type: "open-tab", tab: "node" });
      if (nodeById.has(nodeId)) dispatch({ type: "select-node", nodeId });
      else dispatch({ type: "center-node", nodeId });
    },
    [dispatch, nodeById],
  );

  const narrow = useMediaQuery("(max-width: 1180px)");
  const compact = useMediaQuery("(max-width: 860px)");
  const [mobileTab, setMobileTab] = useState<MobileTab>(() => (state.draftInFront && state.draftId ? "draft" : state.browser.open && state.browser.source ? "taxonomy" : "chat"));
  const [taxonomyFull, setTaxonomyFull] = useState(false);
  const navigate = useNavigate();

  const askInChat = useCallback(
    (text: string) => {
      setMobileTab("chat");
      if (state.chatCollapsed) dispatch({ type: "toggle-chat-collapsed" });
      dispatch({ type: "set-draft", text: `${text} ` });
      window.setTimeout(() => document.querySelector<HTMLTextAreaElement>(".composer textarea")?.focus(), 0);
    },
    [dispatch, state.chatCollapsed],
  );

  const artifactId = state.artifactId;
  useEffect(() => {
    const show = () => navigate(artifactId ? `/artifacts?artifact=${encodeURIComponent(artifactId)}` : "/artifacts");
    window.addEventListener(SHOW_ARTIFACTS_EVENT, show);
    return () => window.removeEventListener(SHOW_ARTIFACTS_EVENT, show);
  }, [navigate, artifactId]);

  const showInGraph = useCallback(
    (nodeId: string) => navigate(`/graph?center=${encodeURIComponent(nodeId)}`),
    [navigate],
  );

  const hasContent = overview.data?.has_content ?? false;
  const contentKnown = overview.data !== undefined;
  const contentError = overview.isError ? serviceErrorMessage(overview.error, "The knowledge base did not answer.") : null;
  const browserOpen = state.browser.open;

  const hosts = useTileHosts();
  const [dragging, setDragging] = useState<TileId | null>(null);
  const [dockDrop, setDockDrop] = useState<{ before: PanelTab | null } | null>(null);
  const phoneTile: TileId =
    mobileTab === "taxonomy" && browserOpen ? "taxonomy" : mobileTab === "draft" && state.draftId ? "draft" : "chat";
  const layout = useMemo<TileLayout>(() => {
    if (compact) return { left: [], inner: [], center: [phoneTile], right: [] };
    if (!narrow) return state.tiles;
    return {
      left: [],
      inner: [],
      center: [...state.tiles.left, ...state.tiles.inner, ...state.tiles.center],
      right: state.tiles.right,
    };
  }, [state.tiles, narrow, compact, phoneTile]);

  const browserKey = `${browserOpen}|${state.browser.source}|${state.browser.path}|${state.browser.file?.path ?? ""}|${state.browser.reveal ?? 0}`;
  const lastBrowserKey = useRef(browserKey);
  useEffect(() => {
    if (lastBrowserKey.current === browserKey) return;
    lastBrowserKey.current = browserKey;
    if (browserOpen) setMobileTab("taxonomy");
  }, [browserKey, browserOpen]);
  useEffect(() => {
    if (!browserOpen && mobileTab === "taxonomy") setMobileTab("chat");
  }, [browserOpen, mobileTab]);

  const draftId = state.draftId;
  const lastDraftId = useRef(draftId);
  useEffect(() => {
    if (lastDraftId.current === draftId) return;
    lastDraftId.current = draftId;
    setMobileTab(draftId ? "draft" : "chat");
  }, [draftId]);
  useEffect(() => {
    if (compact) dispatch({ type: "front-draft", on: mobileTab === "draft" });
  }, [compact, dispatch, mobileTab]);
  useEffect(() => {
    const show = () => setMobileTab("draft");
    window.addEventListener(SHOW_DRAFT_EVENT, show);
    return () => window.removeEventListener(SHOW_DRAFT_EVENT, show);
  }, []);

  const groupTabs: PanelTab[] = compact ? PHONE_PANEL_TABS : state.docked;
  const isDocked = (tab: PanelTab) => groupTabs.includes(tab);
  const activeTab: PanelTab | undefined =
    groupTabs.includes(state.panelTab) && (state.panelTab !== "taxonomy" || browserOpen)
      ? state.panelTab
      : (groupTabs.find((tab) => tab !== "taxonomy" || browserOpen) ?? groupTabs[0]);
  const taxonomyInPanel = !compact && browserOpen && activeTab === "taxonomy"
    && !state.panelCollapsed && Object.values(layout).some((column) => column.includes("panel"));

  if (overview.isSuccess && !hasContent && !(browserOpen && state.browser.source)) {
    return (
      <EmptyState
        overview={overview.data}
        onAdded={() => {
          overview.refetch();
        }}
      />
    );
  }

  const dock = (tab: PanelTab) => (compact || isDocked(tab) ? undefined : () => dispatch({ type: "dock-tab", tab }));
  const tabSpec = (tab: "node"): TileSpec => ({
    id: tab,
    title: PANEL_TAB_LABELS[tab],
    visible: true,
    collapsed: compact ? false : Boolean(state.tabCollapsed[tab]),
    onToggle: () => dispatch({ type: "toggle-tab-collapsed", tab }),
    host: hosts[tab],
    onDock: dock(tab),
  });

  const specs: Record<TileId, TileSpec> = {
    taxonomy: {
      id: "taxonomy",
      title: "Taxonomy",
      visible: browserOpen,
      collapsed: compact ? false : state.browserCollapsed,
      onToggle: () => dispatch({ type: "toggle-browser-collapsed" }),
      host: hosts.taxonomy,
      onDock: dock("taxonomy"),
      subtitle: browserLocation(state.browser),
      stripActions: (
        <Button variant="plain"
          type="button"
          className="btn btn--small btn--icon btn--ghost"
          onClick={() => dispatch({ type: "close-browser" })}
          aria-label="Close the source browser"
          title="Close"
        >
          ✕
        </Button>
      ),
    },
    chat: {
      id: "chat",
      title: "Chat",
      visible: true,
      collapsed: compact ? false : state.chatCollapsed,
      onToggle: () => dispatch({ type: "toggle-chat-collapsed" }),
      host: hosts.chat,
    },
    draft: {
      id: "draft",
      title: "Draft",
      visible: draftId !== null,
      collapsed: compact ? false : state.draftCollapsed,
      onToggle: () => dispatch({ type: "toggle-draft-collapsed" }),
      host: hosts.draft,
    },
    panel: {
      id: "panel",
      title: groupTabs.map((tab) => PANEL_TAB_LABELS[tab]).join(" · "),
      visible: groupTabs.length > 0,
      collapsed: compact ? false : state.panelCollapsed,
      onToggle: () => dispatch({ type: "toggle-panel" }),
      host: hosts.panel,
    },
    node: tabSpec("node"),
  };
  const visibleIds = (column: TileColumn) => layout[column].filter((id) => specs[id].visible);
  const columns = {
    left: visibleIds("left"),
    inner: visibleIds("inner"),
    center: visibleIds("center"),
    right: visibleIds("right"),
  };
  const sideOpen = (column: TileColumn) => columns[column].some((id) => !specs[id].collapsed);
  const placed = new Set<TileId>([...layout.left, ...layout.inner, ...layout.center, ...layout.right]);
  const tabShown = (tab: PanelTab) =>
    isDocked(tab)
      ? placed.has("panel") && !specs.panel.collapsed && activeTab === tab
      : placed.has(tab) && !specs[tab].collapsed && specs[tab].visible;
  const reopenTaxonomy = () =>
    dispatch({ type: "open-browser", source: state.browser.source, path: state.browser.path, within: true });
  const selectTab = (tab: PanelTab) =>
    tab === "taxonomy" && !browserOpen
      ? reopenTaxonomy()
      : dispatch({ type: "open-tab", tab });
  const dragValue = {
    dragging,
    setDragging,
    move: (tile: TileId, column: TileColumn, before: TileId | null) =>
      dispatch({ type: "move-tile", tile, column, before }),
    reset: () => dispatch({ type: "reset-tiles" }),
    columns,
  };

  const tabBody = () => {
    return (
          <div className="pane__body">
            <NodeInspector
              selectedId={state.selectedId}
              nodes={graph.nodes}
              links={graph.links}
              onExpand={(nodeId) => dispatch({ type: "center-node", nodeId })}
              onShowChunks={(nodeId) => {
                if (state.hiddenTypes.includes("chunk")) {
                  dispatch({ type: "toggle-type", nodeType: "chunk" });
                }
                dispatch({ type: "center-node", nodeId });
                navigate(`/graph?center=${encodeURIComponent(nodeId)}`);
              }}
              onPivot={focusNode}
              onOpenFile={(source, path) => dispatch({ type: "open-file", file: { source, path } })}
            />
          </div>
    );
  };
  const fullTaxonomy = !compact && taxonomyFull && browserOpen && tabShown("taxonomy");
  const sideTrack = (column: TileColumn, width: string) =>
    columns[column].length === 0
      ? dragging && !narrow
        ? "44px"
        : "0px"
      : sideOpen(column)
        ? width
        : "44px";
  const stackHeight = (column: TileColumn) =>
    column === "center" ? state.browserHeight : (state.stackHeights[column] ?? DEFAULT_SIDE_STACK);
  const columnView = (column: TileColumn) => (
    <TileColumnView
      column={column}
      tiles={layout[column].map((id) => specs[id])}
      stackHeight={stackHeight(column)}
      defaultStackHeight={column === "center" ? DEFAULT_BROWSER_HEIGHT : DEFAULT_SIDE_STACK}
      onStackHeight={(height) =>
        column === "center"
          ? dispatch({ type: "set-pane-width", pane: "browser", width: height })
          : dispatch({ type: "set-stack-height", column, height })
      }
      spine={column !== "center" && columns[column].length > 0 && !sideOpen(column)}
      columnRef={column === "inner" ? innerRef : undefined}
    />
  );

  return (
    <TileDragProvider value={dragValue}>
    <div
      className={`notebook${dragging ? " notebook--dragging" : ""}${compact ? " notebook--tabs" : ""}${fullTaxonomy ? " notebook--taxonomy-full" : ""}`}
      ref={layoutRef}
      style={
        {
          "--rail": `${state.railWidth}px`,
          "--panel": `${state.panelWidth}px`,
          "--inner": `${state.innerWidth}px`,
          "--nb-left": sideTrack("left", "var(--rail)"),
          "--nb-lgrip": sideOpen("left") ? "8px" : "0px",
          "--nb-inner": sideTrack("inner", "var(--inner)"),
          "--nb-igrip": sideOpen("inner") ? "8px" : "0px",
          "--nb-rgrip": sideOpen("right") ? "8px" : "0px",
          "--nb-right": sideTrack("right", taxonomyInPanel ? "min(var(--panel), 50%)" : "var(--panel)"),
        } as CSSProperties
      }
    >
      {columnView("left")}
      {sideOpen("left") ? (
        <PaneResizer
          variable="--rail"
          edge="left"
          containerRef={layoutRef}
          min={200}
          max={1200}
          defaultWidth={DEFAULT_RAIL_WIDTH}
          label="Resize the left column"
          onCommit={(width) => dispatch({ type: "set-pane-width", pane: "rail", width })}
        />
      ) : null}
      {columnView("inner")}
      {sideOpen("inner") ? (
        <DragHandle
          axis="x"
          variable="--inner"
          containerRef={layoutRef}
          startRef={innerRef}
          min={280}
          max={(box) => box.width - 360}
          defaultSize={DEFAULT_INNER_WIDTH}
          label="Resize the column beside the chat"
          onCommit={(width) => dispatch({ type: "set-pane-width", pane: "inner", width })}
        />
      ) : null}
      {columnView("center")}
      {sideOpen("right") ? (
        <PaneResizer
          variable="--panel"
          edge="right"
          containerRef={layoutRef}
          min={320}
          max={2400}
          defaultWidth={DEFAULT_PANEL_WIDTH}
          label="Resize the right column"
          onCommit={(width) => dispatch({ type: "set-pane-width", pane: "panel", width })}
        />
      ) : null}
      {columnView("right")}

      {browserOpen && (compact ? placed.has("taxonomy") && !specs.taxonomy.collapsed : tabShown("taxonomy"))
        ? createPortal(
            <TileScope spec={specs.taxonomy}>
              <Suspense
                fallback={
                  <section className="pane browser centered muted small">
                    <span className="spinner" />
                  </section>
                }
              >
                <SourceBrowser
                  sourceListing={{
                    sources: overview.data?.sources ?? [],
                    waiting: awaitingFirstAnswer(overview),
                    error: contentError,
                    readOnly: composed,
                    onAdd: () => setAdding(true),
                  }}
                  onAsk={askInChat}
                  onShowInGraph={showInGraph}
                  fullScreen={fullTaxonomy}
                  onBackToChat={compact ? () => setMobileTab("chat") : undefined}
                  onToggleFullScreen={compact ? undefined : () => setTaxonomyFull((value) => !value)}
                />
              </Suspense>
            </TileScope>,
            hosts.taxonomy,
          )
        : null}

      {draftId && placed.has("draft") && !specs.draft.collapsed
        ? createPortal(
            <TileScope spec={specs.draft}>
              <Suspense
                fallback={
                  <section className="pane draft centered muted small">
                    <span className="spinner" />
                  </section>
                }
              >
                <DraftPane
                  id={draftId}
                  sessionId={sessionId}
                  onBackToChat={
                    compact
                      ? () => {
                          setMobileTab("chat");
                          dispatch({ type: "front-draft", on: false });
                        }
                      : undefined
                  }
                />
              </Suspense>
            </TileScope>,
            hosts.draft,
          )
        : null}

      {createPortal(
        <TileScope spec={specs.chat}>
          <section className="pane pane--main">
            <div className="pane__body" style={{ overflow: "hidden" }}>
              <ChatPanel
                status={status.data}
                sessionId={sessionId}
                hasContent={hasContent}
                contentKnown={contentKnown}
                contentError={contentError}
                onCitationClick={focusNode}
                onConnectModel={() => setShowModelDialog(true)}
                onWorkflow={() => setShowWorkflowDialog(true)}
                onTaxonomy={
                  compact
                    ? () => {
                        if (!browserOpen) reopenTaxonomy();
                        setMobileTab("taxonomy");
                      }
                    : browserOpen && tabShown("taxonomy")
                      ? undefined
                      : () => selectTab("taxonomy")
                }
                compact={compact}
              />
            </div>
          </section>
        </TileScope>,
        hosts.chat,
      )}

      {placed.has("panel") && !specs.panel.collapsed && activeTab
        ? createPortal(
            <TileScope spec={specs.panel}>
              <aside className="pane pane--panel">
                <header
                  className={`pane__header panel__bar${dockDrop ? " panel__bar--drop" : ""}`}
                  data-dock-target=""
                  onDragOver={(event) => {
                    if (compact || !isTileDrag(event) || !isPanelTab(dragging)) return;
                    event.preventDefault();
                    event.dataTransfer.dropEffect = "move";
                    const over = (event.target as HTMLElement).closest<HTMLElement>("[data-panel-tab]");
                    const before = (over?.dataset.panelTab as PanelTab | undefined) ?? null;
                    setDockDrop((current) => (current && current.before === before ? current : { before }));
                  }}
                  onDragLeave={(event) => {
                    if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDockDrop(null);
                  }}
                  onDrop={(event) => {
                    setDockDrop(null);
                    if (!isPanelTab(dragging)) return;
                    event.preventDefault();
                    const before = dockDrop?.before;
                    dispatch({ type: "dock-tab", tab: dragging, before: before === dragging ? null : before });
                    setDragging(null);
                  }}
                >
                  <TileGrip />
                  <div className="tabs panel__tabs" role="tablist" aria-label="Panel">
                    {groupTabs.map((tab) => (
                      <div
                        key={tab}
                        role="tab"
                        tabIndex={0}
                        aria-selected={activeTab === tab}
                        data-panel-tab={tab}
                        className={`tab${activeTab === tab ? " active" : ""}${
                          dockDrop?.before === tab && dragging !== tab ? " tab--drop-before" : ""
                        }`}
                        title={compact ? undefined : `${PANEL_TAB_LABELS[tab]} · drag to any column to open it as its own tile`}
                        {...(compact ? {} : tileDragProps(tab, dragValue))}
                        onClick={() => selectTab(tab)}
                        onKeyDown={(event) => {
                          if (event.key === "Enter" || event.key === " ") {
                            event.preventDefault();
                            selectTab(tab);
                          }
                        }}
                      >
                        {PANEL_TAB_LABELS[tab]}
                      </div>
                    ))}
                  </div>
                  {compact ? null : (
                    <Button variant="plain"
                      type="button"
                      className="btn btn--small btn--icon btn--ghost panel__popout"
                      onClick={() => dispatch({ type: "undock-tab", tab: activeTab })}
                      aria-label={`Open ${PANEL_TAB_LABELS[activeTab]} as its own tile`}
                      title={`Open ${PANEL_TAB_LABELS[activeTab]} as its own tile (or drag its tab to any column)`}
                    >
                      ⧉
                    </Button>
                  )}
                  <TileFold />
                </header>
                <TileSlot host={hosts[activeTab]} className="panel__slot" />
              </aside>
            </TileScope>,
            hosts.panel,
          )
        : null}

      {(["node"] as const).map((tab) =>
        tabShown(tab)
          ? createPortal(
              <TileScope key={tab} spec={specs[tab]}>
                {isDocked(tab) ? (
                  <div className="panel-tab">{tabBody()}</div>
                ) : (
                  <section className="pane pane--panel">
                    <header className="pane__header">
                      <TileGrip />
                      <span className="pane__title">{specs[tab].title}</span>
                      <div className="pane__actions">
                        <TileDock />
                        <TileFold />
                      </div>
                    </header>
                    {tabBody()}
                  </section>
                )}
              </TileScope>,
              hosts[tab],
              tab,
            )
          : null,
      )}

      {adding ? (
        <QuickAdd
          onClose={() => setAdding(false)}
          onAdded={() => {
            setAdding(false);
            void overview.refetch();
            void queryClient.invalidateQueries({ queryKey: ["source-rail-summary"] });
          }}
        />
      ) : null}

      {showWorkflowDialog ? (
        <div className="modal-scrim" onClick={() => setShowWorkflowDialog(false)}>
          <div className="modal" onClick={(event) => event.stopPropagation()}>
            <header className="modal__header">
              <h2>How questions are answered</h2>
              <Button variant="plain"
                className="btn btn--ghost btn--icon"
                onClick={() => setShowWorkflowDialog(false)}
                aria-label="Close"
              >
                ✕
              </Button>
            </header>
            <WorkflowPanel
              selected={state.workflow}
              onSelect={(workflow) => dispatch({ type: "set-workflow", workflow })}
            />
            <div className="modal__footer">
              <Button variant="primary" onClick={() => setShowWorkflowDialog(false)}>
                Done
              </Button>
            </div>
          </div>
        </div>
      ) : null}

      {showModelDialog ? (
        <ModelDialog
          status={status.data}
          sessionId={sessionId}
          onSession={(id) => {
            setSessionId(id);
            status.refetch();
          }}
          onClose={() => setShowModelDialog(false)}
        />
      ) : null}
    </div>
    </TileDragProvider>
  );
}

function browserLocation(browser: BrowserState): string {
  const where = browser.source ? [browser.source, ...browser.path.split("/").filter(Boolean)].join(" / ") : "All sources";
  return browser.file ? `${where} · ${browser.file.path.split("/").pop()}` : where;
}
