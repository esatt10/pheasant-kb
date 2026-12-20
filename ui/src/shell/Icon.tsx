/**
 * The navigation's glyphs: one stroke style, drawn at 20px, `currentColor` so
 * they follow the theme. Hidden from assistive technology; every use has a
 * text label beside it or an `aria-label` on its button.
 */
const PATHS: Record<string, string> = {
  ask: "M4 5h12a2 2 0 0 1 2 2v6a2 2 0 0 1-2 2H9l-4 3v-3H4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2z",
  sources: "M3 5h5l2 2h7v9H3zM3 8h14",
  graph: "M5 5a2 2 0 1 0 0 .01M15 6a2 2 0 1 0 0 .01M10 15a2 2 0 1 0 0 .01M6.6 6.4l2.6 6.8M13.6 7.4l-2.6 5.8M7 5.2h6",
  artifacts: "M6 3h6l4 4v10H6zM12 3v4h4M8.5 11h5M8.5 14h5",
  activity: "M2 10h3l2-5 3 10 2-6 2 3h4",
  quality: "M4 16V9M9 16V5M14 16v-4M2 16h16",
  gaps: "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM8 8a2 2 0 1 1 2.8 1.8c-.5.3-.8.7-.8 1.2v.5M10 14h.01",
  tuning: "M4 4v12M10 4v12M16 4v12M2 7h4M8 13h4M14 9h4",
  settings: "M10 7a3 3 0 1 0 0 6 3 3 0 0 0 0-6zM10 2v2M10 16v2M2 10h2M16 10h2M4.3 4.3l1.4 1.4M14.3 14.3l1.4 1.4M4.3 15.7l1.4-1.4M14.3 5.7l1.4-1.4",
  admin: "M10 2l6 3v4c0 4-2.6 7-6 9-3.4-2-6-5-6-9V5z",
  extension: "M8 3h4v3a1.5 1.5 0 0 0 3 0h2v4h-3a1.5 1.5 0 0 0 0 3h3v4H3V6h5z",
  research: "M8.5 3a5.5 5.5 0 1 0 0 11 5.5 5.5 0 0 0 0-11zM12.5 12.5L17 17",
  agent: "M6 7h8a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2zM10 3v4M7.5 11h.01M12.5 11h.01",
  workspace: "M2 3h7v14H2zM11 3h7v6h-7zM11 11h7v6h-7z",
  builder: "M3 17h14M5 17v-7h4v7M11 17V6h4v11",
  boards: "M3 3h14v14H3zM7.5 3v14M12.5 3v14",
  more: "M4 10h.01M10 10h.01M16 10h.01",
  watch: "M2 10s3-6 8-6 8 6 8 6-3 6-8 6-8-6-8-6zM10 7.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z",
  search: "M8.5 3a5.5 5.5 0 1 0 0 11 5.5 5.5 0 0 0 0-11zM12.5 12.5L17 17",
  close: "M5 5l10 10M15 5L5 15",
  theme: "M10 3a7 7 0 1 0 7 7 5.5 5.5 0 0 1-7-7z",
  key: "M7 13a4 4 0 1 1 3.5-6h6.5v3h-2v2h-2v-2h-2.5A4 4 0 0 1 7 13z",
  plug: "M7 2v4M13 2v4M5 6h10v3a5 5 0 0 1-10 0zM10 14v4",
  sync: "M4 9a6 6 0 0 1 10.5-3.5L16 7M16 3v4h-4M16 11a6 6 0 0 1-10.5 3.5L4 13M4 17v-4h4",
};

export function Icon({ name, size = 20 }: { name: string; size?: number }) {
  const d = PATHS[name] ?? PATHS.extension;
  return (
    <svg
      className="icon"
      width={size}
      height={size}
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.6}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d={d} />
    </svg>
  );
}
