export type CanvasPoint = { x: number; y: number };

export interface CanvasGeometry {
  originX: number;
  originY: number;
  width: number;
  height: number;
}

/** Build a scrollable positive DOM plane for canvas coordinates that may be negative. */
export function canvasGeometry(
  positions: Record<string, CanvasPoint>,
  target: CanvasPoint,
  content: { width: number; height: number; targetWidth?: number; targetHeight?: number },
  margin = 640,
): CanvasGeometry {
  const points = [...Object.values(positions), target];
  const minX = Math.min(0, ...points.map(point => point.x));
  const minY = Math.min(0, ...points.map(point => point.y));
  const maxX = Math.max(content.width, 0, ...points.map(point => point.x + (point === target ? content.targetWidth ?? 330 : 365)));
  const maxY = Math.max(content.height, 0, ...points.map(point => point.y + (point === target ? content.targetHeight ?? 400 : 110)));
  // Keep the canvas origin stable during ordinary drags. Grow the leading
  // space only after content travels beyond the generous initial margin.
  const originX = margin + Math.max(0, -minX - margin);
  const originY = margin + Math.max(0, -minY - margin);
  return {
    originX,
    originY,
    width: originX + maxX + margin,
    height: originY + maxY + margin,
  };
}

export function canvasPointFromClient(
  client: CanvasPoint,
  plane: DOMRect,
  scale: number,
  origin: CanvasPoint,
): CanvasPoint {
  return {
    x: (client.x - plane.left) / scale - origin.x,
    y: (client.y - plane.top) / scale - origin.y,
  };
}

export function canvasPointToClient(
  point: CanvasPoint,
  plane: DOMRect,
  scale: number,
  origin: CanvasPoint,
): CanvasPoint {
  return {
    x: plane.left + (point.x + origin.x) * scale,
    y: plane.top + (point.y + origin.y) * scale,
  };
}

export function routeCanvasLink(
  start: CanvasPoint,
  end: CanvasPoint,
  obstacles: DOMRect[],
): string {
  const clearance = 14;
  const candidates = new Set<number>([(start.y + end.y) / 2, start.y, end.y]);
  for (const obstacle of obstacles) {
    candidates.add(obstacle.top - clearance);
    candidates.add(obstacle.bottom + clearance);
  }
  const sx = start.x + (end.x >= start.x ? 18 : -18);
  const ex = end.x + (end.x >= start.x ? -18 : 18);
  const blocked = (x1: number, y1: number, x2: number, y2: number) => obstacles.some(rect => {
    if (Math.abs(y1 - y2) < 0.01) return y1 > rect.top && y1 < rect.bottom &&
      Math.max(Math.min(x1, x2), rect.left) < Math.min(Math.max(x1, x2), rect.right);
    if (Math.abs(x1 - x2) < 0.01) return x1 > rect.left && x1 < rect.right &&
      Math.max(Math.min(y1, y2), rect.top) < Math.min(Math.max(y1, y2), rect.bottom);
    return true;
  });
  const routes = [...candidates].map(y => ({ y, cost: Math.abs(start.x - sx) + Math.abs(start.y - y) + Math.abs(ex - sx) + Math.abs(end.y - y) + Math.abs(end.x - ex),
    clear: !blocked(start.x, start.y, sx, start.y) && !blocked(sx, start.y, sx, y) && !blocked(sx, y, ex, y) && !blocked(ex, y, ex, end.y) && !blocked(ex, end.y, end.x, end.y) }))
    .filter(route => route.clear).sort((a, b) => a.cost - b.cost);
  const y = routes[0]?.y ?? (start.y < end.y ? Math.min(...obstacles.map(rect => rect.top - clearance), start.y, end.y) : Math.max(...obstacles.map(rect => rect.bottom + clearance), start.y, end.y));
  return `M${start.x},${start.y} H${sx} V${y} H${ex} V${end.y} H${end.x}`;
}
