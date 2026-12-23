import { useEffect, useMemo, useState } from "react";
import { api } from "../../api/client";
import { useViewerKnowledgeBase } from "../viewerScope";
import { Button } from "../../components/form";

export function useObjectUrl(load: (() => Promise<string>) | null, key: string) {
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!load) return;
    let cancelled = false;
    let created: string | null = null;
    setUrl(null);
    setError(null);
    load()
      .then((objectUrl) => {
        created = objectUrl;
        if (cancelled) URL.revokeObjectURL(objectUrl);
        else setUrl(objectUrl);
      })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : String(reason));
      });
    return () => {
      cancelled = true;
      if (created) URL.revokeObjectURL(created);
    };
  }, [key]);
  return { url, error };
}

export function ImageView({ documentId, name, caption }: { documentId: string; name: string; caption?: string | null }) {
  const knowledgeBase = useViewerKnowledgeBase();
  const { url, error } = useObjectUrl(() => api.mediaObjectUrl(documentId, knowledgeBase), documentId);
  const [zoom, setZoom] = useState<number | "fit">("fit");
  if (error) return <p className="error small viewer-pad">The image could not be loaded: {error}</p>;
  if (!url) return <ViewerLoading label="Loading the image…" />;
  const scale = zoom === "fit" ? null : zoom;
  return (
    <div className="image-view">
      <div className="image-view__bar">
        <Button variant="plain" className={`btn btn--small${zoom === "fit" ? " btn--active" : ""}`} onClick={() => setZoom("fit")}>
          Fit
        </Button>
        <Button variant="plain" className={`btn btn--small${zoom === 1 ? " btn--active" : ""}`} onClick={() => setZoom(1)}>
          100%
        </Button>
        <Button variant="icon" size="small"
          aria-label="Zoom out"
          onClick={() => setZoom((z) => Math.max(0.1, (z === "fit" ? 1 : z) / 1.25))}
        >
          −
        </Button>
        <Button variant="icon" size="small"
          aria-label="Zoom in"
          onClick={() => setZoom((z) => Math.min(8, (z === "fit" ? 1 : z) * 1.25))}
        >
          +
        </Button>
        {scale ? <span className="muted small">{Math.round(scale * 100)}%</span> : null}
      </div>
      <div className={`image-view__stage${zoom === "fit" ? " image-view__stage--fit" : ""}`}>
        <img
          src={url}
          alt={caption || name}
          style={scale ? { width: "auto", maxWidth: "none", transform: `scale(${scale})`, transformOrigin: "top left" } : undefined}
        />
      </div>
      {caption ? (
        <p className="image-view__caption">
          <span className="muted small">Indexed as · </span>
          {caption}
        </p>
      ) : null}
    </div>
  );
}

export function AudioView({
  source,
  path,
  mimeType,
  available,
  transcript,
  asOf,
}: {
  source: string;
  path: string;
  asOf?: string | null;
  mimeType: string | null;
  available: boolean;
  transcript: string | null;
}) {
  const knowledgeBase = useViewerKnowledgeBase();
  const { url, error } = useObjectUrl(
    available && mimeType ? () => api.documentRawObjectUrl({ source, path, mimeType, asOf, knowledgeBase }) : null,
    `${source}/${path}/${asOf ?? ""}`,
  );
  return (
    <div className="audio-view">
      {available ? (
        url ? (
          <audio controls src={url} className="audio-view__player" />
        ) : error ? (
          <p className="error small">The recording could not be loaded: {error}</p>
        ) : (
          <ViewerLoading label="Loading the recording…" />
        )
      ) : (
        <p className="muted small">The recording is not readable from this replica; its transcript is.</p>
      )}
      <h4 className="audio-view__heading">Transcript</h4>
      <div className="prose-view">{(transcript ?? "").trim() || <span className="muted">No transcript.</span>}</div>
    </div>
  );
}

export function HtmlView({ html, scripts = false }: { html: string; scripts?: boolean }) {
  const policy = scripts
    ? "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; frame-src 'self' data: blob:"
    : "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:";
  const guarded = `<meta http-equiv="Content-Security-Policy" content="${policy}">` + `<base target="_blank">` + html;
  return (
    <iframe
      className="html-view"
      sandbox={scripts ? "allow-scripts" : ""}
      srcDoc={guarded}
      title="HTML preview"
      referrerPolicy="no-referrer"
    />
  );
}

export function PageView({
  source,
  path,
  url,
  asOf,
}: {
  source: string;
  path: string;
  url: string;
  asOf?: string | null;
}) {
  const [html, setHtml] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [assets, setAssets] = useState(true);
  const knowledgeBase = useViewerKnowledgeBase();
  useEffect(() => {
    let cancelled = false;
    setHtml(null);
    setError(null);
    api
      .documentPageHtml({ source, path, asOf, knowledgeBase })
      .then((text) => {
        if (!cancelled) setHtml(text);
      })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : String(reason));
      });
    return () => {
      cancelled = true;
    };
  }, [source, path, asOf, knowledgeBase]);
  const srcDoc = useMemo(() => (html === null ? null : guardPage(html, url, assets)), [html, url, assets]);
  if (error) return <p className="error small viewer-pad">The page snapshot could not be loaded: {error}</p>;
  if (srcDoc === null) return <ViewerLoading label="Loading the page…" />;
  return (
    <div className="page-view">
      <div className="image-view__bar">
        <Button variant="plain"
          className={`btn btn--small${assets ? " btn--active" : ""}`}
          aria-pressed={assets}
          onClick={() => setAssets((value) => !value)}
          title="Fetch the page's stylesheets, images and fonts from its site. Scripts never run."
        >
          Styles &amp; images
        </Button>
        <span className="muted small page-view__note">As indexed · scripts off</span>
        <span className="viewer__spacer" />
        <a className="btn btn--small btn--ghost" href={url} target="_blank" rel="noopener noreferrer" title={url}>
          Open live page ↗
        </a>
      </div>
      <iframe
        key={assets ? "assets" : "offline"}
        className="html-view page-view__frame"
        sandbox=""
        srcDoc={srcDoc}
        title="Web page as indexed"
        referrerPolicy="no-referrer"
      />
    </div>
  );
}

const DOCTYPE = /^\s*(<!doctype[^>]*>)/i;
const META_REFRESH = /<meta[^>]+http-equiv\s*=\s*["']?refresh[^>]*>/gi;

export function guardPage(html: string, url: string, assets: boolean): string {
  const remote = assets ? " https: http:" : "";
  const policy =
    `default-src 'none'; style-src 'unsafe-inline'${remote}; img-src data:${remote}; ` +
    `font-src data:${remote}; media-src${remote || " 'none'"}`;
  const doctype = html.match(DOCTYPE)?.[1] ?? "<!doctype html>";
  const body = html.replace(DOCTYPE, "").replace(META_REFRESH, "");
  return (
    doctype +
    `<meta http-equiv="Content-Security-Policy" content="${policy}">` +
    `<base href="${escapeAttribute(url)}" target="_blank">` +
    body
  );
}

function escapeAttribute(value: string): string {
  return value.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
}

export function SvgView({ text }: { text: string }) {
  const url = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(text)}`;
  return (
    <div className="image-view">
      <div className="image-view__stage image-view__stage--fit image-view__stage--checker">
        <img src={url} alt="SVG preview" />
      </div>
    </div>
  );
}

export function ViewerLoading({ label }: { label: string }) {
  return (
    <div className="centered muted small viewer-pad">
      <span className="spinner" /> {label}
    </div>
  );
}
