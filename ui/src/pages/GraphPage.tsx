import { useEffect, useMemo, useState } from "react";
import { Button, TextInput } from "../components/form";
import { useQuery } from "@tanstack/react-query";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import type { GraphHub, GraphNode } from "../api/types";
import { GraphCanvas } from "../graph/LazyGraphCanvas";
import { GraphLegend } from "../graph/GraphLegend";
import { HorizonControls } from "../graph/HorizonControls";
import { NodeInspector } from "../graph/NodeInspector";
import { PrivateCanvas } from "../graph/PrivateCanvas";
import { useHorizonGraph } from "../graph/useHorizonGraph";
import { colorForNode } from "../graph/graphStyles";
import { DEFAULT_DEPTH, useSession } from "../state/session";

export function GraphPage() {
  const { state, dispatch } = useSession();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const graphMode: "explore" | "canvas" = searchParams.get("mode") === "canvas" ? "canvas" : "explore";
  const fromAsk = searchParams.get("from") === "ask";
  const initialUnion = useMemo(
    () => (searchParams.get("union") ?? "").split(",").map((s) => s.trim()).filter(Boolean),
    [searchParams],
  );
  const initialQuestion = searchParams.get("q") ?? "";
  const setGraphMode = (next: "explore" | "canvas") => {
    const params = new URLSearchParams(searchParams);
    if (next === "canvas") params.set("mode", "canvas");
    else params.delete("mode");
    setSearchParams(params, { replace: true });
  };
  const [tab, setTab] = useState<"overview" | "path" | "node">("overview");
  const centerParam = searchParams.get("center");
  useEffect(() => {
    if (!centerParam) return;
    dispatch({ type: "center-node", nodeId: centerParam });
    setTab("node");
    const params = new URLSearchParams(searchParams);
    params.delete("center");
    setSearchParams(params, { replace: true });
  }, [centerParam]);
  const [sideCollapsed, setSideCollapsed] = useState<boolean>(() => {
    try {
      return sessionStorage.getItem("pheasant.graph.sideCollapsed") === "1";
    } catch {
      return false;
    }
  });
  const toggleSide = () =>
    setSideCollapsed((value) => {
      try {
        sessionStorage.setItem("pheasant.graph.sideCollapsed", value ? "0" : "1");
      } catch {
      }
      return !value;
    });
  const [pathFrom, setPathFrom] = useState("");
  const [pathTo, setPathTo] = useState("");
  const [pathQuery, setPathQuery] = useState<{ from: string; to: string } | null>(null);

  const overview = useQuery({ queryKey: ["overview"], queryFn: api.overview });
  const diagnostics = useQuery({
    queryKey: ["graph-diagnostics"],
    queryFn: () => api.graphDiagnostics(20),
    staleTime: 60_000,
    refetchOnWindowFocus: false,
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
    enabled: overview.isSuccess && graphMode === "explore",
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

  if (graphMode === "canvas") {
    return (
      <div
        className="graph-page--canvas-mode"
        style={{ display: "flex", flexDirection: "column", height: "100%", minHeight: 0 }}
      >
        <div
          className="graph-mode-bar"
          role="toolbar"
          aria-label="Graph mode"
          style={{
            display: "flex",
            gap: 8,
            padding: "8px 12px",
            borderBottom: "1px solid var(--border)",
            alignItems: "center",
          }}
        >
          {fromAsk ? (
            <Button variant="ghost" size="small" onClick={() => navigate("/")}>
              ← Back to Ask
            </Button>
          ) : null}
          <div role="tablist" aria-label="View mode" style={{ display: "inline-flex", gap: 4 }}>
            <Button variant="ghost" size="small" role="tab" aria-selected={false} onClick={() => setGraphMode("explore")}>
              Explore
            </Button>
            <Button variant="primary" size="small" role="tab" aria-selected={true} onClick={() => setGraphMode("canvas")}>
              Canvas
            </Button>
          </div>
        </div>
        <div style={{ flex: 1, minHeight: 0, overflow: "auto" }}>
          <PrivateCanvas
            onExplore={() => setGraphMode("explore")}
            initialUnion={initialUnion}
            initialQuestion={initialQuestion}
          />
        </div>
      </div>
    );
  }

  return (
    <div className={`graph-page${sideCollapsed ? " graph-page--side-collapsed" : ""}`}>
      <section className="graph-page__canvas">
        <div className="graph-overlay" style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
          {fromAsk ? (
            <Button variant="ghost" size="small" onClick={() => navigate("/")}>
              ← Back to Ask
            </Button>
          ) : null}
          <div role="tablist" aria-label="View mode" style={{ display: "inline-flex", gap: 4 }}>
            <Button variant="primary" size="small" role="tab" aria-selected={true} onClick={() => setGraphMode("explore")}>
              Explore
            </Button>
            <Button variant="ghost" size="small" role="tab" aria-selected={false} onClick={() => setGraphMode("canvas")}>
              Canvas
            </Button>
          </div>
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
            citedIds={[]}
            layoutName={state.layout}
            spacing={1}
            shapeAlgorithm="node_type"
            onSelect={(id) => {
              dispatch({ type: "select-node", nodeId: id });
              if (id) {
                setTab("node");
                if (sideCollapsed) toggleSide();
              }
            }}
            onRecenter={(id) => dispatch({ type: "center-node", nodeId: id })}
          />
        )}
        <GraphLegend
          counts={overview.data?.node_counts ?? {}}
          hidden={state.hiddenTypes}
          onToggle={(nodeType) => dispatch({ type: "toggle-type", nodeType })}
        />
      </section>

      {sideCollapsed ? (
        <aside className="graph-page__side">
          <div className="rail-collapsed__body">
            <Button variant="plain"
              className="btn btn--small btn--icon"
              onClick={toggleSide}
              title="Show diagnostics and path"
              aria-label="Show graph side panel"
            >
              ‹
            </Button>
            <span className="rail-collapsed__label">Diagnostics · Path</span>
          </div>
        </aside>
      ) : (
      <aside className="graph-page__side">
        <div className="tabs graph-page__tabs">
          <Button variant="plain"
            className={tab === "overview" ? "tab active" : "tab"}
            onClick={() => setTab("overview")}
          >
            Diagnostics
          </Button>
          <Button variant="plain" className={tab === "path" ? "tab active" : "tab"} onClick={() => setTab("path")}>
            Path
          </Button>
          <Button variant="plain" className={tab === "node" ? "tab active" : "tab"} onClick={() => setTab("node")}>
            Node
          </Button>
          <Button variant="plain"
            className="btn btn--small btn--icon"
            onClick={toggleSide}
            title="Collapse the side panel to give the graph the whole width"
            aria-label="Collapse graph side panel"
          >
            ›
          </Button>
        </div>

        {tab === "overview" ? (
          <div className="pane__body pane__body--pad">
            {diagnostics.isLoading ? (
              <p className="muted small">
                <span className="spinner" /> Walking the graph…
              </p>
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
      </aside>
      )}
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
