import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useSession } from "@pheasant/ui/state/session";
import type { OutputNode, RunOutput, RunOutputs } from "./types";

/**
 * What a run made, and where it went. Before this the run view showed one
 * "Open saved artifact" button: nobody could see the folder the files were
 * saved to, which files there were, or how to open that folder where it is
 * indexed. Every entry here names its full location, lists its files as a
 * tree, and opens the folder in the taxonomy view.
 */

const KIND: Record<string, string> = {
  artifact: "Saved in the artifacts source",
  file: "Written to the exports volume",
  connection: "Committed through a connection",
  record: "Kept with the run",
  draft: "Not saved yet",
};

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function CopyPath({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button type="button" className="btn btn--small btn--ghost" aria-label={`Copy ${value}`}
      onClick={() => {
        void navigator.clipboard?.writeText(value).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); });
      }}>{copied ? "Copied" : "Copy path"}</button>
  );
}

function Tree({ nodes, onOpen }: { nodes: OutputNode[]; onOpen?: (path: string) => void }) {
  return (
    <ul className="hx-tree" role="group">
      {nodes.map((node) => node.type === "folder" ? (
        <li key={node.path} className="hx-tree__folder">
          <details open>
            <summary><span aria-hidden="true">▸</span> {node.name}/ <span className="muted small">{node.files} {node.files === 1 ? "file" : "files"}</span></summary>
            <Tree nodes={node.children} onOpen={onOpen} />
          </details>
        </li>
      ) : (
        <li key={node.path} className="hx-tree__file">
          {onOpen ? (
            <button type="button" className="hx-linklike" onClick={() => onOpen(node.path)} title={`Open ${node.path}`}>{node.name}</button>
          ) : <span>{node.name}</span>}
          <span className="muted small"> {formatBytes(node.bytes)}{node.media_type ? ` · ${node.media_type}` : ""}</span>
          {node.description ? <span className="muted small hx-tree__desc"> {node.description}</span> : null}
        </li>
      ))}
    </ul>
  );
}

function OutputEntry({ item }: { item: RunOutput }) {
  const { dispatch } = useSession();
  const navigate = useNavigate();
  const taxonomy = item.links.taxonomy;
  const openFolder = taxonomy ? () => {
    dispatch({ type: "open-browser", source: taxonomy.source, path: taxonomy.path });
    navigate("/");
  } : undefined;
  const openFile = taxonomy && item.saved ? (path: string) => {
    dispatch({ type: "open-file", file: { source: taxonomy.source, path: `${taxonomy.path}/${path}` } });
    navigate("/");
  } : undefined;
  return (
    <article className={`hx-outputs__item hx-outputs__item--${item.state}`} aria-label={item.title ?? item.kind}>
      <div className="hx-outputs__head">
        <div>
          <p className="hx-eyebrow">{KIND[item.kind] ?? item.kind}{item.state === "pending" ? " · saving" : item.state === "removed" ? " · removed" : ""}</p>
          <strong>{item.title ?? "Result"}</strong>
          {item.files.length ? <span className="muted small"> · {item.files.length} {item.files.length === 1 ? "file" : "files"}{item.bytes ? `, ${formatBytes(item.bytes)}` : ""}</span> : null}
        </div>
        <div className="hx-output__links">
          {item.links.artifact ? <Link className="btn btn--small btn--primary" to={item.links.artifact}>Open in Artifacts</Link> : null}
          {openFolder ? <button type="button" className="btn btn--small" onClick={openFolder}>Show folder in Taxonomy</button> : null}
          {item.links.pull_request ? <a className="btn btn--small" href={item.links.pull_request} target="_blank" rel="noreferrer">Open pull request</a> : null}
        </div>
      </div>
      {item.location ? (
        <p className="hx-outputs__where">
          <span className="muted small">Saved to</span> <code className="mono">{item.location}{item.folder && item.kind === "artifact" ? "/" : ""}</code>
          <CopyPath value={item.location} />
          {item.index_status && item.index_status !== "indexed" ? <span className="muted small"> · {item.index_status === "pending" ? "being indexed: the taxonomy shows it once that finishes" : item.index_status}</span> : null}
        </p>
      ) : null}
      {item.detail ? <p className="muted small">{item.detail}</p> : null}
      {item.tree.length ? <Tree nodes={item.tree} onOpen={openFile} /> : null}
    </article>
  );
}

export function OutputsPanel({ outputs }: { outputs?: RunOutputs | null }) {
  const items = outputs?.outputs ?? [];
  if (!items.length) return null;
  return (
    <section className="hx-outputs card" aria-labelledby="hx-outputs-title">
      <div className="hx-section-head">
        <h3 id="hx-outputs-title" className="hx-h2">Outputs</h3>
        <span className="muted small">{outputs!.summary.saved} saved · {outputs!.summary.files} files</span>
      </div>
      {items.map((item, index) => <OutputEntry key={item.operation_id ?? `draft-${index}`} item={item} />)}
    </section>
  );
}
