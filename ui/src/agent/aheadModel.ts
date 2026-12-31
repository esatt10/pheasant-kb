import type { FoundPassages, SearchResultItem } from "../api/types";

const FEWEST_WORDS = 3;
const MOST_CHARS = 400;
const SHOWN = 3;

export function settledWords(draft: string): string {
  const said = draft.trim().replace(/\s+/g, " ");
  if (said.length > MOST_CHARS || /^[@/]/.test(said)) return "";
  return said.split(" ").length >= FEWEST_WORDS ? said : "";
}

export function foundIn(results: SearchResultItem[]): FoundPassages {
  const pages = new Map<string, FoundPassages["passages"][number]>();
  for (const one of results) {
    const path = String(one.relative_path ?? one.title ?? "");
    if (!path || pages.has(path)) continue;
    pages.set(path, {
      title: String(one.title ?? path),
      relative_path: path,
      source_id: String(one.source_id ?? ""),
      preview: String((one.chunks as { text_preview?: string }[] | undefined)?.[0]?.text_preview ?? one.summary ?? "").slice(0, 160),
    });
  }
  return { found: results.length, passages: [...pages.values()].slice(0, SHOWN) };
}
