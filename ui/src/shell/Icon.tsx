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
  pheasant: "M18.7 4.5L16.6 3.6A1.9 1.9 0 0 0 13.2 4.9C13.3 7.9 10.6 8.1 8.6 9 5.6 10.5 3.2 12.8 1.1 16.8 4.2 14.7 6.4 13.7 8.6 13.4 12.6 15 16.6 12.8 16.4 8.6 16.3 7.2 15.8 6.4 16.7 5.4zM11 14.2V17.6M13.4 13.6V17.6M13 6.9L16.1 7.3M9 11.2C10.4 11.9 12.4 11.4 13.4 9.9",
  workspace: "M2 3h7v14H2zM11 3h7v6h-7zM11 11h7v6h-7z",
  builder: "M3 17h14M5 17v-7h4v7M11 17V6h4v11",
  boards: "M3 3h14v14H3zM7.5 3v14M12.5 3v14",
  more: "M4 10h.01M10 10h.01M16 10h.01",
  schedule: "M10 2.5a7.5 7.5 0 1 0 0 15 7.5 7.5 0 0 0 0-15zM10 6v4l2.8 1.8",
  wiki: "M10 5c-2-1.5-4.5-2-7-2v12c2.5 0 5 .5 7 2 2-1.5 4.5-2 7-2V3c-2.5 0-5 .5-7 2zM10 5v12",
  watch: "M2 10s3-6 8-6 8 6 8 6-3 6-8 6-8-6-8-6zM10 7.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z",
  search: "M8.5 3a5.5 5.5 0 1 0 0 11 5.5 5.5 0 0 0 0-11zM12.5 12.5L17 17",
  close: "M5 5l10 10M15 5L5 15",
  theme: "M10 3a7 7 0 1 0 7 7 5.5 5.5 0 0 1-7-7z",
  key: "M7 13a4 4 0 1 1 3.5-6h6.5v3h-2v2h-2v-2h-2.5A4 4 0 0 1 7 13z",
  capture: "M3 7V3h4M13 3h4v4M17 13v4h-4M7 17H3v-4M10 7.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z",
  plus: "M10 4v12M4 10h12",
  minus: "M4 10h12",
  layers: "M10 3l7 4-7 4-7-4zM3 10.5l7 4 7-4M3 14l7 4 7-4",
  layout: "M3 3h5v5H3zM12 3h5v5h-5zM7.5 12h5v5h-5zM5.5 8v2h9V8M10 10v2",
  filter: "M3 5h14M6 10h8M8.5 15h3",
  fit: "M3 7V3h4M13 3h4v4M17 13v4h-4M7 17H3v-4",
  panel: "M3 4h14v12H3zM3 11h14",
  back: "M12 4l-6 6 6 6",
  up: "M10 16V4M5 9l5-5 5 5",
  contents: "M3 5h.01M3 10h.01M3 15h.01M7 5h10M7 10h10M7 15h10",
  sliders: "M3 6h8M15 6h2M13 4v4M3 14h2M9 14h8M7 12v4",
  plug: "M7 2v4M13 2v4M5 6h10v3a5 5 0 0 1-10 0zM10 14v4",
  web: "M8 4H4v12h12v-4M11 3h6v6M17 3l-8 8",
  file: "M5 2.5h7l3.5 3.5v11.5H5zM12 2.5V6h3.5M7.5 10.5h5M7.5 13.5h5",
  diagram: "M7 3h6v4H7zM2.5 13h6v4h-6zM11.5 13h6v4h-6zM10 7v3M5.5 13v-3h9v3",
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
