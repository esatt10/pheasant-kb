import { useEffect, useState, type RefObject } from "react";
import { Button } from "../components/form";
import type { Rect } from "./builderLayout";

const WIDTH = 180;

export function BuilderOverview({ viewport, scale, content, cards, cardSize }: {
  viewport: RefObject<HTMLDivElement>; scale: number; world: { width: number; height: number }; content: Rect;
  cards: { x: number; y: number }[]; cardSize: { width: number; height: number };
}) {
  const [view, setView] = useState({ left: 0, top: 0, width: 1, height: 1 });
  useEffect(() => {
    const element = viewport.current;
    if (!element) return;
    let frame = 0;
    const read = () => { cancelAnimationFrame(frame); frame = requestAnimationFrame(() => setView({ left: element.scrollLeft, top: element.scrollTop, width: element.clientWidth, height: element.clientHeight })); };
    read();
    element.addEventListener("scroll", read);
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(read);
    observer?.observe(element);
    return () => { cancelAnimationFrame(frame); element.removeEventListener("scroll", read); observer?.disconnect(); };
  }, [viewport]);
  if (!cards.length || (content.width * scale <= view.width && content.height * scale <= view.height)) return null;
  const ratio = WIDTH / Math.max(content.width, 1);
  const height = Math.min(140, Math.max(40, content.height * ratio));
  const k = Math.min(ratio, height / Math.max(content.height, 1));
  const frame = { x: (view.left / scale - content.x) * k, y: (view.top / scale - content.y) * k, width: view.width / scale * k, height: view.height / scale * k };
  const jump = (x: number, y: number) => {
    const element = viewport.current;
    if (!element) return;
    element.scrollLeft = Math.max(0, (content.x + x / k) * scale - element.clientWidth / 2);
    element.scrollTop = Math.max(0, (content.y + y / k) * scale - element.clientHeight / 2);
  };
  return <Button variant="plain" className="builder-overview" aria-label="Overview map. Click to move the view there." title="Overview map"
    style={{ width: WIDTH + 8, height: height + 8 }}
    onClick={event => { const box = event.currentTarget.getBoundingClientRect(); jump(event.clientX - box.left - 4, event.clientY - box.top - 4); }}>
    <svg width={WIDTH} height={height} aria-hidden="true">
      {cards.map((card, index) => <rect key={index} x={(card.x - content.x) * k} y={(card.y - content.y) * k}
        width={Math.max(1, cardSize.width * k)} height={Math.max(1, cardSize.height * k)} className="builder-overview__card" />)}
      <rect x={frame.x} y={frame.y} width={frame.width} height={frame.height} className="builder-overview__view" />
    </svg>
  </Button>;
}
