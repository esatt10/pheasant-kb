import { request } from "./client";
import type { DocumentContent, InventoryDocument, InventoryListingPage, TaxonomyNode, TaxonomyResponse } from "./types";

export type CatalogFile = {
  id: string;
  source: string;
  path: string;
  description?: string;
  taxonomy?: string[][];
  size?: number;
};

// Always send the requested scope explicitly, even if the UI changes KB while
// a request is in flight. Never fall back to the currently selected KB.
function scoped(kb: string): RequestInit {
  if (!kb.trim()) throw new Error("A knowledge base is required to load the catalog.");
  return { headers: { "x-pheasant-knowledge-base": kb } };
}

function physicalPath(file: CatalogFile): string[][] {
  const folders = file.path.split(/[\\/]+/).filter(Boolean).slice(0, -1);
  return [[file.source, ...folders]];
}

function headingPaths(nodes: TaxonomyNode[], ancestors: string[] = []): string[][] {
  return nodes.flatMap((node) => {
    const path = [...ancestors, node.title];
    return node.children?.length ? headingPaths(node.children, path) : [path];
  });
}

export async function loadCatalog(kb: string): Promise<CatalogFile[]> {
  const options = scoped(kb);
  const documents: InventoryDocument[] = [];
  let offset = 0;
  for (;;) {
    const page = await request<InventoryListingPage>(`/documents?limit=500&offset=${offset}`, options);
    const rows = page.documents ?? [];
    documents.push(...rows);
    if (!page.pagination.has_more) break;
    if (!rows.length) throw new Error("Document pagination did not advance.");
    offset += rows.length;
  }

  return documents.map(({ id, source, path, size_bytes }) => ({
    id, source, path, ...(size_bytes != null ? { size: size_bytes } : {}),
  }));
}

// Folder browsing never waits for the optional heading indexes.
export async function addTaxonomy(kb: string, documents: CatalogFile[]): Promise<CatalogFile[]> {
  const options = scoped(kb);
  const outlines = new Map<string, Map<string, string[][]>>();
  const sources = [...new Set(documents.map((document) => document.source))];
  // Bound concurrent calls on a large workspace. A source with no outline,
  // a truncated outline, or unavailable taxonomy keeps its physical folders.
  for (let start = 0; start < sources.length; start += 4) {
    await Promise.all(sources.slice(start, start + 4).map(async (source) => {
      try {
        const params = new URLSearchParams({ source, max_nodes: "20000" });
        const result = await request<TaxonomyResponse>(`/taxonomy?${params}`, options);
        if (result.truncated) return;
        const byPath = new Map<string, string[][]>();
        for (const doc of result.documents) {
          const paths = headingPaths(doc.tree);
          if (paths.length) byPath.set(doc.relative_path, paths);
        }
        outlines.set(source, byPath);
      } catch {
        // Taxonomy is optional; inventory authorization is still enforced.
      }
    }));
  }
  return documents.map(document => ({
    ...document,
    taxonomy: outlines.get(document.source)?.get(document.path) ?? physicalPath(document),
  }));
}

export async function previewFile(kb: string, file: CatalogFile) {
  const params = new URLSearchParams({ source_name: file.source, path: file.path });
  const result = await request<DocumentContent>(`/documents/content?${params}`, scoped(kb));
  if (result.knowledge_base !== kb || result.document.id !== file.id || result.document.source !== file.source || result.document.path !== file.path) {
    throw new Error("The selected document has changed. Refresh the catalog and try again.");
  }
  return { digest: result.document.sha256 || result.document.last_indexed_at, text: result.content ? result.content.slice(0, 24000) + (result.truncated || result.content.length > 24000 ? "\n… Preview truncated" : "") : "" };
}
