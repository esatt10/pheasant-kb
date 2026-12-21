export const LINK_WIDTH = 1.5;
export const LINK_RADIUS = 8;

export type Point = { x: number; y: number };
export type Box = { x: number; y: number; width: number; height: number };
export type LinkSegment = { key: string; d: string; excluded: boolean };

const round = (value: number) => Math.round(value * 100) / 100;

export function orthogonalPath(points: Point[], radius = LINK_RADIUS): string {
  const clean = points.filter((point, index) => index === 0 || point.x !== points[index - 1].x || point.y !== points[index - 1].y);
  if (!clean.length) return "";
  let d = `M${round(clean[0].x)},${round(clean[0].y)}`;
  for (let i = 1; i < clean.length; i++) {
    const previous = clean[i - 1], point = clean[i], next = clean[i + 1];
    if (!next) { d += point.x === previous.x ? ` V${round(point.y)}` : ` H${round(point.x)}`; break; }
    const inLength = Math.abs(point.x - previous.x) + Math.abs(point.y - previous.y);
    const outLength = Math.abs(next.x - point.x) + Math.abs(next.y - point.y);
    const r = Math.min(radius, inLength / 2, outLength / 2);
    const inX = Math.sign(point.x - previous.x), inY = Math.sign(point.y - previous.y);
    const outX = Math.sign(next.x - point.x), outY = Math.sign(next.y - point.y);
    const before = { x: point.x - inX * r, y: point.y - inY * r };
    const after = { x: point.x + outX * r, y: point.y + outY * r };
    d += before.x === previous.x && inX === 0 ? ` V${round(before.y)}` : ` H${round(before.x)}`;
    if (inX * outY - inY * outX === 0 || r === 0) continue;
    const sweep = inX * outY - inY * outX > 0 ? 1 : 0;
    d += ` A${round(r)},${round(r)} 0 0 ${sweep} ${round(after.x)},${round(after.y)}`;
  }
  return d;
}

export function treeLinks(parent: Box, children: { key: string; box: Box; excluded: boolean }[], gap: number, radius = LINK_RADIUS): LinkSegment[] {
  if (!children.length) return [];
  const start = { x: parent.x + parent.width, y: parent.y + parent.height / 2 };
  const trunk = start.x + gap / 2;
  const ends = children.map(child => child.box.y + child.box.height / 2);
  const top = Math.min(start.y, ...ends), bottom = Math.max(start.y, ...ends);
  const segments: LinkSegment[] = [];
  const allExcluded = children.every(child => child.excluded);
  segments.push({ key: "stem", d: orthogonalPath([start, { x: trunk, y: start.y }]), excluded: allExcluded });
  if (bottom - top > 2 * radius) {
    const upper = top < start.y ? top + radius : start.y;
    const lower = bottom > start.y ? bottom - radius : start.y;
    if (lower > upper) segments.push({ key: "trunk", d: orthogonalPath([{ x: trunk, y: upper }, { x: trunk, y: lower }]), excluded: allExcluded });
  }
  children.forEach((child, index) => {
    const y = ends[index];
    const end = { x: child.box.x, y };
    if (Math.abs(y - start.y) < 0.5) { segments.push({ key: child.key, d: orthogonalPath([{ x: trunk, y }, end]), excluded: child.excluded }); return; }
    const reach = Math.min(2 * radius, Math.abs(y - start.y));
    const from = { x: trunk, y: y + (y < start.y ? reach : -reach) };
    segments.push({ key: child.key, d: orthogonalPath([from, { x: trunk, y }, end], radius), excluded: child.excluded });
  });
  return segments;
}

export function draftLink(start: Point, finish: Point, route?: string): string {
  if (route) {
    const points: Point[] = [];
    let x = 0, y = 0;
    for (const [, command, value] of route.matchAll(/([MHV])\s*([-\d.]+(?:,[-\d.]+)?)/g)) {
      if (command === "M") { const [a, b] = value.split(",").map(Number); x = a; y = b; }
      else if (command === "H") x = Number(value);
      else y = Number(value);
      points.push({ x, y });
    }
    if (points.length > 1) return orthogonalPath(points);
  }
  const middle = (start.x + finish.x) / 2;
  return orthogonalPath([start, { x: middle, y: start.y }, { x: middle, y: finish.y }, finish]);
}
