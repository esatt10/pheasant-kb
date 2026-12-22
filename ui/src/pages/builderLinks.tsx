import { LINK_WIDTH } from "./builderLinkPaths";

export type DrawnLink = { key: string; d: string; excluded?: boolean; kind?: "tree" | "draft" | "dragging" };

export function BuilderLinks({ links, scale, width, height, offset }: { links: DrawnLink[]; scale: number; width: number | string; height: number | string; offset?: { x: number; y: number } }) {
  const stroke = LINK_WIDTH / (scale || 1);
  return <svg className="builder-links" aria-hidden="true" width={width} height={height} style={{ width, height }}>
    <g transform={offset ? `translate(${offset.x},${offset.y})` : undefined} strokeWidth={stroke}>
      {links.map(link => <path key={link.key} d={link.d} data-kind={link.kind ?? "tree"} className={link.excluded ? "excluded" : "included"}
        strokeDasharray={link.excluded ? `${4 * stroke} ${3 * stroke}` : undefined} />)}
    </g>
  </svg>;
}
