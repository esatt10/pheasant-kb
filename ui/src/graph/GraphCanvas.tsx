import { useEffect, useImperativeHandle, useMemo, useRef, useState, type Ref } from "react";
import CytoscapeComponent from "react-cytoscapejs";
import type { Core } from "cytoscape";
import type { GraphLink, GraphNode } from "../api/types";
import {
  COLUMN_EDGE_COLORS,
  type ColumnPlan,
  planColumns,
  STRUCTURAL_EDGE_TYPES,
} from "./columnsLayout";
import {
  buildStylesheet,
  EDGE_COLORS,
  type ShapeAlgorithm,
  sizeForNodeType,
  toElements,
} from "./graphStyles";
import { useAppliedTheme } from "../hooks/useTheme";

export interface GraphView {
  fit: () => void;
  zoomBy: (factor: number) => void;
}

interface GraphCanvasProps {
  view?: Ref<GraphView>;
  coveredBelow?: number;
  nodes: GraphNode[];
  links: GraphLink[];
  selectedId: string | null;
  focusIds: string[];
  citedIds?: string[];
  depths?: Record<string, number>;
  layoutName: string;
  spacing: number;
  shapeAlgorithm: ShapeAlgorithm;
  onSelect: (nodeId: string | null) => void;
  onRecenter?: (nodeId: string) => void;
}

const FORCE_LAYOUT_ELEMENT_LIMIT = 1000;
const CLOSEST_FIT = 1.5;

export function GraphCanvas({
  nodes,
  links,
  selectedId,
  focusIds,
  citedIds = [],
  depths,
  layoutName,
  spacing,
  shapeAlgorithm,
  onSelect,
  onRecenter,
  view,
  coveredBelow = 0,
}: GraphCanvasProps) {
  const cyRef = useRef<Core | null>(null);
  const onSelectRef = useRef(onSelect);
  const onRecenterRef = useRef(onRecenter);
  const listenerBoundRef = useRef<Core | null>(null);
  const selectedRef = useRef<string | null>(null);
  const coveredRef = useRef(coveredBelow);
  coveredRef.current = coveredBelow;
  const columns = useMemo(
    () => (layoutName === "columns" ? planColumns(nodes, links, spacing, sizeForNodeType) : null),
    [layoutName, nodes, links, spacing],
  );
  const elements = useMemo(
    () => toElements(nodes, links, shapeAlgorithm, depths, columns),
    [nodes, links, shapeAlgorithm, depths, columns],
  );
  const theme = useAppliedTheme();
  const stylesheet = useMemo(() => buildStylesheet(theme), [theme]);
  const layout = useMemo(
    () => layoutOptions(layoutName, spacing, elements.length, columns),
    [layoutName, spacing, elements.length, columns],
  );
  const [layouting, setLayouting] = useState(false);
  const citedKey = citedIds.join("|");

  useEffect(() => {
    onSelectRef.current = onSelect;
    onRecenterRef.current = onRecenter;
  }, [onSelect, onRecenter]);

  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    setLayouting(true);
    const handle = window.setTimeout(() => {
      const nextLayout = cy.layout(layout as never);
      let finished = false;
      const finish = () => {
        if (finished) return;
        finished = true;
        if (cy.zoom() > CLOSEST_FIT) {
          cy.zoom(CLOSEST_FIT);
          cy.center();
        }
        const selected = selectedRef.current;
        if (selected && cy.getElementById(selected).nonempty()) {
          cy.stop();
          cy.pan(panTo(cy, selected, coveredRef.current));
        }
        setLayouting(false);
      };
      cy.one("layoutstop", finish);
      nextLayout.run();
      window.setTimeout(finish, 8000);
    }, 40);
    return () => window.clearTimeout(handle);
  }, [elements.length, layout]);

  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.batch(() => {
      cy.elements().removeClass("focus faded");
      if (focusIds.length > 0) {
        const focus = cy.collection();
        focusIds.forEach((id) => focus.merge(cy.getElementById(id)));
        const neighborhood = focus.closedNeighborhood();
        cy.elements().difference(neighborhood).not(".column-header").addClass("faded");
        neighborhood.addClass("focus");
      }
    });
  }, [focusIds, elements.length]);

  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    cy.batch(() => {
      cy.nodes(".cited").removeClass("cited");
      citedIds.forEach((id) => cy.getElementById(id).addClass("cited"));
    });
  }, [citedKey, elements.length, citedIds]);

  useEffect(() => {
    const cy = cyRef.current;
    if (!cy) return;
    const previous = selectedRef.current;
    if (previous) cy.getElementById(previous).removeClass("selected");
    if (selectedId) {
      const node = cy.getElementById(selectedId);
      node.addClass("selected");
      if (node.nonempty()) {
        cy.stop();
        cy.animate({ pan: panTo(cy, selectedId, coveredBelow) }, { duration: 220, easing: "ease-out" });
      }
    }
    selectedRef.current = selectedId;
  }, [selectedId, elements.length, coveredBelow]);

  const shellRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const shell = shellRef.current;
    if (!shell || typeof ResizeObserver === "undefined") return;
    let width = shell.clientWidth;
    let height = shell.clientHeight;
    const observer = new ResizeObserver(() => {
      const cy = cyRef.current;
      if (!cy) return;
      cy.resize();
      const nextWidth = shell.clientWidth;
      const nextHeight = shell.clientHeight;
      const hadSize = width > 0 && height > 0;
      if (nextWidth > 0 && nextHeight > 0) {
        if (!hadSize) cy.fit(undefined, 30);
        else cy.panBy({ x: (nextWidth - width) / 2, y: (nextHeight - height) / 2 });
      }
      width = nextWidth;
      height = nextHeight;
    });
    observer.observe(shell);
    return () => observer.disconnect();
  }, []);

  const zoomBy = (factor: number) => {
    const cy = cyRef.current;
    if (!cy) return;
    const level = Math.min(cy.maxZoom(), Math.max(cy.minZoom(), cy.zoom() * factor));
    cy.animate(
      { zoom: { level, renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 } } },
      { duration: 160, easing: "ease-out" },
    );
  };
  const fitView = () => {
    const cy = cyRef.current;
    if (!cy) return;
    const visible = cy.elements(":visible");
    cy.animate(
      { fit: { eles: visible.nonempty() ? visible : cy.elements(), padding: 30 } },
      { duration: 220, easing: "ease-out" },
    );
  };

  useImperativeHandle(view, () => ({ fit: fitView, zoomBy }));

  return (
    <div className="graph-canvas-shell" ref={shellRef}>
      {layouting ? <div className="graph-busy">Arranging graph…</div> : null}
      {columns ? <EdgeKey links={links} drawn={columns.columnOf} /> : null}
      <CytoscapeComponent
        elements={elements as never}
        stylesheet={stylesheet}
        layout={layout as never}
        style={{ width: "100%", height: "100%" }}
        minZoom={0.02}
        maxZoom={3}
        cy={(cy: Core) => {
          cyRef.current = cy;
          if (listenerBoundRef.current === cy) return;
          listenerBoundRef.current = cy;
          cy.on("tap", "node", (event) => onSelectRef.current(event.target.id()));
          cy.on("tap", (event) => {
            if (event.target === cy) onSelectRef.current(null);
          });
          cy.on("dblclick", "node", (event) => onRecenterRef.current?.(event.target.id()));
          cy.on("dbltap", "node", (event) => onRecenterRef.current?.(event.target.id()));
        }}
      />
    </div>
  );
}

function panTo(cy: Core, nodeId: string, coveredBelow: number) {
  const at = cy.getElementById(nodeId).position();
  const zoom = cy.zoom();
  return { x: cy.width() / 2 - at.x * zoom, y: (cy.height() - coveredBelow) / 2 - at.y * zoom };
}

function EdgeKey({
  links,
  drawn,
}: {
  links: GraphLink[];
  drawn: Record<string, number>;
}) {
  const present = Array.from(
    new Set(
      links
        .filter((link) => link.source in drawn && link.target in drawn)
        .map((link) => link.type ?? "related"),
    ),
  );
  present.sort(
    (a, b) =>
      Number(STRUCTURAL_EDGE_TYPES.has(a)) - Number(STRUCTURAL_EDGE_TYPES.has(b)) ||
      a.localeCompare(b),
  );
  if (present.length === 0) return null;
  return (
    <div className="graph-edge-key" aria-label="Relationship colours">
      <span className="graph-edge-key__title">Relationships</span>
      {present.map((type) => (
        <span
          key={type}
          className={`graph-edge-key__item${
            STRUCTURAL_EDGE_TYPES.has(type) ? " graph-edge-key__item--structural" : ""
          }`}
        >
          <span
            className="graph-edge-key__line"
            style={{
              background: COLUMN_EDGE_COLORS[type] ?? EDGE_COLORS[type] ?? "var(--text-soft)",
            }}
          />
          {type.replace(/_/g, " ")}
        </span>
      ))}
    </div>
  );
}

function layoutOptions(
  layoutName: string,
  spacing: number,
  elementCount: number,
  columns: ColumnPlan | null = null,
): Record<string, unknown> {
  if (layoutName === "columns" && columns) {
    const positions = {
      ...columns.positions,
      ...Object.fromEntries(columns.headers.map((h) => [h.id, { x: h.x, y: h.y }])),
    };
    return {
      name: "preset",
      positions: (node: { id: () => string }) => positions[node.id()] ?? { x: 0, y: 0 },
      animate: false,
      fit: true,
      padding: Math.round(40 * spacing),
    };
  }
  const name =
    layoutName === "auto"
      ? elementCount > FORCE_LAYOUT_ELEMENT_LIMIT
        ? "concentric"
        : "cose"
      : layoutName;
  const padding = Math.round(40 * spacing);
  if (name === "cose") {
    return {
      name,
      animate: true,
      nodeRepulsion: Math.round(20000 * spacing),
      idealEdgeLength: Math.round(130 * spacing),
      nodeOverlap: Math.round(24 * spacing),
      gravity: 0.35,
      numIter: elementCount > FORCE_LAYOUT_ELEMENT_LIMIT ? 400 : 1200,
      padding,
    };
  }
  if (name === "concentric") {
    return {
      name,
      animate: false,
      minNodeSpacing: Math.round(44 * spacing),
      padding,
      concentric: (node: { degree: () => number }) => node.degree(),
      levelWidth: () => 2,
    };
  }
  if (name === "breadthfirst") {
    return { name, animate: false, spacingFactor: spacing * 1.4, padding, directed: true };
  }
  return { name, animate: false, spacingFactor: spacing * 1.3, padding };
}
