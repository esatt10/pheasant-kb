export const CARD_WIDTH = 330;
export const CARD_HEIGHT = 56;
export const SIBLING_GAP = 12;
export const SUBTREE_GAP = 28;
export const LEVEL_GAP = 120;
export const FIT_MARGIN = 48;
export const FIT_FLOOR = 0.5;

export type LayoutNode = { id: string; children: LayoutNode[] };
export type PlacedCard = { id: string; x: number; y: number; depth: number; parent: string | null; leaf: boolean; hidden: number };
export type TreeLayout = { cards: PlacedCard[]; byId: Map<string, PlacedCard>; width: number; height: number; depth: number; work: number };
export type Rect = { x: number; y: number; width: number; height: number };

export function treeDepth(roots: LayoutNode[]): number {
  let deepest = 0;
  const stack: [LayoutNode, number][] = roots.map(root => [root, 0]);
  while (stack.length) {
    const [node, depth] = stack.pop()!;
    if (depth > deepest) deepest = depth;
    for (const child of node.children) stack.push([child, depth + 1]);
  }
  return deepest;
}

export function tidyLayout(roots: LayoutNode[], depthLimit: number | null = null): TreeLayout {
  const cards: PlacedCard[] = [];
  const byId = new Map<string, PlacedCard>();
  let work = 0;
  let deepest = 0;
  const count = (node: LayoutNode): number => {
    let total = 0;
    for (const child of node.children) total += 1 + count(child);
    work += 1;
    return total;
  };
  const shown = (node: LayoutNode, depth: number) => node.children.length > 0 && (depthLimit == null || depth < depthLimit);
  const place = (node: LayoutNode, depth: number, top: number, parent: string | null): number => {
    work += 1;
    if (depth > deepest) deepest = depth;
    const x = depth * (CARD_WIDTH + LEVEL_GAP);
    if (!shown(node, depth)) {
      const card = { id: node.id, x, y: top, depth, parent, leaf: true, hidden: node.children.length ? count(node) : 0 };
      cards.push(card); byId.set(node.id, card);
      return top + CARD_HEIGHT;
    }
    const card = { id: node.id, x, y: 0, depth, parent, leaf: false, hidden: 0 };
    cards.push(card); byId.set(node.id, card);
    let cursor = top;
    let first = 0, last = 0;
    let previousLeaf: boolean | null = null;
    node.children.forEach((child, index) => {
      const leaf = !shown(child, depth + 1);
      if (previousLeaf !== null) cursor += previousLeaf && leaf ? SIBLING_GAP : SUBTREE_GAP;
      const bottom = place(child, depth + 1, cursor, node.id);
      const center = byId.get(child.id)!.y + CARD_HEIGHT / 2;
      if (index === 0) first = center;
      last = center;
      cursor = bottom;
      previousLeaf = leaf;
    });
    card.y = (first + last) / 2 - CARD_HEIGHT / 2;
    return Math.max(cursor, card.y + CARD_HEIGHT);
  };
  let cursor = 0;
  roots.forEach((root, index) => {
    if (index) cursor += SUBTREE_GAP;
    cursor = place(root, 0, cursor, null);
  });
  return { cards, byId, width: cards.length ? (deepest + 1) * CARD_WIDTH + deepest * LEVEL_GAP : 0, height: cursor, depth: deepest, work };
}

export function boundsOf(points: { x: number; y: number }[], width = CARD_WIDTH, height = CARD_HEIGHT): Rect {
  if (!points.length) return { x: 0, y: 0, width: 0, height: 0 };
  let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
  for (const point of points) {
    left = Math.min(left, point.x); top = Math.min(top, point.y);
    right = Math.max(right, point.x + width); bottom = Math.max(bottom, point.y + height);
  }
  return { x: left, y: top, width: right - left, height: bottom - top };
}

export function fitZoom(bounds: Rect, view: { width: number; height: number }, margin = FIT_MARGIN): number {
  if (bounds.width <= 0 || bounds.height <= 0) return 1;
  const width = Math.max(1, view.width - 2 * margin), height = Math.max(1, view.height - 2 * margin);
  return Math.min(1, width / bounds.width, height / bounds.height);
}

export function fitPlan(roots: LayoutNode[], view: { width: number; height: number }, place: (layout: TreeLayout) => Rect = layout => ({ x: 0, y: 0, width: layout.width, height: layout.height })) {
  const full = treeDepth(roots);
  let limit: number | null = null;
  let layout = tidyLayout(roots);
  let zoom = fitZoom(place(layout), view);
  for (let depth = full - 1; zoom < FIT_FLOOR && depth >= 0; depth--) {
    limit = depth;
    layout = tidyLayout(roots, depth);
    zoom = fitZoom(place(layout), view);
  }
  return { limit, layout, zoom: Math.max(FIT_FLOOR, zoom) };
}

export function overlaps(cards: { x: number; y: number }[], width = CARD_WIDTH, height = CARD_HEIGHT): number {
  const sorted = [...cards].sort((a, b) => a.x - b.x || a.y - b.y);
  let found = 0;
  for (let i = 0; i < sorted.length; i++) {
    for (let j = i + 1; j < sorted.length && sorted[j].x < sorted[i].x + width; j++) {
      if (Math.abs(sorted[j].y - sorted[i].y) < height) found++;
    }
  }
  return found;
}
