export interface ScopeOfSources {
  sourceFilter: string | null;
  alsoSources: string[];
  pathScope: { source: string; path: string; kind: "folder" | "file" } | null;
}

export type SourceCheck = "on" | "partial" | "off";

export function selectedSources(scope: ScopeOfSources): string[] {
  return [scope.sourceFilter, ...scope.alsoSources].filter((name): name is string => Boolean(name));
}

export function sourceCheck(scope: ScopeOfSources, source: string): SourceCheck {
  if (scope.pathScope) return scope.pathScope.source === source ? "partial" : "off";
  return selectedSources(scope).includes(source) ? "on" : "off";
}

export function withSources(names: string[]): ScopeOfSources {
  const unique = [...new Set(names)];
  return { sourceFilter: unique[0] ?? null, alsoSources: unique.slice(1), pathScope: null };
}

export function toggledSource(scope: ScopeOfSources, source: string): ScopeOfSources {
  const selected = selectedSources(scope);
  if (sourceCheck(scope, source) === "on") return withSources(selected.filter((name) => name !== source));
  return withSources([...selected, source]);
}

export function scopeSentence(scope: ScopeOfSources, total: number, type: string | null): string {
  const kind = type ? `${type} ` : "";
  if (scope.pathScope) {
    return `Asking only the ${scope.pathScope.kind} ${scope.pathScope.source}/${scope.pathScope.path}. Tick a source to ask whole sources instead.`;
  }
  const chosen = selectedSources(scope).length;
  if (!chosen) return type ? `Asking every ${type} source.` : "Asking every source.";
  return `Asking ${chosen} of ${total} ${total === 1 ? "source" : "sources"}${kind ? `, ${type} only` : ""}.`;
}
