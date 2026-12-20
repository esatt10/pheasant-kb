import type { GraphLink, GraphNode } from "../api/types";

export interface ColumnSpec {
  key: string;
  title: string;
}

export const COLUMNS: ColumnSpec[] = [
  { key: "roots", title: "Sources & bundles" },
  { key: "groups", title: "Groups & types" },
  { key: "documents", title: "Documents" },
  { key: "targets", title: "Parts, listings & references" },
  { key: "labels", title: "Tags & entities" },
];

const COLUMN_OF_TYPE: Record<string, number> = {
  knowledge_base: 0,
  source_type: 0,
  source: 0,
  repository: 0,
  okf_bundle: 0,
  directory: 1,
  okf_type: 1,
  branch: 1,
  commit: 1,
  file: 2,
  document: 2,
  markdown_note: 2,
  artifact_record: 2,
  image: 2,
  audio: 2,
  heading: 3,
  chunk: 3,
  symbol: 3,
  external_reference: 3,
  tag: 4,
  entity: 4,
  concept: 4,
  topic: 4,
};

const DEFAULT_COLUMN = 3;

export const STRUCTURAL_EDGE_TYPES = new Set([
  "contains",
  "indexes",
  "has_chunk",
  "has_heading",
  "next_chunk",
  "section_has_chunk",
  "next_heading",
]);

export const COLUMN_EDGE_COLORS: Record<string, string> = {
  derived_from: "#c0504d",
  links_to: "#3f6fb5",
};

const MAX_ROWS = 48;
const ROW_CLEARANCE = 22;
const SUB_COLUMN_GAP = 300;
const COLUMN_GAP = 420;
const SWEEPS = 4;

export interface ColumnPlan {
  positions: Record<string, { x: number; y: number }>;
  columnOf: Record<string, number>;
  headers: { id: string; label: string; x: number; y: number }[];
}

export function columnForNode(node: GraphNode): number {
  const okf = node.okf as { role?: string } | null | undefined;
  if (okf && (okf.role === "index" || okf.role === "log")) return 3;
  return COLUMN_OF_TYPE[node.type ?? ""] ?? DEFAULT_COLUMN;
}

export function planColumns(
  nodes: GraphNode[],
  links: GraphLink[],
  spacing = 1,
  sizeOf: (type: string | undefined) => number = () => 26,
): ColumnPlan {
  const ids = new Set<string>();
  const columnOf: Record<string, number> = {};
  const byColumn: string[][] = COLUMNS.map(() => []);
  const label: Record<string, string> = {};
  const type: Record<string, string> = {};
  for (const node of nodes) {
    if (!node.id || ids.has(node.id)) continue;
    ids.add(node.id);
    const column = columnForNode(node);
    columnOf[node.id] = column;
    byColumn[column].push(node.id);
    label[node.id] = String(node.label ?? node.relative_path ?? node.id);
    type[node.id] = node.type ?? "";
  }

  const neighbours: Record<string, string[]> = {};
  for (const link of links) {
    if (!ids.has(link.source) || !ids.has(link.target) || link.source === link.target) continue;
    (neighbours[link.source] ??= []).push(link.target);
    (neighbours[link.target] ??= []).push(link.source);
  }

  const tieBreak = (a: string, b: string) =>
    type[a].localeCompare(type[b]) || label[a].localeCompare(label[b]) || a.localeCompare(b);
  byColumn.forEach((column) => column.sort(tieBreak));

  const rank: Record<string, number> = {};
  const assignRanks = () => {
    byColumn.forEach((column) => {
      const denominator = Math.max(column.length - 1, 1);
      column.forEach((id, index) => {
        rank[id] = index / denominator;
      });
    });
  };
  assignRanks();
  for (let sweep = 0; sweep < SWEEPS; sweep++) {
    const order = sweep % 2 === 0 ? [1, 2, 3, 4, 0] : [3, 2, 1, 0, 4];
    for (const c of order) {
      const column = byColumn[c];
      if (column.length < 2) continue;
      const key: Record<string, number> = {};
      for (const id of column) {
        const others = (neighbours[id] ?? []).filter((n) => columnOf[n] !== c);
        key[id] = others.length
          ? others.reduce((sum, n) => sum + rank[n], 0) / others.length
          : rank[id];
      }
      column.sort((a, b) => key[a] - key[b] || tieBreak(a, b));
      const denominator = Math.max(column.length - 1, 1);
      column.forEach((id, index) => {
        rank[id] = index / denominator;
      });
    }
  }

  const positions: ColumnPlan["positions"] = {};
  const headers: ColumnPlan["headers"] = [];
  const extent = (id: string) => sizeOf(type[id]) * 1.5;
  let x = 0;
  let top = 0;
  const drawn: { c: number; x: number; width: number }[] = [];
  byColumn.forEach((column, c) => {
    if (column.length === 0) return;
    const subColumns = Math.ceil(column.length / MAX_ROWS);
    const rows = Math.ceil(column.length / subColumns);
    for (let sub = 0; sub < subColumns; sub++) {
      const slice = column.slice(sub * rows, (sub + 1) * rows);
      const ys: number[] = [];
      let y = 0;
      slice.forEach((id, index) => {
        if (index > 0) y += (extent(slice[index - 1]) + extent(id)) / 2 + ROW_CLEARANCE * spacing;
        ys.push(y);
      });
      const middle = y / 2;
      slice.forEach((id, index) => {
        positions[id] = { x: x + sub * SUB_COLUMN_GAP * spacing, y: ys[index] - middle };
      });
      top = Math.min(top, -middle - extent(slice[0]) / 2);
    }
    const width = (subColumns - 1) * SUB_COLUMN_GAP * spacing;
    drawn.push({ c, x, width });
    x += width + COLUMN_GAP * spacing;
  });
  const headerY = top - 50 * spacing;
  for (const { c, x: left, width } of drawn) {
    headers.push({
      id: `__column__:${COLUMNS[c].key}`,
      label: COLUMNS[c].title,
      x: left + width / 2,
      y: headerY,
    });
  }
  return { positions, columnOf, headers };
}
