import { useEffect, useRef } from "react";
import { media, type MediaBox, type MediaUnit } from "../../api/media";
import { useViewerKnowledgeBase } from "../viewerScope";
import { Boxes } from "./Boxes";
import { useObjectUrl } from "./MediaViews";

export function Still({ document, name, alt, boxes = [] }: {
  document: string;
  name: string;
  alt: string;
  boxes?: readonly MediaBox[];
}) {
  const base = useViewerKnowledgeBase();
  const { url, error } = useObjectUrl(() => media.still(document, name, base), `${document}/${name}`);
  if (error) return <p className="error small">This picture could not be loaded: {error}</p>;
  return (
    <span className="still" data-loading={url ? undefined : true}>
      {url ? <img src={url} alt={alt} /> : <span className="spinner" />}
      {url ? <Boxes boxes={boxes} /> : null}
    </span>
  );
}

export function StillPages({ document, units, page, boxes, caption }: {
  document: string;
  units: readonly MediaUnit[];
  page: number | null;
  boxes: readonly MediaBox[];
  caption: string | null;
}) {
  const stage = useRef<HTMLDivElement>(null);
  const seen = new Set<string>();
  const pages = units.filter((unit) => unit.still && !seen.has(unit.still) && seen.add(unit.still));
  useEffect(() => {
    if (page) stage.current?.querySelector(`[data-page="${page}"]`)?.scrollIntoView({ block: "start" });
  }, [page, document]);
  return (
    <div className="still-pages" ref={stage}>
      {pages.map((unit, index) => {
        const number = unit.page ?? index + 1;
        const cited = pages.length === 1 || number === page;
        return (
          <figure key={unit.still} data-page={number} className="still-pages__page">
            {pages.length > 1 ? <figcaption>Page {number}</figcaption> : null}
            <Still document={document} name={unit.still!} alt={unit.text.slice(0, 200)} boxes={cited ? boxes : []} />
            <details open={pages.length === 1}>
              <summary>What was read</summary>
              <p>{pages.length === 1 && caption ? caption : unit.text}</p>
            </details>
          </figure>
        );
      })}
    </div>
  );
}
