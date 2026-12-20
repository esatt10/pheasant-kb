import { ArtifactsPanel, SHOW_ARTIFACTS_EVENT } from "../artifacts/ArtifactsPanel";
import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { DragHandle } from "../browser/DragHandle";
import type { CSSProperties } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";
import type { GraphNode } from "../api/types";
import { ChatPanel } from "../chat/ChatPanel";
import { ModelDialog } from "../chat/ModelDialog";
import { GraphCanvas } from "../graph/LazyGraphCanvas";
import { HorizonControls } from "../graph/HorizonControls";
import { NodeInspector } from "../graph/NodeInspector";
import { GraphLegend } from "../graph/GraphLegend";
import { useHorizonGraph } from "../graph/useHorizonGraph";
import { SourceRail } from "../components/SourceRail";
import { EmptyState } from "../components/EmptyState";
import { PaneResizer } from "../components/PaneResizer";
import { WorkflowPanel } from "../components/WorkflowPanel";
import { colorForNode } from "../graph/graphStyles";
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
  DEFAULT_DEPTH,
  DEFAULT_INNER_WIDTH,
  DEFAULT_PANEL_WIDTH,
  DEFAULT_RAIL_WIDTH,
  PANEL_TAB_LABELS,
  isPanelTab,
  useSession,
} from "../state/session";
import type { BrowserState, PanelTab, TileColumn, TileId, TileLayout } from "../state/session";

type MobileTab = "chat" | "sources";
const PHONE_PANEL_TABS: PanelTab[] = ["graph", "node"];

const DEFAULT_SIDE_STACK = 360;

const SourceBrowser = lazy(() =>
  import("../browser/SourceBrowser").then((module) => ({ default: module.SourceBrowser })),
);

export function Notebook() {
  const [sessionId, setSessionId] = useSessionId();
  const { state, dispatch } = useSession();
  const [showModelDialog, setShowModelDialog] = useState(false);
  const [showWorkflowDialog, setShowWorkflowDialog] = useState(false);
  const layoutRef = useRef<HTMLDivElement>(null);
  const innerRef = useRef<HTMLDivElement>(null);

  const overview = useQuery({
    queryKey: ["overview"],
    queryFn: api.overview,
    refetchInterval: (query) => (query.state.data?.sources?.some((s) => s.syncing) ? 1500 : false),
  });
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

  const centerId = state.centerId ?? overview.data?.knowledge_base ?? null;

  const { graph, isLoading, isFetching, mode } = useHorizonGraph({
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

  const citedIds = useMemo(
    () => (state.answer?.citations ?? []).filter((c) => c.node_id).map((c) => c.node_id as string),
    [state.answer],
  );

  const centerLabel = useMemo(() => {
    if (!centerId) return null;
    return labelOf(nodeById.get(centerId), centerId);
  }, [centerId, nodeById]);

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
  const [mobileTab, setMobileTab] = useState<MobileTab>(() => state.browser.open ? "sources" : "chat");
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
    if (!compact) return;
    const show = () => navigate(artifactId ? `/artifacts?artifact=${encodeURIComponent(artifactId)}` : "/artifacts");
    window.addEventListener(SHOW_ARTIFACTS_EVENT, show);
    return () => window.removeEventListener(SHOW_ARTIFACTS_EVENT, show);
  }, [compact, navigate, artifactId]);

  const showInGraph = useCallback(
    (nodeId: string) => {
      dispatch({ type: "center-node", nodeId });
      if (compact) {
        navigate("/graph");
        return;
      }
      dispatch({ type: "open-tab", tab: "graph" });
    },
    [dispatch, compact, navigate],
  );

  const hasContent = overview.data?.has_content ?? false;
  const contentKnown = overview.data !== undefined;
  const browserOpen = state.browser.open;

  const hosts = useTileHosts();
  const [dragging, setDragging] = useState<TileId | null>(null);
  const [dockDrop, setDockDrop] = useState<{ before: PanelTab | null } | null>(null);
  const [narrowRailOpen, setNarrowRailOpen] = useState(false);
  const layout = useMemo<TileLayout>(() => {
    if (compact) return { left: [], inner: [], center: [mobileTab === "chat" ? "chat" : browserOpen ? "taxonomy" : "sources"], right: [] };
    if (!narrow) return state.tiles;
    const left = state.tiles.left.filter((tile) => tile !== "sources");
    return {
      left: [],
      inner: [],
      center: ["sources", ...left, ...state.tiles.inner, ...state.tiles.center],
      right: state.tiles.right,
    };
  }, [state.tiles, narrow, compact, mobileTab, browserOpen]);
  const railCollapsed = compact ? false : narrow ? !narrowRailOpen : state.railCollapsed;

  const browserKey = `${browserOpen}|${state.browser.source}|${state.browser.path}|${state.browser.file?.path ?? ""}|${state.browser.reveal ?? 0}`;
  const lastBrowserKey = useRef(browserKey);
  useEffect(() => {
    if (lastBrowserKey.current === browserKey) return;
    lastBrowserKey.current = browserKey;
    if (browserOpen) setMobileTab("sources");
  }, [browserKey, browserOpen]);

  const groupTabs: PanelTab[] = compact ? PHONE_PANEL_TABS : state.docked;
  const isDocked = (tab: PanelTab) => groupTabs.includes(tab);
  const activeTab: PanelTab | undefined =
    groupTabs.includes(state.panelTab) && (state.panelTab !== "taxonomy" || browserOpen)
      ? state.panelTab
      : (groupTabs.find((tab) => tab !== "taxonomy" || browserOpen) ?? groupTabs[0]);
  const taxonomyInPanel = !compact && browserOpen && activeTab === "taxonomy"
    && !state.panelCollapsed && Object.values(layout).some((column) => column.includes("panel"));
  const lastUtilityTab = useRef<PanelTab>("artifacts");
  useEffect(() => {
    if (!compact && activeTab && activeTab !== "taxonomy") lastUtilityTab.current = activeTab;
  }, [activeTab, compact]);

  if (overview.isSuccess && !hasContent && !browserOpen) {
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
  const tabSpec = (tab: Exclude<PanelTab, "taxonomy">): TileSpec => ({
    id: tab,
    title: PANEL_TAB_LABELS[tab],
    visible: true,
    collapsed: compact ? false : Boolean(state.tabCollapsed[tab]),
    onToggle: () => dispatch({ type: "toggle-tab-collapsed", tab }),
    host: hosts[tab],
    onDock: dock(tab),
  });

  const specs: Record<TileId, TileSpec> = {
    sources: {
      id: "sources",
      title: "Sources",
      visible: !taxonomyInPanel,
      collapsed: railCollapsed,
      onToggle: () =>
        narrow ? setNarrowRailOpen((open) => !open) : dispatch({ type: "toggle-rail" }),
      host: hosts.sources,
      subtitle: state.sourceFilter ?? undefined,
    },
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
        <button
          type="button"
          className="btn btn--small btn--icon btn--ghost"
          onClick={() => dispatch({ type: "close-browser" })}
          aria-label="Close the source browser"
          title="Close"
        >
          ✕
        </button>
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
    panel: {
      id: "panel",
      title: groupTabs.map((tab) => PANEL_TAB_LABELS[tab]).join(" · "),
      visible: groupTabs.length > 0,
      collapsed: compact ? false : state.panelCollapsed,
      onToggle: () => dispatch({ type: "toggle-panel" }),
      host: hosts.panel,
    },
    graph: tabSpec("graph"),
    node: tabSpec("node"),
    artifacts: tabSpec("artifacts"),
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
  const selectTab = (tab: PanelTab) =>
    tab === "taxonomy" && !browserOpen
      ? dispatch({ type: "open-browser", source: state.sourceFilter ?? null, path: "", within: true })
      : dispatch({ type: "open-tab", tab });
  const dragValue = {
    dragging,
    setDragging,
    move: (tile: TileId, column: TileColumn, before: TileId | null) =>
      dispatch({ type: "move-tile", tile, column, before }),
    reset: () => dispatch({ type: "reset-tiles" }),
    columns,
  };

  const tabBody = (tab: Exclude<PanelTab, "taxonomy">) => {
    if (tab === "artifacts")
      return (
        <div className="pane__body">
          <ArtifactsPanel
            selectedId={state.artifactId}
            onSelect={(id) => dispatch({ type: "open-artifact", id })}
          />
        </div>
      );
    if (tab === "graph")
      return (
        <>
            <div className="graph-pane__body">
              <div className="graph-overlay">
                <HorizonControls
                  mode={mode}
                  depth={state.depth}
                  centerLabel={centerLabel}
                  surfacedCount={state.surfacedIds.length}
                  nodeCount={graph.nodes.length}
                  truncated={Boolean(graph.truncated)}
                  busy={isFetching}
                  dirty={
                    state.selectedId !== null ||
                    state.centerId !== null ||
                    state.surfacedIds.length > 0 ||
                    state.showAll ||
                    state.depth !== DEFAULT_DEPTH
                  }
                  layout={state.layout}
                  onLayout={(layout) => dispatch({ type: "set-layout", layout })}
                  onDepth={(depth) => dispatch({ type: "set-depth", depth })}
                  onShowAll={(value) => dispatch({ type: "show-all", value })}
                  onClearAnswerFilter={() => dispatch({ type: "clear-answer-filter" })}
                  onClear={() => dispatch({ type: "clear-view" })}
                />
              </div>
              {isLoading ? (
                <div className="centered muted">
                  <span className="spinner" />
                </div>
              ) : !contentKnown ? (
                <div className="centered muted small">Waiting for the knowledge base to answer…</div>
              ) : graph.nodes.length === 0 ? (
                <div className="centered muted small">
                  Nothing within {state.depth} layers of here. Widen the depth, or show all.
                </div>
              ) : (
                <GraphCanvas
                  nodes={graph.nodes}
                  links={graph.links}
                  depths={graph.depths}
                  selectedId={state.selectedId}
                  focusIds={state.focusIds}
                  citedIds={citedIds}
                  layoutName={state.layout}
                  spacing={1}
                  shapeAlgorithm="node_type"
                  onSelect={(id) => dispatch({ type: "select-node", nodeId: id })}
                  onRecenter={(id) => dispatch({ type: "center-node", nodeId: id })}
                />
              )}
              {state.selectedId && groupTabs.includes("node") ? (
                <SelectedNodeCard
                  node={nodeById.get(state.selectedId)}
                  nodeId={state.selectedId}
                  onDetails={() => dispatch({ type: "open-tab", tab: "node" })}
                  onCenter={() =>
                    state.selectedId && dispatch({ type: "center-node", nodeId: state.selectedId })
                  }
                  onClose={() => dispatch({ type: "select-node", nodeId: null })}
                />
              ) : null}
            </div>
            <GraphLegend
              counts={overview.data?.node_counts ?? {}}
              hidden={state.hiddenTypes}
              onToggle={(nodeType) => dispatch({ type: "toggle-type", nodeType })}
            />
        </>
      );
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
                dispatch({ type: "open-tab", tab: "graph" });
              }}
              onPivot={focusNode}
              onOpenFile={(source, path) => dispatch({ type: "open-file", file: { source, path } })}
            />
          </div>
    );
  };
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
      className={`notebook${dragging ? " notebook--dragging" : ""}${compact ? " notebook--tabs" : ""}`}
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
      {compact ? (
        <nav className="nb-tabs" role="tablist" aria-label="Notebook sections">
          {(
            [
              ["chat", "Chat"],
              ["sources", "Sources"],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={mobileTab === id}
              className={`nb-tabs__tab${mobileTab === id ? " nb-tabs__tab--active" : ""}`}
              onClick={() => setMobileTab(id)}
            >
              {label}
              {id === "sources" && (state.sourceFilter || state.alsoSources.length) ? (
                <span className="nb-tabs__dot" aria-label="(filtered)" />
              ) : null}
            </button>
          ))}
        </nav>
      ) : null}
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

      {specs.sources.visible && !railCollapsed && placed.has("sources")
        ? createPortal(
            <TileScope spec={specs.sources}>
              <aside className="pane pane--rail">
                <SourceRail
                  waiting={!contentKnown}
                  sources={overview.data?.sources ?? []}
                  selected={state.sourceFilter}
                  selectedType={state.sourceTypeFilter}
                  onSelect={(source) => {
                    dispatch({ type: "filter-source", source });
                    if (compact) setMobileTab("chat");
                    else if (narrow) setNarrowRailOpen(false);
                  }}
                  alsoSelected={state.alsoSources}
                  onToggle={(source) => dispatch({ type: "toggle-source", source })}
                  onSelectType={(sourceType) => dispatch({ type: "filter-source-type", sourceType })}
                  onChanged={() => overview.refetch()}
                  onBrowse={(source) => dispatch({ type: "open-browser", source, path: "" })}
                />
              </aside>
            </TileScope>,
            hosts.sources,
          )
        : null}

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
                <SourceBrowser onAsk={askInChat} onShowInGraph={showInGraph} />
              </Suspense>
            </TileScope>,
            hosts.taxonomy,
          )
        : null}

      {createPortal(
        <TileScope spec={specs.chat}>
          <section className="pane pane--main">
            <header className="pane__header">
              <TileGrip />
              <span className="pane__title">Chat</span>
              <div className="pane__actions">
                {compact ? null : (
                  <button
                    type="button"
                    className="btn btn--small"
                    onClick={() => {
                      if (taxonomyInPanel) {
                        const previous = groupTabs.includes(lastUtilityTab.current)
                          ? lastUtilityTab.current : groupTabs.find((tab) => tab !== "taxonomy");
                        if (previous) dispatch({ type: "open-tab", tab: previous });
                        else dispatch({ type: "close-browser" });
                      } else {
                        selectTab("taxonomy");
                      }
                    }}
                    title={taxonomyInPanel ? "Return to source selection" : "Browse folders and files (or type @taxonomy)"}
                  >
                    {taxonomyInPanel ? "Show sources" : "Taxonomy"}
                  </button>
                )}
                {state.turns.length > 0 ? (
                  <button
                    className="btn btn--small"
                    onClick={() => dispatch({ type: "new-conversation" })}
                    title="Clear this thread and start fresh"
                  >
                    {compact ? "New chat" : "New conversation"}
                  </button>
                ) : null}
                <button
                  className="btn btn--small"
                  onClick={() => setShowWorkflowDialog(true)}
                  title="Choose how questions are answered"
                >
                  {state.workflow ?? "Workflow"}
                </button>
                <button
                  className="btn btn--small"
                  onClick={() => setShowModelDialog(true)}
                  title="Connect an LLM to synthesize answers"
                >
                  {status.data?.ready ? (compact ? "Model ✓" : "Model connected") : compact ? "Model" : "Connect model"}
                </button>
                <TileFold />
              </div>
            </header>
            <div className="pane__body" style={{ overflow: "hidden" }}>
              <ChatPanel
                status={status.data}
                sessionId={sessionId}
                hasContent={hasContent}
                contentKnown={contentKnown}
                onCitationClick={focusNode}
                onConnectModel={() => setShowModelDialog(true)}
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
                    <button
                      type="button"
                      className="btn btn--small btn--icon btn--ghost panel__popout"
                      onClick={() => dispatch({ type: "undock-tab", tab: activeTab })}
                      aria-label={`Open ${PANEL_TAB_LABELS[activeTab]} as its own tile`}
                      title={`Open ${PANEL_TAB_LABELS[activeTab]} as its own tile (or drag its tab to any column)`}
                    >
                      ⧉
                    </button>
                  )}
                  <TileFold />
                </header>
                <TileSlot host={hosts[activeTab]} className="panel__slot" />
              </aside>
            </TileScope>,
            hosts.panel,
          )
        : null}

      {(["graph", "node", "artifacts"] as const).map((tab) =>
        tabShown(tab)
          ? createPortal(
              <TileScope key={tab} spec={specs[tab]}>
                {isDocked(tab) ? (
                  <div className="panel-tab">{tabBody(tab)}</div>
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
                    {tabBody(tab)}
                  </section>
                )}
              </TileScope>,
              hosts[tab],
              tab,
            )
          : null,
      )}

      {showWorkflowDialog ? (
        <div className="modal-scrim" onClick={() => setShowWorkflowDialog(false)}>
          <div className="modal" onClick={(event) => event.stopPropagation()}>
            <header className="modal__header">
              <h2>How questions are answered</h2>
              <button
                className="btn btn--ghost btn--icon"
                onClick={() => setShowWorkflowDialog(false)}
                aria-label="Close"
              >
                ✕
              </button>
            </header>
            <WorkflowPanel
              selected={state.workflow}
              onSelect={(workflow) => dispatch({ type: "set-workflow", workflow })}
            />
            <div className="modal__footer">
              <button className="btn btn--primary" onClick={() => setShowWorkflowDialog(false)}>
                Done
              </button>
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

function SelectedNodeCard({
  node,
  nodeId,
  onDetails,
  onCenter,
  onClose,
}: {
  node: GraphNode | undefined;
  nodeId: string;
  onDetails: () => void;
  onCenter: () => void;
  onClose: () => void;
}) {
  const type = node?.type ?? "node";
  return (
    <div className="selected-node-card" role="status" aria-live="polite">
      <span className="dot" style={{ background: colorForNode(type) }} />
      <div className="selected-node-card__text">
        <span className="selected-node-card__label" title={nodeId}>
          {labelOf(node, nodeId)}
        </span>
        <span className="selected-node-card__type">{type.replace(/_/g, " ")}</span>
      </div>
      <button type="button" className="btn btn--small btn--primary" onClick={onDetails}>
        Details
      </button>
      <button type="button" className="btn btn--small" onClick={onCenter} title="Explore around this node">
        Center
      </button>
      <button
        type="button"
        className="btn btn--ghost btn--icon btn--small"
        onClick={onClose}
        aria-label="Clear the selection"
      >
        ✕
      </button>
    </div>
  );
}

function labelOf(node: GraphNode | undefined, fallback: string): string {
  const label = node?.label ?? fallback;
  return label.length > 40 ? `…${label.slice(label.length - 39)}` : label;
}
