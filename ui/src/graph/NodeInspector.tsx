import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Marked } from "marked";
import DOMPurify from "dompurify";
import { api } from "../api/client";
import { mathExtension, renderMath } from "../util/math";
import type { GraphLink, GraphNode } from "../api/types";
import { colorForNode } from "./graphStyles";
import { EntityCard, EntityChips } from "./EntityCard";
import { PilotEntityDetail } from "./PilotEntityDetail";
import { Button } from "../components/form";
import { WikiLink } from "../wiki/WikiLink";

const ENTITY_TYPES = new Set(["entity", "canonical_entity"]);

interface NodeInspectorProps {
  selectedId: string | null;
  nodes: GraphNode[];
  links: GraphLink[];
  onExpand: (nodeId: string, depth?: number) => void;
  onShowChunks: (nodeId: string) => void;
  onPivot: (nodeId: string) => void;
  onOpenFile?: (source: string, path: string) => void;
}

type Tab = "overview" | "relationships" | "content";
type View = "rich" | "raw";

const MARKDOWN_TYPES = new Set(["markdown_note", "document", "memory_record", "artifact_record"]);

const markdown = new Marked(mathExtension, { gfm: true, breaks: false });

function renderMarkdown(text: string): string {
  const html = markdown.parse(text, { async: false }) as string;
  return renderMath(DOMPurify.sanitize(html, { USE_PROFILES: { html: true } }));
}

const CONTENT_TYPES = new Set(["file", "document", "markdown_note", "memory_record", "artifact_record", "chunk"]);
const ARTIFACT_TYPES = new Set(["file", "document", "markdown_note", "memory_record", "artifact_record"]);
const OPENABLE_TYPES = new Set(["file", "document", "markdown_note", "image", "audio"]);

const HIDDEN_KEYS = new Set(["label", "type", "id", "knowledge_base_id"]);

export function NodeInspector({
  selectedId,
  nodes,
  links,
  onExpand,
  onShowChunks,
  onPivot,
  onOpenFile,
}: NodeInspectorProps) {
  const [tab, setTab] = useState<Tab>("overview");
  const [view, setView] = useState<View>("rich");
  const [entityId, setEntityId] = useState<string | null>(null);
  useEffect(() => setEntityId(null), [selectedId]);
  const nodeById = useMemo(() => new Map(nodes.map((n) => [n.id, n])), [nodes]);
  const node = selectedId ? nodeById.get(selectedId) : undefined;

  const explainQuery = useQuery({
    queryKey: ["explain", selectedId],
    queryFn: () => api.explain(selectedId as string),
    enabled: Boolean(selectedId),
  });

  const contentQuery = useQuery({
    queryKey: ["node-content", selectedId],
    queryFn: () => api.nodeContent(selectedId as string),
    enabled: Boolean(tab === "content" && selectedId && CONTENT_TYPES.has(node?.type ?? "")),
  });

  const relationships = useMemo(() => {
    if (!selectedId) return { outgoing: [], incoming: [] };
    const outgoing = links
      .filter((l) => l.source === selectedId)
      .map((l) => ({ other: l.target, type: l.type ?? "related" }));
    const incoming = links
      .filter((l) => l.target === selectedId)
      .map((l) => ({ other: l.source, type: l.type ?? "related" }));
    return { outgoing, incoming };
  }, [links, selectedId]);

  const mentioned = useMemo(
    () =>
      relationships.outgoing
        .filter((rel) => rel.type === "mentions" && ENTITY_TYPES.has(nodeById.get(rel.other)?.type ?? ""))
        .map((rel) => ({ id: rel.other, label: String(nodeById.get(rel.other)?.label ?? rel.other) })),
    [relationships, nodeById],
  );

  const body = contentQuery.data?.content || (node?.summary ? String(node.summary) : "");
  const isMarkdown =
    MARKDOWN_TYPES.has(node?.type ?? "") ||
    /\.(md|markdown)$/i.test(String(node?.relative_path ?? ""));

  if (!selectedId || !node) {
    return (
      <div className="inspector inspector--empty">
        <p style={{ margin: 0 }}>
          Select a node on the graph, or click a citation in an answer, to inspect its
          identity, relationships and indexed content.
        </p>
      </div>
    );
  }

  return (
    <div className="inspector">
      <div className="inspector__title">
        <span className="dot" style={{ background: colorForNode(node.type) }} />
        <div style={{ minWidth: 0 }}>
          <div className="inspector__label">{node.label ?? node.id}</div>
          <div className="muted small">{node.type}</div>
        </div>
      </div>

      {ENTITY_TYPES.has(node.type ?? "") && <PilotEntityDetail key={node.id} entityId={node.id} />}

      <div className="pane__actions">
        <Button size="small" onClick={() => onExpand(selectedId)}>
          Expand neighbourhood
        </Button>
        {ARTIFACT_TYPES.has(node.type ?? "") ? (
          <Button size="small" onClick={() => onShowChunks(selectedId)}>
            Show passages on graph
          </Button>
        ) : null}
        {onOpenFile && OPENABLE_TYPES.has(node.type ?? "") && node.source_id && node.relative_path ? (
          <Button size="small"
            onClick={() => onOpenFile(String(node.source_id), String(node.relative_path))}
            title="Open this file, rendered, beside the chat"
          >
            Open file
          </Button>
        ) : null}
      </div>

      <div className="tabs">
        <Button variant="plain"
          className={tab === "overview" ? "tab active" : "tab"}
          onClick={() => setTab("overview")}
        >
          Overview
        </Button>
        <Button variant="plain"
          className={tab === "relationships" ? "tab active" : "tab"}
          onClick={() => setTab("relationships")}
        >
          Links
        </Button>
        <Button variant="plain"
          className={tab === "content" ? "tab active" : "tab"}
          onClick={() => setTab("content")}
        >
          Content
        </Button>
      </div>

      {ENTITY_TYPES.has(node.type ?? "") ? <EntityCard id={selectedId} onOpenFile={onOpenFile} /> : null}
      <EntityChips entities={mentioned} onPick={setEntityId} />
      {entityId && entityId !== selectedId ? (
        <EntityCard id={entityId} onOpenFile={onOpenFile} onClose={() => setEntityId(null)} />
      ) : null}

      {tab === "overview" && (
        <div className="kv">
          {flattenAttributes(node).map(([key, value]) => (
            <div className="kv__row" key={key}>
              <span className="kv__key">{key.replace(/_/g, " ")}</span>
              <span className="kv__value">{value}</span>
            </div>
          ))}
          {explainQuery.data?.explanation && (
            <p className="explanation">{explainQuery.data.explanation}</p>
          )}
          {explainQuery.data?.wiki ? <WikiLink page={explainQuery.data.wiki} /> : null}
        </div>
      )}

      {tab === "relationships" && (
        <div>
          <RelGroup
            title="Outgoing"
            items={relationships.outgoing}
            nodeById={nodeById}
            onPivot={onPivot}
          />
          <RelGroup
            title="Incoming"
            items={relationships.incoming}
            nodeById={nodeById}
            onPivot={onPivot}
          />
        </div>
      )}

      {tab === "content" && (
        <div className="inspector__tabbody">
          {contentQuery.isLoading ? (
            <p className="muted small">
              <span className="spinner" /> Loading content…
            </p>
          ) : body ? (
            <>
              {isMarkdown ? (
                <div className="content-toolbar">
                  <Button variant="plain"
                    className={view === "rich" ? "btn btn--small active" : "btn btn--small"}
                    onClick={() => setView("rich")}
                  >
                    Rendered
                  </Button>
                  <Button variant="plain"
                    className={view === "raw" ? "btn btn--small active" : "btn btn--small"}
                    onClick={() => setView("raw")}
                  >
                    Raw
                  </Button>
                </div>
              ) : null}
              {isMarkdown && view === "rich" ? (
                <div
                  className="content-block content-block--rich"
                  dangerouslySetInnerHTML={{ __html: renderMarkdown(body) }}
                />
              ) : (
                <pre className="content-block">{body}</pre>
              )}
            </>
          ) : (
            <p className="muted small">No indexed content for this node type.</p>
          )}
        </div>
      )}
    </div>
  );
}

function RelGroup({
  title,
  items,
  nodeById,
  onPivot,
}: {
  title: string;
  items: { other: string; type: string }[];
  nodeById: Map<string, GraphNode>;
  onPivot: (id: string) => void;
}) {
  if (items.length === 0) {
    return (
      <div className="rel-group">
        <div className="rel-group__title">{title}</div>
        <span className="muted small">none</span>
      </div>
    );
  }
  return (
    <div className="rel-group">
      <div className="rel-group__title">
        {title} · {items.length}
      </div>
      {items.map((item, index) => (
        <Button variant="plain"
          key={`${item.type}-${item.other}-${index}`}
          className="rel-item"
          onClick={() => onPivot(item.other)}
          title={item.other}
        >
          <span className="rel-item__type">{item.type}</span>
          <span className="rel-item__node">{nodeById.get(item.other)?.label ?? item.other}</span>
        </Button>
      ))}
    </div>
  );
}

function flattenAttributes(node: GraphNode): [string, string][] {
  const rows: [string, string][] = [];
  const emitted = new Set<string>();

  const push = (key: string, value: unknown) => {
    if (value === null || value === undefined || value === "") return;
    if (HIDDEN_KEYS.has(key) || emitted.has(key)) return;
    if (Array.isArray(value)) {
      if (value.length === 0) return;
      emitted.add(key);
      rows.push([key, value.map((item) => String(item)).join(", ")]);
      return;
    }
    if (typeof value === "object") return;
    emitted.add(key);
    rows.push([key, String(value)]);
  };

  for (const [key, value] of Object.entries(node)) push(key, value);
  for (const [key, value] of Object.entries(node)) {
    if (value === null || typeof value !== "object" || Array.isArray(value)) continue;
    for (const [subKey, subValue] of Object.entries(value as Record<string, unknown>)) {
      if (emitted.has(subKey)) continue;
      push(subKey, subValue);
    }
    void key;
  }
  return rows;
}
