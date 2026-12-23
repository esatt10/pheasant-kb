export interface CompositionEntry {
  kind?: string;
  read_only?: boolean;
}

export interface CompositionView {
  origins?: string[];
  selectors?: Record<string, unknown>[];
  file_count?: number;
  revision?: number | null;
}

export function isComposed(entry: CompositionEntry | null | undefined): boolean {
  if (!entry) return false;
  return entry.kind === "composed" || entry.read_only === true;
}

export function isReadOnlySource(composed: boolean, source: { owned?: boolean } | null | undefined): boolean {
  return composed && !source?.owned;
}

export function savedMessage(what: string, source: string | null | undefined): string {
  return source ? `${what} to ${source}` : what;
}

const OWN_ACTIONS = new Set(["browse", "export", "outline", "link", "remove"]);

export function builtActions<T extends { id: string }>(items: T[], built: boolean): T[] {
  return built ? items.filter((item) => OWN_ACTIONS.has(item.id) || item.id.startsWith("sync-")) : items;
}

export function builderHref(id: string): string {
  return `/builder?built=${encodeURIComponent(id)}`;
}

export function originsLine(origins: string[] | undefined): string {
  return origins?.length ? origins.join(", ") : "no origins";
}

export function compositionSummary(view: CompositionView): string {
  const files = view.file_count ?? 0;
  const parts = [`${files} ${files === 1 ? "file" : "files"}`];
  if (view.revision !== null && view.revision !== undefined) parts.push(`revision ${view.revision}`);
  return parts.join(" · ");
}

export function selectorLabel(selector: Record<string, unknown>): string {
  return Object.entries(selector)
    .map(([key, value]) => `${key} ${typeof value === "string" ? value : JSON.stringify(value)}`)
    .join(" · ");
}

export function readOnlyActions<T extends { permission?: string }>(items: T[], readOnly: boolean): T[] {
  return readOnly ? items.filter((item) => !item.permission) : items;
}
