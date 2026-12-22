export type TableMode = "ask" | "sql";

export type TableRequest = { path: "/tables/ask" | "/tables/query"; body: { question?: string; sql?: string } };

export function requestFor(mode: TableMode, text: string): TableRequest {
  const value = text.trim();
  return mode === "sql" ? { path: "/tables/query", body: { sql: value } } : { path: "/tables/ask", body: { question: value } };
}

export function itemLink(row: { cells: { name: string; value: string }[] }): string | null {
  const cell = (row.cells ?? []).find((entry) => entry.name === "document");
  const value = cell?.value?.trim() ?? "";
  return value.startsWith("items/") && !value.includes("..") ? value : null;
}

export function isWebset(doc: { origin?: string | null }): boolean {
  return doc.origin === "exa_webset";
}
