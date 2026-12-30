import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { CSSProperties, RefObject } from "react";
import { api } from "../../api/client";
import { useViewerKnowledgeBase } from "../viewerScope";
import { matchPassage, normalizeForMatch, usePassageHighlight } from "../passage";
import { ViewerLoading, useObjectUrl } from "./MediaViews";
import type { MediaBox } from "../../api/media";
import { Boxes } from "./Boxes";
import type { PDFDocumentProxy } from "./pdfjs";
import { Button } from "../../components/form";

const RENDER_MARGIN = "800px 0px";
const MIN_ZOOM = 0.25;
const MAX_ZOOM = 4;

export function PdfView({
  source,
  path,
  asOf,
  passage,
  passageAt = null,
  page = null,
  boxes,
}: {
  source: string;
  path: string;
  asOf?: string | null;
  passage: string | null;
  passageAt?: number | null;
  page?: number | null;
  boxes?: readonly MediaBox[];
}) {
  const [native, setNative] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [citedPage, setCitedPage] = useState<number | null>(null);

  if (native || failure) {
    return (
      <NativePdf
        source={source}
        path={path}
        asOf={asOf}
        failure={failure}
        citedPage={citedPage}
        onHighlights={() => setNative(false)}
      />
    );
  }
  return (
    <PdfPages
      source={source}
      path={path}
      asOf={asOf}
      passage={passage}
      passageAt={passageAt}
      cited={page}
      boxes={boxes}
      onCitedPage={setCitedPage}
      onNative={() => setNative(true)}
      onFail={setFailure}
    />
  );
}

function NativePdf({
  source,
  path,
  asOf,
  failure,
  citedPage,
  onHighlights,
}: {
  source: string;
  path: string;
  asOf?: string | null;
  failure: string | null;
  citedPage: number | null;
  onHighlights: () => void;
}) {
  const knowledgeBase = useViewerKnowledgeBase();
  const { url, error } = useObjectUrl(
    () => api.documentRawObjectUrl({ source, path, mimeType: "application/pdf", asOf, knowledgeBase }),
    `${source}/${path}/${asOf ?? ""}`,
  );
  if (error) return <p className="error small viewer-pad">The PDF could not be loaded: {error}</p>;
  if (!url) return <ViewerLoading label="Loading the PDF…" />;
  return (
    <div className="pdf-shell">
      <div className="pdf-bar">
        {failure ? (
          <span className="muted small">This PDF could not be drawn with highlights ({failure}).</span>
        ) : (
          <Button size="small" onClick={onHighlights}>
            Show highlights
          </Button>
        )}
        {citedPage ? <span className="muted small">cited passage on page {citedPage}</span> : null}
      </div>
      <iframe className="pdf-view" src={citedPage ? `${url}#page=${citedPage}` : url} title={path} />
    </div>
  );
}

export function searchOrder(pages: number, at: number | null): number[] {
  if (at === null || !Number.isFinite(at)) return Array.from({ length: pages }, (_, i) => i + 1);
  const start = Math.min(pages, Math.max(1, Math.round(at * (pages - 1)) + 1));
  const order = [start];
  for (let step = 1; order.length < pages; step += 1) {
    if (start + step <= pages) order.push(start + step);
    if (start - step >= 1) order.push(start - step);
  }
  return order;
}

function PdfPages({
  source,
  path,
  asOf,
  passage,
  passageAt,
  cited,
  boxes,
  onCitedPage,
  onNative,
  onFail,
}: {
  source: string;
  path: string;
  asOf?: string | null;
  passage: string | null;
  passageAt: number | null;
  cited: number | null;
  boxes?: readonly MediaBox[];
  onCitedPage: (page: number | null) => void;
  onNative: () => void;
  onFail: (reason: string) => void;
}) {
  const [doc, setDoc] = useState<PDFDocumentProxy | null>(null);
  const [base, setBase] = useState<{ width: number; height: number } | null>(null);
  const [fitWidth, setFitWidth] = useState(0);
  const [zoom, setZoom] = useState<number | "fit">("fit");
  const [target, setTarget] = useState<number | null>(null);
  const [locating, setLocating] = useState(Boolean(passage));
  const knowledgeBase = useViewerKnowledgeBase();
  const stageRef = useRef<HTMLDivElement>(null);
  const key = `${source}/${path}/${asOf ?? ""}`;

  useEffect(() => {
    let cancelled = false;
    let loaded: PDFDocumentProxy | null = null;
    (async () => {
      try {
        const { loadPdf } = await import("./pdfjs");
        loaded = await loadPdf(api.documentRawSource({ source, path, asOf, knowledgeBase }));
        if (cancelled) {
          void loaded.destroy();
          return;
        }
        const first = await loaded.getPage(1);
        const viewport = first.getViewport({ scale: 1 });
        if (cancelled) return;
        setBase({ width: viewport.width, height: viewport.height });
        setDoc(loaded);
      } catch (reason) {
        if (!cancelled) onFail(reason instanceof Error ? reason.message : String(reason));
      }
    })();
    return () => {
      cancelled = true;
      if (loaded) void loaded.destroy();
    };
  }, [key]);

  useEffect(() => {
    if (doc && cited) {
      setTarget(cited);
      onCitedPage(cited);
      setLocating(false);
      return;
    }
    if (!doc || !passage) return;
    let cancelled = false;
    const needle = normalizeForMatch(passage);
    setLocating(true);
    (async () => {
      const texts = new Map<number, string>();
      const pageText = async (number: number) => {
        let text = texts.get(number);
        if (text === undefined) {
          const content = await (await doc.getPage(number)).getTextContent();
          text = normalizeForMatch(content.items.map((item) => ("str" in item ? item.str : "")).join(" "));
          texts.set(number, text);
        }
        return text;
      };
      let best: { page: number; score: number } | null = null;
      for (const number of searchOrder(doc.numPages, passageAt)) {
        if (cancelled) break;
        const carried = number > 1 ? (await pageText(number - 1)).slice(-needle.length) : "";
        const match = matchPassage(carried + (await pageText(number)), needle);
        if (match && (!best || match.score > best.score)) {
          best = { page: match.start < carried.length ? number - 1 : number, score: match.score };
          if (match.score === match.anchors) break;
        }
      }
      if (!cancelled) {
        setTarget(best?.page ?? null);
        onCitedPage(best?.page ?? null);
        setLocating(false);
      }
    })().catch(() => {
      if (!cancelled) setLocating(false);
    });
    return () => {
      cancelled = true;
    };
  }, [doc, passage, passageAt, cited]);

  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    const measure = () => setFitWidth(stage.clientWidth);
    measure();
    const observer = new ResizeObserver(() => measure());
    observer.observe(stage);
    return () => observer.disconnect();
  }, [doc]);

  usePassageHighlight(stageRef, locating ? null : passage, `${key}:${doc ? doc.numPages : "loading"}`);

  const fit = base && fitWidth > 0 ? Math.max(MIN_ZOOM, (fitWidth - 32) / base.width) : 1;
  const scale = zoom === "fit" ? Math.round(fit * 20) / 20 : zoom;

  const scrollRatio = useRef(0);
  useLayoutEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    const remember = () => {
      scrollRatio.current = stage.scrollHeight ? stage.scrollTop / stage.scrollHeight : 0;
    };
    stage.addEventListener("scroll", remember, { passive: true });
    return () => stage.removeEventListener("scroll", remember);
  }, [doc]);
  useLayoutEffect(() => {
    const stage = stageRef.current;
    if (stage && scrollRatio.current) stage.scrollTop = scrollRatio.current * stage.scrollHeight;
  }, [scale]);

  if (!doc || !base) return <ViewerLoading label="Drawing the PDF…" />;
  const step = (factor: number) =>
    setZoom((current) => {
      const from = current === "fit" ? scale : current;
      return Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, Math.round(from * factor * 100) / 100));
    });

  return (
    <div className="pdf-shell">
      <div className="pdf-bar">
        <Button variant="plain"
          className={`btn btn--small${zoom === "fit" ? " btn--active" : ""}`}
          onClick={() => setZoom("fit")}
        >
          Fit width
        </Button>
        <Button variant="icon" size="small" aria-label="Zoom out" onClick={() => step(1 / 1.2)}>
          −
        </Button>
        <Button variant="icon" size="small" aria-label="Zoom in" onClick={() => step(1.2)}>
          +
        </Button>
        <span className="muted small">
          {Math.round(scale * 100)}% · {doc.numPages} page{doc.numPages === 1 ? "" : "s"}
        </span>
        {passage ? (
          <span className="muted small">
            {locating ? "finding the cited passage…" : target ? `· cited passage on page ${target}` : "· cited passage not located on a page"}
          </span>
        ) : null}
        <span className="viewer__spacer" />
        <Button variant="ghost" size="small"
          onClick={onNative}
          title="Open in the browser's own PDF viewer, for printing and searching"
        >
          Browser viewer
        </Button>
      </div>
      <div className="pdf-stage" ref={stageRef}>
        {Array.from({ length: doc.numPages }, (_, index) => (
          <PdfPage
            key={index + 1}
            doc={doc}
            number={index + 1}
            scale={scale}
            placeholder={base}
            target={target === index + 1}
            boxes={cited === index + 1 ? boxes : undefined}
            stageRef={stageRef}
          />
        ))}
      </div>
    </div>
  );
}

interface DrawSignal {
  cancelled: boolean;
  onCancel?: () => void;
}

function PdfPage({
  doc,
  number,
  scale,
  placeholder,
  target,
  boxes,
  stageRef,
}: {
  doc: PDFDocumentProxy;
  number: number;
  scale: number;
  placeholder: { width: number; height: number };
  target: boolean;
  boxes?: readonly MediaBox[];
  stageRef: RefObject<HTMLDivElement>;
}) {
  const pageRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const textRef = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(false);
  const [size, setSize] = useState<{ scale: number; width: number; height: number } | null>(null);

  useEffect(() => {
    const page = pageRef.current;
    if (!page) return;
    const observer = new IntersectionObserver(
      (entries) => setVisible(entries.some((entry) => entry.isIntersecting)),
      { root: stageRef.current, rootMargin: RENDER_MARGIN },
    );
    observer.observe(page);
    return () => observer.disconnect();
  }, [stageRef]);

  useEffect(() => {
    if (target) pageRef.current?.scrollIntoView({ block: "start" });
  }, [target]);

  const draw = useCallback(async (signal: DrawSignal) => {
    const canvas = canvasRef.current;
    const textDiv = textRef.current;
    if (!canvas || !textDiv) return;
    const page = await doc.getPage(number);
    if (signal.cancelled) return;
    const viewport = page.getViewport({ scale });
    setSize({ scale, width: viewport.width, height: viewport.height });
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.floor(viewport.width * ratio);
    canvas.height = Math.floor(viewport.height * ratio);
    const context = canvas.getContext("2d");
    if (!context) return;
    const task = page.render({
      canvasContext: context,
      viewport,
      transform: ratio !== 1 ? [ratio, 0, 0, ratio, 0, 0] : undefined,
    });
    const { TextLayer } = await import("./pdfjs");
    const layer = new TextLayer({ textContentSource: page.streamTextContent(), container: textDiv, viewport });
    textDiv.replaceChildren();
    const stop = () => {
      task.cancel();
      layer.cancel();
    };
    signal.onCancel = stop;
    try {
      await Promise.all([task.promise, layer.render()]);
    } catch {
    }
  }, [doc, number, scale]);

  useEffect(() => {
    if (!visible && !target) {
      const canvas = canvasRef.current;
      if (canvas) {
        canvas.width = 0;
        canvas.height = 0;
      }
      textRef.current?.replaceChildren();
      return;
    }
    const signal: DrawSignal = { cancelled: false };
    void draw(signal);
    return () => {
      signal.cancelled = true;
      signal.onCancel?.();
    };
  }, [visible, target, draw]);

  const shown = size && size.scale === scale ? size : { width: placeholder.width * scale, height: placeholder.height * scale };
  return (
    <div
      ref={pageRef}
      className="pdf-page"
      data-page={number}
      style={{ width: shown.width, height: shown.height, "--scale-factor": scale } as CSSProperties}
    >
      <canvas ref={canvasRef} style={{ width: shown.width, height: shown.height }} />
      <div ref={textRef} className="textLayer" />
      {boxes ? <Boxes boxes={boxes} /> : null}
    </div>
  );
}
