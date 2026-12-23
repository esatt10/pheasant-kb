export interface Doc {
  id: string;
  source: string;
  path: string;
  size?: number;
}

export type Target =
  | { level: "kb" }
  | { level: "source"; source: string }
  | { level: "folder"; source: string; path: string }
  | { level: "file"; source: string; path: string; id: string };

export type Pick = Target & { include: boolean };
export type Picks = Record<string, Pick>;
export type Links = Record<string, Picks>;

type FileRef = { id: string; source: string; path: string };
type Selector = Record<string, unknown> & { type: string };
export type Rule = { include: boolean; selector: Selector };

export const NEW_MODEL = "~new";
export const MAX_RULES = 100;
export const MAX_FILES = 6000;
const FILES_PER_RULE = 1000;

export function targetKey(target: Target): string {
  if (target.level === "kb") return "";
  if (target.level === "source") return JSON.stringify(["s", target.source]);
  if (target.level === "folder") return JSON.stringify(["d", target.source, target.path]);
  return JSON.stringify(["f", target.source, target.path, target.id]);
}

export function fileTarget(doc: Doc): Target {
  return { level: "file", source: doc.source, path: doc.path, id: doc.id };
}

function covers(above: Target, below: Target): boolean {
  if (above.level === "kb") return below.level !== "kb";
  if (below.level === "kb" || below.source !== above.source) return false;
  if (above.level === "source") return below.level !== "source";
  if (above.level === "file" || below.level === "source") return false;
  return below.path.startsWith(`${above.path}/`);
}

function inherited(picks: Picks, target: Target): boolean {
  if (target.level === "kb") return false;
  if (target.level !== "source") {
    let at = target.path.lastIndexOf("/");
    while (at > 0) {
      const folder = target.path.slice(0, at);
      const held = picks[targetKey({ level: "folder", source: target.source, path: folder })];
      if (held) return held.include;
      at = folder.lastIndexOf("/");
    }
    const source = picks[targetKey({ level: "source", source: target.source })];
    if (source) return source.include;
  }
  return picks[""]?.include ?? false;
}

export function included(picks: Picks, doc: Doc): boolean {
  const target = fileTarget(doc);
  return picks[targetKey(target)]?.include ?? inherited(picks, target);
}

export function setPick(picks: Picks, target: Target, include: boolean): Picks {
  const next: Picks = {};
  const own = targetKey(target);
  for (const [key, pick] of Object.entries(picks)) if (key !== own && !covers(target, pick)) next[key] = pick;
  if (inherited(next, target) !== include) next[own] = { ...target, include };
  return next;
}

export function setFiles(picks: Picks, docs: readonly Doc[], include: boolean): Picks {
  const next: Picks = { ...picks };
  for (const doc of docs) {
    const target = fileTarget(doc);
    const key = targetKey(target);
    delete next[key];
    if (inherited(next, target) !== include) next[key] = { ...target, include };
  }
  return next;
}

export function isWhole(picks: Picks): boolean {
  const keys = Object.keys(picks);
  return keys.length === 1 && keys[0] === "" && picks[""].include;
}

export const WHOLE: Picks = { "": { level: "kb", include: true } };

export function withPicks(links: Links, kb: string, picks: Picks): Links {
  const next = { ...links };
  if (Object.values(picks).some((pick) => pick.include)) next[kb] = picks;
  else delete next[kb];
  return next;
}

export function countIncluded(picks: Picks, docs: readonly Doc[]): number {
  if (isWhole(picks)) return docs.length;
  let n = 0;
  for (const doc of docs) if (included(picks, doc)) n++;
  return n;
}

function depth(pick: Pick): number {
  if (pick.level === "kb") return 0;
  if (pick.level === "source") return 1;
  if (pick.level === "folder") return 1 + pick.path.split("/").length;
  return Number.MAX_SAFE_INTEGER;
}

function byDepth(a: Pick, b: Pick): number {
  return depth(a) - depth(b) || targetKey(a).localeCompare(targetKey(b));
}

export function toRules(links: Links): Rule[] {
  const rules: Rule[] = [];
  for (const kb of Object.keys(links).sort()) {
    const picks = Object.values(links[kb]).sort(byDepth);
    const files: Record<"true" | "false", FileRef[]> = { true: [], false: [] };
    for (const pick of picks) {
      if (pick.level === "kb") rules.push({ include: pick.include, selector: { type: "kb", kb } });
      else if (pick.level === "source") rules.push({ include: pick.include, selector: { type: "source", kb, source: pick.source } });
      else if (pick.level === "folder")
        rules.push({ include: pick.include, selector: { type: "folder", kb, source: pick.source, folder: pick.path } });
      else files[pick.include ? "true" : "false"].push({ id: pick.id, source: pick.source, path: pick.path });
    }
    for (const kind of ["true", "false"] as const) {
      for (let i = 0; i < files[kind].length; i += FILES_PER_RULE) {
        const chunk = files[kind].slice(i, i + FILES_PER_RULE).map((file) => ({ origin: kb, ...file }));
        rules.push({ include: kind === "true", selector: { type: "files", files: chunk } });
      }
    }
  }
  return rules;
}

export function limitProblem(links: Links): string | null {
  const files = Object.values(links).reduce((n, picks) => n + Object.values(picks).filter((p) => p.level === "file").length, 0);
  if (files > MAX_FILES)
    return `That hand-picks ${files.toLocaleString()} files, and ${MAX_FILES.toLocaleString()} is the limit. Pick folders or a whole source instead.`;
  if (toRules(links).length > MAX_RULES) return `That is more than ${MAX_RULES} separate picks. Pick a parent folder or a whole source instead.`;
  return null;
}

export function toExpression(links: Links, groups?: unknown): Record<string, unknown> {
  const rules = toRules(links).map(({ include, selector }) => {
    const { type, kb, files, ...rest } = selector as Selector & { kb?: string; files?: (FileRef & { origin: string })[] };
    if (type === "kb") return { include, selector: { type: "leaf", kb } };
    if (type === "files")
      return {
        include,
        selector: { type, input: { type: "leaf", kb: files![0].origin }, files: files!.map(({ id, source, path }) => ({ id, source, path })) },
      };
    return { include, selector: { type, input: { type: "leaf", kb }, ...rest } };
  });
  const body: Record<string, unknown> = { type: "union", items: [rules.length ? { type: "rules", rules } : { type: "empty" }] };
  if (Array.isArray(groups) && groups.length) body.groups = groups;
  return body;
}

export function fromRules(rules: readonly Rule[]): Links | null {
  const links: Links = {};
  for (const { include, selector } of rules) {
    if (selector.type === "files") {
      for (const file of selector.files as (FileRef & { origin: string })[])
        links[file.origin] = setPick(links[file.origin] ?? {}, fileTarget(file), include);
      continue;
    }
    const kb = selector.kb as string;
    const source = selector.source as string;
    let target: Target;
    if (selector.type === "kb") target = { level: "kb" };
    else if (selector.type === "source") target = { level: "source", source };
    else if (selector.type === "folder") target = { level: "folder", source, path: selector.folder as string };
    else return null;
    links[kb] = setPick(links[kb] ?? {}, target, include);
  }
  for (const kb of Object.keys(links)) if (!Object.values(links[kb]).some((pick) => pick.include)) delete links[kb];
  return links;
}

function canvasSelector(raw: unknown): Selector | null {
  if (!raw || typeof raw !== "object") return null;
  const node = raw as Record<string, unknown>;
  if (node.type === "leaf") return { type: "kb", kb: node.kb };
  const input = node.input as Record<string, unknown> | undefined;
  if (!input || input.type !== "leaf") return null;
  if (node.type === "source") return { type: "source", kb: input.kb, source: node.source };
  if (node.type === "folder") return { type: "folder", kb: input.kb, source: node.source, folder: node.folder };
  if (node.type === "files") return { type: "files", files: (node.files as FileRef[]).map((file) => ({ origin: input.kb as string, ...file })) };
  return null;
}

function kbsOf(selector: Selector): string[] {
  return selector.type === "files" ? (selector.files as { origin: string }[]).map((file) => file.origin) : [selector.kb as string];
}

export function fromExpression(raw: unknown): Links | null {
  const rules: Rule[] = [];
  const touched = new Set<string>();
  const visit = (node: unknown): boolean => {
    if (!node || typeof node !== "object") return false;
    const expression = node as Record<string, unknown>;
    if (expression.type === "empty") return true;
    if (expression.type === "union") return Array.isArray(expression.items) && expression.items.every(visit);
    if (expression.type === "rules") {
      const found: Rule[] = [];
      for (const rule of (expression.rules as { include: boolean; selector: unknown }[]) ?? []) {
        const selector = canvasSelector(rule.selector);
        if (!selector) return false;
        if (!rule.include && kbsOf(selector).some((kb) => touched.has(kb))) return false;
        found.push({ include: rule.include, selector });
      }
      for (const rule of found) for (const kb of kbsOf(rule.selector)) touched.add(kb);
      rules.push(...found);
      return true;
    }
    const selector = canvasSelector(expression);
    if (!selector) return false;
    for (const kb of kbsOf(selector)) touched.add(kb);
    rules.push({ include: true, selector });
    return true;
  };
  return visit(raw) ? fromRules(rules) : null;
}

export function fromDocuments(documents: readonly (FileRef & { origin: string })[]): Links {
  const links: Links = {};
  for (const doc of documents) links[doc.origin] = setFiles(links[doc.origin] ?? {}, [doc], true);
  return links;
}

export function sameLinks(a: Links, b: Links): boolean {
  return JSON.stringify(toRules(a)) === JSON.stringify(toRules(b));
}

const counted = (n: number, noun: string) => `${n.toLocaleString()} ${noun}${n === 1 ? "" : "s"}`;

function tally(picks: Pick[]): string {
  const parts: string[] = [];
  for (const [level, noun] of [["source", "source"], ["folder", "folder"], ["file", "file"]] as const) {
    const n = picks.filter((pick) => pick.level === level).length;
    if (n) parts.push(counted(n, noun));
  }
  return parts.join(", ");
}

export function describePicks(picks: Picks): string {
  const all = Object.values(picks);
  const kept = tally(all.filter((pick) => pick.include));
  const left = tally(all.filter((pick) => !pick.include));
  const base = picks[""]?.include ? ["everything", kept].filter(Boolean).join(" + ") : kept || "nothing";
  return left ? `${base} except ${left}` : base;
}

export interface TreeNode {
  key: string;
  name: string;
  target: Target;
  children: TreeNode[];
  docs: Doc[];
  doc?: Doc;
}

export function sourceName(kb: string, source: string): string {
  return source.startsWith(`${kb}~`) ? source.slice(kb.length + 1) : source;
}

export function buildTree(kb: string, docs: readonly Doc[]): TreeNode[] {
  const roots: TreeNode[] = [];
  const byKey = new Map<string, TreeNode>();
  const branch = (siblings: TreeNode[], name: string, target: Target): TreeNode => {
    const key = targetKey(target);
    let node = byKey.get(key);
    if (!node) {
      node = { key, name, target, children: [], docs: [] };
      byKey.set(key, node);
      siblings.push(node);
    }
    return node;
  };
  for (const doc of docs) {
    let node = branch(roots, sourceName(kb, doc.source), { level: "source", source: doc.source });
    node.docs.push(doc);
    const parts = doc.path.split("/");
    const file = parts.pop() || doc.path;
    parts.forEach((name, index) => {
      node = branch(node.children, name, { level: "folder", source: doc.source, path: parts.slice(0, index + 1).join("/") });
      node.docs.push(doc);
    });
    const target = fileTarget(doc);
    node.children.push({ key: targetKey(target), name: file, target, children: [], docs: [doc], doc });
  }
  const sort = (nodes: TreeNode[]) => {
    nodes.sort((a, b) => Number(!!a.doc) - Number(!!b.doc) || a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: "base" }));
    for (const node of nodes) sort(node.children);
  };
  sort(roots);
  return roots;
}

function globPattern(glob: string): RegExp {
  let out = "";
  for (let i = 0; i < glob.length; i++) {
    const char = glob[i];
    if (char === "*" && glob[i + 1] === "*") {
      const slash = glob[i + 2] === "/";
      out += slash ? "(?:.*/)?" : ".*";
      i += slash ? 2 : 1;
    } else if (char === "*") out += "[^/]*";
    else if (char === "?") out += "[^/]";
    else out += char.replace(/[\\^$.|+()[\]{}]/g, "\\$&");
  }
  return new RegExp(`^${out}$`, "i");
}

export function nameMatcher(kb: string, query: string): ((doc: Doc) => boolean) | null {
  const tests = query.trim().split(/[\s,]+/).filter(Boolean).map((term) => {
    if (!/[*?]/.test(term)) {
      const wanted = term.toLowerCase();
      return (full: string) => full.toLowerCase().includes(wanted);
    }
    const pattern = globPattern(term.replace(/^\/+/, ""));
    if (!term.includes("/")) return (full: string) => pattern.test(full.slice(full.lastIndexOf("/") + 1));
    return (full: string) => pattern.test(full) || pattern.test(full.slice(full.indexOf("/") + 1));
  });
  if (!tests.length) return null;
  const every = !/,/.test(query);
  return (doc) => {
    const full = `${sourceName(kb, doc.source)}/${doc.path}`;
    return every ? tests.every((test) => test(full)) : tests.some((test) => test(full));
  };
}

export function modelId(name: string): string {
  return name.toLowerCase().normalize("NFKD").replace(/[\u0300-\u036f]/g, "").replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 48).replace(/-+$/, "");
}

export function nameProblem(name: string, taken: readonly string[]): string | null {
  const id = modelId(name);
  if (!id) return "Give it a name.";
  if (id.length < 3) return "Use at least 3 letters or numbers.";
  if (taken.includes(id)) return `A knowledge base named ${id} already exists.`;
  return null;
}

export interface Point {
  x: number;
  y: number;
}

export interface Box extends Point {
  width: number;
  height: number;
}

export const SOURCE_CARD = { width: 236, height: 72 };
export const MODEL_CARD = { width: 300, head: 58, row: 36, foot: 44 };
const GAP = 24;
const COLUMN = 600;

export function modelHeight(rows: number): number {
  return MODEL_CARD.head + Math.max(1, rows) * MODEL_CARD.row + MODEL_CARD.foot;
}

export function arrange(sources: readonly string[], models: readonly { id: string; kbs: readonly string[] }[], held: Record<string, Point>): Record<string, Point> {
  const out: Record<string, Point> = {};
  sources.forEach((kb, index) => { out[`kb:${kb}`] = held[`kb:${kb}`] ?? { x: 0, y: index * (SOURCE_CARD.height + GAP) }; });
  let y = 0;
  for (const model of models) {
    out[`model:${model.id}`] = held[`model:${model.id}`] ?? { x: COLUMN, y };
    y += modelHeight(model.kbs.length) + GAP;
  }
  return out;
}

export function bounds(boxes: readonly Box[]): Box {
  if (!boxes.length) return { x: 0, y: 0, width: 1, height: 1 };
  const x = Math.min(...boxes.map((box) => box.x));
  const y = Math.min(...boxes.map((box) => box.y));
  return { x, y, width: Math.max(...boxes.map((box) => box.x + box.width)) - x, height: Math.max(...boxes.map((box) => box.y + box.height)) - y };
}

export interface View extends Point {
  k: number;
}

export const ZOOM = { min: 0.2, max: 2 };

export function zoomAt(view: View, at: Point, factor: number): View {
  const k = Math.min(ZOOM.max, Math.max(ZOOM.min, view.k * factor));
  return { k, x: at.x - ((at.x - view.x) / view.k) * k, y: at.y - ((at.y - view.y) / view.k) * k };
}

export function fitView(box: Box, room: { width: number; height: number }, pad = 48): View {
  const k = Math.min(1, Math.max(ZOOM.min, Math.min((room.width - pad * 2) / box.width, (room.height - pad * 2) / box.height)));
  return { k, x: (room.width - box.width * k) / 2 - box.x * k, y: Math.max(pad, (room.height - box.height * k) / 2) - box.y * k };
}

export function linkPath(from: Point, to: Point): string {
  const bend = Math.max(50, Math.abs(to.x - from.x) / 2);
  return `M${from.x},${from.y} C${from.x + bend},${from.y} ${to.x - bend},${to.y} ${to.x},${to.y}`;
}
