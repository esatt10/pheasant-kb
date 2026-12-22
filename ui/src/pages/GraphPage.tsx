import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button, TextInput } from "../components/form";
import { useQuery } from "@tanstack/react-query";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api, getActiveKnowledgeBase } from "../api/client";
import type { GraphHub, GraphNode } from "../api/types";
import { GraphCanvas } from "../graph/LazyGraphCanvas";
import type { GraphView } from "../graph/GraphCanvas";
import { GraphControls, type GraphPopover } from "../graph/GraphControls";
import { NodeInspector } from "../graph/NodeInspector";
import { GraphSkeleton, SkeletonRows } from "../components/Skeleton";
import { useMediaQuery } from "../hooks/useMediaQuery";
import { BottomSheet } from "../shell/BottomSheet";
import "../graph/graphPage.css";
import { useHorizonGraph } from "../graph/useHorizonGraph";
import { colorForNode } from "../graph/graphStyles";
import { DEFAULT_DEPTH, useSession } from "../state/session";

const RETIRED_PARAMS = ["mode", "union", "q"];
const ROOT_KEY = "pheasant.graph.root";

function rememberedRoot(): string | null {
  const active = getActiveKnowledgeBase();
  if (active) return active;
  try {
    return localStorage.getItem(ROOT_KEY);
  } catch {
    return null;
  }
}

function rememberRoot(id: string): void {
  if (getActiveKnowledgeBase()) return;
  try {
    localStorage.setItem(ROOT_KEY, id);
  } catch {
  }
}

export function GraphPage() {
  const { state, dispatch } = useSession();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const fromAsk = searchParams.get("from") === "ask";
  const [tab, setTab] = useState<"overview" | "path" | "node">("overview");
  const phone = useMediaQuery("(max-width: 899px)");
  const [panelOpen, setPanelOpen] = useState<boolean>(() => {
    try {
      return !phone && sessionStorage.getItem("pheasant.graph.panel") === "1";
    } catch {
      return false;
    }
  });
  const showPanel = useCallback((open: boolean) => {
    setPanelOpen(open);
    try {
      sessionStorage.setItem("pheasant.graph.panel", open ? "1" : "0");
    } catch {
    }
  }, []);
  const closePanel = useCallback(() => showPanel(false), [showPanel]);
  const [popover, setPopover] = useState<GraphPopover>(null);
  const [covered, setCovered] = useState(0);
  const view = useRef<GraphView>(null);
  const centerParam = searchParams.get("center");
  const retired = RETIRED_PARAMS.some((name) => searchParams.has(name));
  useEffect(() => {
    if (!centerParam && !retired) return;
    if (centerParam) {
      dispatch({ type: "center-node", nodeId: centerParam });
      setTab("node");
      if (!phone) showPanel(true);
    }
    const params = new URLSearchParams(searchParams);
    for (const name of ["center", ...RETIRED_PARAMS]) params.delete(name);
    setSearchParams(params, { replace: true });
  }, [centerParam, retired]);
  const [pathFrom, setPathFrom] = useState("");
  const [pathTo, setPathTo] = useState("");
  const [pathQuery, setPathQuery] = useState<{ from: string; to: string } | null>(null);

  const overview = useQuery({ queryKey: ["overview"], queryFn: api.overview });
  const diagnostics = useQuery({
    queryKey: ["graph-diagnostics"],
    queryFn: () => api.graphDiagnostics(20),
    enabled: tab === "overview" && panelOpen,
    staleTime: 5 * 60_000,
  });

  const root = overview.data?.knowledge_base ?? rememberedRoot();
  useEffect(() => {
    if (overview.data?.knowledge_base) rememberRoot(overview.data.knowledge_base);
  }, [overview.data?.knowledge_base]);
  const centerId = centerParam ?? state.centerId ?? root;
  const { graph, phase, error, refetch, isFetching, mode } = useHorizonGraph({
    centerId,
    depth: state.depth,
    showAll: state.showAll,
    surfacedIds: state.surfacedIds,
    hiddenTypes: state.hiddenTypes,
    sourceFilter: state.sourceFilter,
    selectedId: state.selectedId,
    enabled: centerId !== null || overview.isSuccess,
  });

  const nodeById = useMemo(
    () => new Map(graph.nodes.map((node) => [node.id, node])),
    [graph.nodes],
  );

  const path = useQuery({
    queryKey: ["graph-path", pathQuery?.from, pathQuery?.to],
    queryFn: () => api.graphPath(pathQuery!.from, pathQuery!.to),
    enabled: pathQuery !== null,
    retry: false,
  });

  const centerLabel = centerId ? (nodeById.get(centerId)?.label ?? centerId) : null;

  const panel = (
    <div className="side">
        <div className="tabs graph-page__tabs" role="tablist" aria-label="Graph details">
          {([["overview", "Diagnostics"], ["path", "Path"], ["node", "Node"]] as const).map(([id, label]) => (
            <Button variant="plain" key={id} role="tab" aria-selected={tab === id}
              className={tab === id ? "tab active" : "tab"} onClick={() => setTab(id)}>
              {label}
            </Button>
          ))}
          {phone ? null : (
            <Button variant="plain" className="btn btn--small btn--icon" onClick={closePanel}
              title="Give the graph the whole width" aria-label="Close graph details">
              ›
            </Button>
          )}
        </div>

        {tab === "overview" ? (
          <div className="pane__body pane__body--pad">
            {diagnostics.isLoading ? (
              <SkeletonRows rows={8} label="Counting nodes and edges" />
            ) : diagnostics.isError ? (
              <div className="banner banner--error">{(diagnostics.error as Error).message}</div>
            ) : diagnostics.data ? (
              <>
                <div className="stat-row">
                  <Stat label="Nodes" value={diagnostics.data.total_nodes.toLocaleString()} />
                  <Stat label="Edges" value={diagnostics.data.total_links.toLocaleString()} />
                  <Stat label="Edges/node" value={String(diagnostics.data.density)} />
                </div>

                {diagnostics.data.orphan_count > 0 ? (
                  <div className="banner banner--warn">
                    {diagnostics.data.orphan_count.toLocaleString()} node
                    {diagnostics.data.orphan_count === 1 ? " has" : "s have"} no edges at
                    all. A few is normal; a large share usually means enrichment has
                    not run over a source yet.
                  </div>
                ) : null}

                <h3 className="side__heading">Hubs</h3>
                <p className="muted small">
                  Most-connected nodes. These are what a traversal will pass through;
                  click one to centre the canvas on it.
                </p>
                <div className="hub-list">
                  {diagnostics.data.hubs.map((hub) => (
                    <HubRow
                      key={hub.node_id}
                      hub={hub}
                      onSelect={() => dispatch({ type: "center-node", nodeId: hub.node_id })}
                    />
                  ))}
                </div>

                <h3 className="side__heading">Relationships</h3>
                <Histogram counts={diagnostics.data.edge_types} />

                <h3 className="side__heading">Node types</h3>
                <Histogram counts={diagnostics.data.node_types} colorize />

                <Button size="small"
                  onClick={() => diagnostics.refetch()}
                  disabled={diagnostics.isFetching}
                >
                  {diagnostics.isFetching ? "Refreshing…" : "Refresh"}
                </Button>
              </>
            ) : null}
          </div>
        ) : null}

        {tab === "path" ? (
          <div className="pane__body pane__body--pad">
            <p className="muted small">
              How are two things connected? Edges are followed in both directions —
              relatedness is not a question about which way an import happens to
              point.
            </p>
            <label className="field">
              <span>From node id</span>
              <TextInput
                spellCheck={false}
                value={pathFrom}
                onChange={(event) => setPathFrom(event.target.value)}
                placeholder={state.selectedId ?? "file:docs:README.md:branch=main"}
              />
            </label>
            <Button size="small"
              disabled={!state.selectedId}
              onClick={() => setPathFrom(state.selectedId ?? "")}
            >
              Use selected node
            </Button>
            <label className="field">
              <span>To node id</span>
              <TextInput
                spellCheck={false}
                value={pathTo}
                onChange={(event) => setPathTo(event.target.value)}
              />
            </label>
            <Button variant="primary" size="small"
              disabled={!pathFrom.trim() || !pathTo.trim()}
              onClick={() => setPathQuery({ from: pathFrom.trim(), to: pathTo.trim() })}
            >
              Find path
            </Button>

            {path.isFetching ? <p className="muted small">Searching…</p> : null}
            {path.isError ? (
              <div className="banner banner--error">{(path.error as Error).message}</div>
            ) : null}
            {path.data && !path.data.found ? (
              <div className="banner banner--warn">
                No path within 8 hops. They may be in unconnected parts of the graph.
              </div>
            ) : null}
            {path.data?.found ? (
              <>
                <p className="small">
                  {path.data.hops} hop{path.data.hops === 1 ? "" : "s"}:
                </p>
                <ol className="path-list">
                  {path.data.path.map((node) => (
                    <li key={node.node_id}>
                      <Button variant="plain"
                        className="fact__object"
                        onClick={() =>
                          dispatch({ type: "center-node", nodeId: node.node_id })
                        }
                        title={node.node_id}
                      >
                        <span
                          className="source-dot"
                          style={{
                            background: colorForNode(node.type),
                            borderRadius: "50%",
                          }}
                        />
                        {node.label ?? node.node_id}
                      </Button>
                    </li>
                  ))}
                </ol>
              </>
            ) : null}
          </div>
        ) : null}

        {tab === "node" ? (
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
              }}
              onPivot={(nodeId) => nodeId && dispatch({ type: "select-node", nodeId })}
              onOpenFile={(source, path) => {
                dispatch({ type: "open-file", file: { source, path } });
                navigate("/");
              }}
            />
          </div>
        ) : null}
    </div>
  );

  return (
    <div className={`graph-page${panelOpen && !phone ? " graph-page--panel" : ""}`}>
      <section className="graph-page__canvas" aria-label="Graph">
        {phase === "loading" ? (
          <GraphSkeleton />
        ) : phase === "failed" ? (
          <div className="graph-empty" role="alert">
            <p>{error?.message ?? "The graph could not be read."}</p>
            <Button onClick={() => void refetch()}>Try again</Button>
          </div>
        ) : phase === "empty" ? (
          <div className="graph-empty">
            <p>
              {mode === "all"
                ? "No nodes to show. Add a source, or turn node types back on in the legend."
                : `Nothing within ${state.depth} layer${state.depth === 1 ? "" : "s"} of here.`}
            </p>
            {mode === "all" ? null : <Button onClick={() => dispatch({ type: "show-all", value: true })}>Show the whole graph</Button>}
          </div>
        ) : (
          <GraphCanvas
            view={view}
            coveredBelow={phone && panelOpen ? covered : 0}
            nodes={graph.nodes}
            links={graph.links}
            depths={graph.depths}
            selectedId={state.selectedId}
            focusIds={state.focusIds}
            citedIds={[]}
            layoutName={state.layout}
            spacing={1}
            shapeAlgorithm="node_type"
            onSelect={(id) => {
              dispatch({ type: "select-node", nodeId: id });
              setPopover(null);
              if (id) {
                setTab("node");
                showPanel(true);
              } else if (phone) closePanel();
            }}
            onRecenter={(id) => dispatch({ type: "center-node", nodeId: id })}
          />
        )}
        <GraphControls
          mode={mode}
          depth={state.depth}
          centerLabel={centerLabel}
          surfacedCount={state.surfacedIds.length}
          nodes={graph.nodes}
          loading={phase === "loading"}
          refreshing={isFetching}
          truncated={Boolean(graph.truncated)}
          dirty={
            state.selectedId !== null ||
            state.centerId !== null ||
            state.surfacedIds.length > 0 ||
            state.showAll ||
            state.depth !== DEFAULT_DEPTH
          }
          layout={state.layout}
          counts={overview.data?.node_counts ?? {}}
          hiddenTypes={state.hiddenTypes}
          panelOpen={panelOpen}
          sheetOpen={phone && panelOpen}
          popover={popover}
          onPopover={setPopover}
          onBack={fromAsk ? () => navigate("/") : undefined}
          onLayout={(layout) => dispatch({ type: "set-layout", layout })}
          onDepth={(depth) => dispatch({ type: "set-depth", depth })}
          onShowAll={(value) => dispatch({ type: "show-all", value })}
          onToggleType={(nodeType) => dispatch({ type: "toggle-type", nodeType })}
          onClearAnswerFilter={() => dispatch({ type: "clear-answer-filter" })}
          onClear={() => dispatch({ type: "clear-view" })}
          onFit={() => view.current?.fit()}
          onZoom={(factor) => view.current?.zoomBy(factor)}
          onPanel={() => { setPopover(null); showPanel(!panelOpen); }}
          onFind={(nodeId) => {
            dispatch({ type: "center-node", nodeId });
            setTab("node");
            showPanel(true);
          }}
        />
        {phone && panelOpen ? (
          <BottomSheet label="graph details" onClose={closePanel} onHeight={setCovered}>{panel}</BottomSheet>
        ) : null}
      </section>
      {panelOpen && !phone ? <aside className="graph-page__side" aria-label="Graph details">{panel}</aside> : null}
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="stat">
      <span className="stat__value">{value}</span>
      <span className="stat__label">{label}</span>
    </div>
  );
}

function HubRow({ hub, onSelect }: { hub: GraphHub; onSelect: () => void }) {
  return (
    <Button variant="plain" className="hub" onClick={onSelect} title={hub.node_id}>
      <span
        className="source-dot"
        style={{ background: colorForNode(hub.type ?? undefined), borderRadius: "50%" }}
      />
      <span className="hub__label">{hub.label ?? hub.node_id}</span>
      <span className="hub__degree">{hub.degree}</span>
    </Button>
  );
}

function Histogram({
  counts,
  colorize = false,
}: {
  counts: Record<string, number>;
  colorize?: boolean;
}) {
  const entries = Object.entries(counts).sort((a, b) => b[1] - a[1]);
  const max = entries[0]?.[1] ?? 1;
  if (entries.length === 0) return <p className="muted small">Nothing yet.</p>;
  return (
    <div className="histogram">
      {entries.map(([name, count]) => (
        <div className="histogram__row" key={name}>
          <span className="histogram__name">{name}</span>
          <span className="histogram__bar">
            <span
              className="histogram__fill"
              style={{
                width: `${Math.max(2, Math.round((count / max) * 100))}%`,
                background: colorize ? colorForNode(name) : undefined,
              }}
            />
          </span>
          <span className="histogram__count">{count.toLocaleString()}</span>
        </div>
      ))}
    </div>
  );
}

export type { GraphNode };
