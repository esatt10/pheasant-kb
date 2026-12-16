import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { Citation } from "../api/types";
import type { OpenFile } from "../state/browserNavigation";

const SOURCE_PREVIEW_COUNT = 3;

/**
 * The innermost section of a breadcrumb — "§ 12.3 Governing Law" out of
 * "MASTER SERVICES AGREEMENT > Article IV … > § 12.3 Governing Law".
 *
 * A chip has room for one short label, and the innermost crumb is the
 * informative one: the ancestors are mostly shared across every hit in the
 * document, so they distinguish nothing here. The full path goes in the
 * tooltip, where there is space for it.
 */
export function sectionLabel(headingPath: string | undefined): string | undefined {
  if (!headingPath) return undefined;
  const crumbs = headingPath.split(">").map((crumb) => crumb.trim()).filter(Boolean);
  return crumbs.length ? crumbs[crumbs.length - 1] : undefined;
}

/** A citation the viewer can open: a document, not a remembered assertion. */
export function openable(citation: Citation): boolean {
  // A live result is not a file here; its link opens it where it lives.
  return Boolean(citation.relative_path && citation.source_id && citation.origin !== "live");
}

/**
 * Where a citation opens in the viewer. A page web research kept names the
 * document its sync is writing and no chunk, so it is opened at its cited
 * text and waits the seconds the sync takes.
 */
export function citedFile(citation: Citation): OpenFile {
  const web = citation.type === "web_page";
  return {
    source: citation.source_id as string,
    path: citation.relative_path as string,
    chunkId: citation.chunk_id ?? null,
    passage: citation.chunk_id ? null : citation.snippet || null,
    awaitIndex: web,
  };
}

/** A page web research read, linked where it lives: only http(s), never a script URL. */
export function webLink(citation: Citation): string | undefined {
  if (citation.type !== "web_page" || !citation.url) return undefined;
  return /^https?:\/\//i.test(citation.url) ? citation.url : undefined;
}

function chipTooltip(citation: Citation): string {
  const snippet = citation.snippet.slice(0, 300);
  return citation.heading_path ? `${citation.heading_path}\n\n${snippet}` : snippet;
}

/**
 * The citation row under an answer.
 *
 * Cited passages come first and at full strength. A short preview keeps a
 * long retrieval from burying the answer; the rest remain one click away at
 * reduced emphasis when they were retrieved but not cited.
 *
 * For a source with a taxonomy the chip also names the section the passage came
 * from. On a long structured document — a contract, a standard — the file name
 * alone is nearly no information, since every citation carries the same one.
 */
export function SourceStrip({
  citations,
  activeChunkId,
  onSelect,
  onVisualize,
  onOpen,
}: {
  citations: Citation[];
  /** The passage open in the viewer, whose chip is marked as the selected one. */
  activeChunkId?: string | null;
  onSelect: (citation: Citation) => void;
  /** "Visualize this passage": a diagram grounded in this one source. */
  onVisualize?: (citation: Citation) => void;
  /** Open the cited file in the viewer beside the chat, at the cited passage. */
  onOpen?: (citation: Citation) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const monitor = useQuery({ queryKey: ["ingest-monitor"], queryFn: api.ingestMonitor });
  const ordered = [...citations].sort((a, b) => Number(b.used) - Number(a.used) || a.index - b.index);
  const hiddenCount = Math.max(0, ordered.length - SOURCE_PREVIEW_COUNT);
  const visible = expanded ? ordered : ordered.slice(0, SOURCE_PREVIEW_COUNT);
  return (
    <div className="sources-strip">
      {visible.map((citation) => {
        const section = sectionLabel(citation.heading_path);
        const knowledge = citation.artifact ?? citation.memory;
        const web = webLink(citation);
        const detection = monitor.data?.sources.find((row) => row.source === citation.source_id)?.freshness.detection;
        const provider = detection?.last_provider_check_at
          ? `Source provider last checked ${new Date(detection.last_provider_check_at).toLocaleString()}`
          : "Source provider check unknown";
        const coverage = detection?.coverage
          ? ` · ${detection.coverage.checked}/${detection.coverage.listed ?? "?"} pages checked`
          : " · coverage unknown";
        return (
          <span key={citation.index} className="source-chip-wrap">
          <button
            className={`source-chip${citation.used ? "" : " source-chip--unused"}${
              activeChunkId && citation.chunk_id === activeChunkId ? " source-chip--active" : ""
            }`}
            aria-pressed={activeChunkId ? citation.chunk_id === activeChunkId : undefined}
            onClick={() => onSelect(citation)}
            title={`${chipTooltip(citation)}\n\n${provider} · ${detection?.schedule ?? "Detection schedule unknown"}${coverage}`}
          >
            <span className="source-chip__n">{citation.index}</span>
            <span className="source-chip__label">
              {knowledge
                ? (knowledge.subject ?? "knowledge artifact")
                : citation.type === "web_page"
                  ? (citation.site ?? citation.title)
                  : (citation.relative_path ?? citation.title)}
            </span>
            {/* A reader who cannot tell a remembered assertion from a document
                cannot catch a bad memory — and the path a memory cites is
                `org/mem-2026….md`, which says nothing. */}
            {knowledge ? (
              <span className="source-chip__memory" title={`asserted ${knowledge.asserted_at ?? "unknown"}`}>
                {knowledge.scope ?? "artifact"}
              </span>
            ) : null}
            {/* Read from a file added with the question, before it was indexed. */}
            {citation.origin === "attachment" ? (
              <span className="source-chip__memory" title="Added just now, not yet indexed">
                just added
              </span>
            ) : null}
            {citation.origin === "live" ? (
              <span className="source-chip__memory" title="Read from a live source just now, not stored here">
                live
              </span>
            ) : null}
            {citation.type === "web_page" ? (
              <span className="source-chip__memory" title={`read ${citation.read_at ?? "just now"}`}>
                web
              </span>
            ) : null}
            {section ? <span className="source-chip__section">{section}</span> : null}
            <span className="source-chip__section">{detection?.last_provider_check_at ? "source checked" : "check unknown"}</span>
          </button>
          {citation.origin === "live" ? <LiveActions citation={citation} /> : null}
          {web ? (
            <a
              className="source-chip__visualize"
              href={web}
              target="_blank"
              rel="noopener noreferrer"
              title={`Open ${citation.title} on ${citation.site ?? "the web"}`}
              aria-label={`Open web source ${citation.index}`}
            >
              ↗
            </a>
          ) : null}
          {onOpen && openable(citation) ? (
            <button
              type="button"
              className="source-chip__visualize"
              onClick={() => onOpen(citation)}
              title="Open this file at the cited passage"
              aria-label={`Open source ${citation.index}`}
            >
              ↗
            </button>
          ) : null}
          {onVisualize ? (
            <button
              type="button"
              className="source-chip__visualize"
              onClick={() => onVisualize(citation)}
              title="Draw a diagram of this passage"
              aria-label={`Draw a diagram of source ${citation.index}`}
            >
              ◇
            </button>
          ) : null}
          </span>
        );
      })}
      {hiddenCount > 0 ? (
        <button
          type="button"
          className="sources-strip__toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((value) => !value)}
        >
          {expanded ? "▾" : "▸"} {expanded ? "Hide" : "Show"} {hiddenCount} more sources
        </button>
      ) : null}
    </div>
  );
}

/** A live result's link, and Keep: read it whole and index it here. */
function LiveActions({ citation }: { citation: Citation }) {
  const queryClient = useQueryClient();
  const keep = useMutation({
    mutationFn: () => api.keepLiveItem(String(citation.source_id), String(citation.item_id)),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["live-sources"] }),
  });
  return (
    <>
      {citation.url ? (
        <a
          className="source-chip__visualize"
          href={citation.url}
          target="_blank"
          rel="noreferrer noopener"
          title="Open it where it lives"
          aria-label={`Open source ${citation.index} in its own system`}
        >
          ↗
        </a>
      ) : null}
      {citation.item_id && citation.source_id ? (
        <button
          type="button"
          className="source-chip__visualize"
          data-permission="sources.manage"
          disabled={keep.isPending || keep.isSuccess}
          onClick={() => keep.mutate()}
          title={keep.error ? (keep.error as Error).message : "Keep a copy here, so it is indexed and searched like a document"}
          aria-label={`Keep source ${citation.index}`}
        >
          {keep.isSuccess ? "kept" : keep.isPending ? "…" : keep.isError ? "not kept" : "keep"}
        </button>
      ) : null}
    </>
  );
}
