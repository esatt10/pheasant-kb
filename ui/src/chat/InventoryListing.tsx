import { Button } from "../components/form";
import { useState } from "react";
import { api } from "../api/client";
import type {
  ChatAnswer,
  InventoryDocument,
  InventoryLink,
  InventoryPage,
} from "../api/types";

const LOAD_ALL_CAP = 5000;

type Inventory = NonNullable<ChatAnswer["inventory"]>;

export function InventoryListing({
  inventory,
  lead,
  onSelect,
  onOpen,
}: {
  inventory: Inventory;
  lead: string;
  onSelect: (nodeId: string | undefined) => void;
  onOpen?: (doc: { source: string; path: string }) => void;
}) {
  const page = inventory.page as InventoryPage;
  const first = inventory.result as {
    documents?: InventoryDocument[];
    links?: InventoryLink[];
    pagination?: { offset?: number };
  };
  const isLinks = page.endpoint === "/documents/links";
  const catchingUp = new Set((inventory.result as { catching_up?: string[] }).catching_up ?? []);
  const [documents, setDocuments] = useState<InventoryDocument[]>(first.documents ?? []);
  const [links, setLinks] = useState<InventoryLink[]>(first.links ?? []);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const start = first.pagination?.offset ?? 0;
  const loaded = isLinks ? links.length : documents.length;
  const remaining = Math.max(0, page.total - start - loaded);

  const fetchMore = async (all: boolean) => {
    setLoading(true);
    setError(null);
    try {
      let offset = start + loaded;
      let pulled = 0;
      do {
        const next = await api.inventoryPage(page.endpoint, page.params, offset, page.size);
        const rows = isLinks ? next.links ?? [] : next.documents ?? [];
        if (isLinks) setLinks((prev) => [...prev, ...(rows as InventoryLink[])]);
        else setDocuments((prev) => [...prev, ...(rows as InventoryDocument[])]);
        offset += rows.length;
        pulled += rows.length;
        if (!next.pagination.has_more || rows.length === 0) break;
      } while (all && pulled < LOAD_ALL_CAP);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="inv">
      <div className="inv__head">
        <span>{lead}</span>
        <span className="inv__count">
          {start + 1}–{start + loaded} of {page.total}
        </span>
      </div>
      <div className="inv__scroll">
        <table className="inv__table">
          <thead>
            {isLinks ? (
              <tr>
                <th>From</th>
                <th>Edge</th>
                <th>To</th>
              </tr>
            ) : (
              <tr>
                <th>Source</th>
                <th>Path</th>
                <th>Size</th>
                <th>Indexed</th>
              </tr>
            )}
          </thead>
          <tbody>
            {isLinks
              ? links.map((link, index) => (
                  <tr key={`${link.from.id}-${link.to.id}-${index}`}>
                    <td>
                      <PathButton doc={link.from} onSelect={onSelect} onOpen={onOpen} />
                    </td>
                    <td className="inv__edge">
                      {link.edge_types.join(", ")}
                      {link.cross_source ? <span className="pill">cross-source</span> : null}
                      {link.cross_source && catchingUp.has(link.from.source) ? (
                        <span className="pill" title="Searchable; its links to other sources are still being drawn">
                          catching up
                        </span>
                      ) : null}
                    </td>
                    <td>
                      <PathButton doc={link.to} onSelect={onSelect} onOpen={onOpen} />
                    </td>
                  </tr>
                ))
              : documents.map((doc) => (
                  <tr key={doc.id}>
                    <td>{doc.source}</td>
                    <td>
                      <PathButton doc={doc} onSelect={onSelect} onOpen={onOpen} bare />
                    </td>
                    <td>{size(doc.size_bytes)}</td>
                    <td>{(doc.last_indexed_at ?? "—").replace("T", " ").slice(0, 16)}</td>
                  </tr>
                ))}
          </tbody>
        </table>
      </div>
      <div className="inv__controls">
        {remaining > 0 ? (
          <>
            <Button size="small"
              type="button"
              disabled={loading}
              onClick={() => fetchMore(false)}
            >
              {loading ? "Loading…" : `Load ${Math.min(page.size, remaining)} more`}
            </Button>
            <Button size="small"
              type="button"
              disabled={loading}
              onClick={() => fetchMore(true)}
              title={`Pull the remaining rows into this table (up to ${LOAD_ALL_CAP})`}
            >
              Load all {remaining > LOAD_ALL_CAP ? `(first ${LOAD_ALL_CAP})` : remaining}
            </Button>
          </>
        ) : (
          <span className="inv__done">All {page.total} shown.</span>
        )}
        {error ? <span className="error">{error}</span> : null}
      </div>
    </div>
  );
}

function PathButton({
  doc,
  onSelect,
  onOpen,
  bare = false,
}: {
  doc: { id: string; source: string; path: string };
  onSelect: (nodeId: string | undefined) => void;
  onOpen?: (doc: { source: string; path: string }) => void;
  bare?: boolean;
}) {
  return (
    <>
      <Button variant="plain"
        type="button"
        className="inv__path"
        onClick={() => onSelect(doc.id)}
        title="Show this document in the graph"
      >
        {bare ? doc.path : `${doc.source}/${doc.path}`}
      </Button>
      {onOpen ? (
        <Button variant="plain"
          type="button"
          className="source-chip__visualize inv__open"
          onClick={() => onOpen({ source: doc.source, path: doc.path })}
          title="Open this file beside the chat"
          aria-label={`Open ${doc.path}`}
        >
          ↗
        </Button>
      ) : null}
    </>
  );
}

function size(bytes: number | null | undefined): string {
  let value = Number(bytes ?? 0);
  for (const unit of ["B", "KB", "MB", "GB"]) {
    if (value < 1024 || unit === "GB") return unit === "B" ? `${value} B` : `${value.toFixed(1)} ${unit}`;
    value /= 1024;
  }
  return `${value.toFixed(1)} GB`;
}

export function listingText(answer: string): { lead: string; body: string; footer: string } {
  const blocks = answer.split("\n\n");
  const lead = (blocks[0] ?? "")
    .replace(/\*\*|`/g, "")
    .replace(/ — showing [^.]*\./, ".");
  const kept = blocks
    .slice(1)
    .filter(
      (block) =>
        !/^\| (Source|From) \| (Path|Edge) \|/.test(block) &&
        !/^Showing /.test(block) &&
        !/^Page \d+ of \d+/.test(block),
    );
  return {
    lead,
    body: kept.filter((block) => !block.startsWith("_")).join("\n\n"),
    footer: kept.filter((block) => block.startsWith("_")).join("\n\n"),
  };
}
