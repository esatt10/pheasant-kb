import { Button } from "../components/form";
import { Icon } from "../shell/Icon";
import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { Citation } from "../api/types";
import type { OpenFile } from "../state/browserNavigation";
import { placeLabel } from "../browser/moments";
import { captureLabel, dayLabel } from "./trustModel";

const SOURCE_PREVIEW_COUNT = 3;

export function sectionLabel(headingPath: string | undefined): string | undefined {
  if (!headingPath) return undefined;
  const crumbs = headingPath.split(">").map((crumb) => crumb.trim()).filter(Boolean);
  return crumbs.length ? crumbs[crumbs.length - 1] : undefined;
}

export function openable(citation: Citation): boolean {
  return Boolean(citation.relative_path && citation.source_id && citation.origin !== "live");
}

export function citedFile(citation: Citation): OpenFile {
  const web = citation.type === "web_page";
  return {
    source: citation.source_id as string,
    path: citation.relative_path as string,
    chunkId: citation.chunk_id ?? null,
    passage: citation.chunk_id ? null : citation.snippet || null,
    awaitIndex: web && !citation.as_of,
    asOf: citation.as_of ?? null,
    place: citation.place ?? null,
  };
}

export function webLink(citation: Citation): string | undefined {
  if (citation.type !== "web_page" || !citation.url) return undefined;
  return /^https?:\/\//i.test(citation.url) ? citation.url : undefined;
}

function chipTooltip(citation: Citation): string {
  const snippet = citation.snippet.slice(0, 300);
  return citation.heading_path ? `${citation.heading_path}\n\n${snippet}` : snippet;
}

export function SourceStrip({
  citations,
  activeChunkId,
  onSelect,
  onVisualize,
  onOpen,
}: {
  citations: Citation[];
  activeChunkId?: string | null;
  onSelect: (citation: Citation) => void;
  onVisualize?: (citation: Citation) => void;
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
        const capture = captureLabel(citation);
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
          <span
            key={citation.index}
            className={`source-chip-wrap${citation.used ? "" : " source-chip-wrap--unused"}${
              activeChunkId && citation.chunk_id === activeChunkId ? " source-chip-wrap--active" : ""
            }`}
          >
          <Button variant="plain"
            className="source-chip"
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
                  : citation.origin === "live"
                    ? (citation.title ?? citation.relative_path)
                    : (citation.relative_path ?? citation.title)}
            </span>
            {knowledge ? (
              <span className="source-chip__memory" title={`asserted ${knowledge.asserted_at ?? "unknown"}`}>
                {knowledge.scope ?? "artifact"}
              </span>
            ) : null}
            {capture ? (
              <span className="source-chip__memory source-chip__capture" title={capture}>
                {capture}
              </span>
            ) : null}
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
            {citation.origin === "served" ? (
              <span className="source-chip__memory" title={`From ${citation.knowledge_base}${citation.served_by ? `, served by ${citation.served_by}` : ""}. Not stored here.`}>
                {citation.served_by ?? citation.knowledge_base}
              </span>
            ) : null}
            {citation.type === "web_page" ? (
              <span className="source-chip__memory" title={`read ${citation.read_at ?? "just now"}`}>
                {citation.as_of ? `web, ${dayLabel(citation.as_of)}` : "web"}
              </span>
            ) : null}
            {citation.version && !citation.version.current ? (
              <span
                className="source-chip__memory"
                title={`This version was current from ${dayLabel(citation.version.from)}`}
              >
                {citation.version.removed_since ? "since removed" : "since changed"}
              </span>
            ) : null}
            {placeLabel(citation.place) ? <span className="source-chip__memory">{placeLabel(citation.place)}</span> : null}
            {section && !placeLabel(citation.place) ? <span className="source-chip__section">{section}</span> : null}
          </Button>
          {citation.attribution?.open?.startsWith("/") ? (
            <Link className="source-chip__visualize source-chip__words" to={citation.attribution.open}>Open the conversation</Link>
          ) : null}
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
              <Icon name="web" size={16} />
            </a>
          ) : null}
          {onOpen && openable(citation) ? (
            <Button variant="plain"
              type="button"
              className="source-chip__visualize"
              onClick={() => onOpen(citation)}
              title="Open this file at the cited passage"
              aria-label={`Open source ${citation.index}`}
            >
              <Icon name="file" size={16} />
            </Button>
          ) : null}
          {onVisualize ? (
            <Button variant="plain"
              type="button"
              className="source-chip__visualize"
              onClick={() => onVisualize(citation)}
              title="Draw a diagram of this passage"
              aria-label={`Draw a diagram of source ${citation.index}`}
            >
              <Icon name="diagram" size={16} />
            </Button>
          ) : null}
          </span>
        );
      })}
      {hiddenCount > 0 ? (
        <Button variant="plain"
          type="button"
          className="sources-strip__toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((value) => !value)}
        >
          {expanded ? "▾" : "▸"} {expanded ? "Hide" : "Show"} {hiddenCount} more sources
        </Button>
      ) : null}
    </div>
  );
}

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
          <Icon name="web" size={16} />
        </a>
      ) : null}
      {citation.item_id && citation.source_id ? (
        <Button variant="plain"
          type="button"
          className="source-chip__visualize source-chip__words"
          data-permission="sources.manage"
          disabled={keep.isPending || keep.isSuccess}
          onClick={() => keep.mutate()}
          title={keep.error ? (keep.error as Error).message : "Keep a copy here, so it is indexed and searched like a document"}
          aria-label={`Keep source ${citation.index}`}
        >
          {keep.isSuccess ? "kept" : keep.isPending ? "…" : keep.isError ? "not kept" : "keep"}
        </Button>
      ) : null}
    </>
  );
}
