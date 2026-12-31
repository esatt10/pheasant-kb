export const BREAKPOINTS = {
  compact: 600,
  expanded: 1240,
} as const;

export type PlaceGroup = "all" | "primary" | "more";

export interface Place {
  id: string;
  to: string;
  label: string;
  icon: string;
  group: PlaceGroup;
  section?: string;
  order: number;
  permission?: string;
  matches?: readonly string[];
  keywords?: readonly string[];
}

export const PRIMARY_LIMIT = 5;

export const CORE_PLACES: readonly Place[] = [
  { id: "ask", to: "/", label: "Ask", icon: "ask", group: "primary", order: 10, keywords: ["notebook", "chat", "question", "correct"] },
  { id: "agent", to: "/agent", label: "Agent", icon: "pheasant", group: "all", section: "All knowledge bases", order: 5, keywords: ["talk", "manage", "all knowledge bases", "create", "archive"] },
  { id: "sources", to: "/sources", label: "Sources", icon: "sources", group: "primary", order: 20, keywords: ["add", "sync", "index", "usage", "used"] },
  { id: "graph", to: "/graph", label: "Graph", icon: "graph", group: "primary", order: 30, keywords: ["knowledge", "nodes", "path"] },
  { id: "artifacts", to: "/artifacts", label: "Artifacts", icon: "artifacts", group: "primary", order: 40, keywords: ["reports", "files", "kept", "findings", "proposed records", "review"] },
  {
    id: "activity",
    to: "/activity",
    label: "Activity",
    icon: "activity",
    group: "primary",
    order: 50,
    matches: ["/syncs"],
    keywords: ["jobs", "syncs", "queue", "background", "history", "progress"],
  },
  {
    id: "workspace",
    to: "/workspace",
    label: "All knowledge bases",
    icon: "workspace",
    group: "more",
    section: "Workspace",
    order: 1,
    keywords: ["workspace", "knowledge bases", "overview", "switch"],
  },
  {
    id: "builder",
    to: "/builder",
    label: "Knowledge Builder",
    icon: "builder",
    permission: "knowledge.build",
    group: "more",
    section: "Workspace",
    order: 10,
    keywords: ["build", "documents", "knowledge builder", "canvas", "model", "combine"],
  },
  {
    id: "wiki",
    to: "/wiki",
    label: "Wiki",
    icon: "wiki",
    group: "more",
    section: "This knowledge base",
    order: 2,
    keywords: ["pages", "encyclopedia", "subjects", "held", "steward", "@wiki"],
  },
  {
    id: "watches",
    to: "/watches",
    label: "Watches",
    icon: "watch",
    group: "more",
    section: "This knowledge base",
    order: 5,
    keywords: ["watched", "questions", "changes", "notices", "@watch", "ready for you", "agent"],
  },
  {
    id: "schedules",
    to: "/schedules",
    label: "Scheduled",
    icon: "schedule",
    group: "more",
    section: "This knowledge base",
    order: 6,
    keywords: ["tasks", "every", "later", "remind", "schedule", "recurring", "agent", "budget", "pause", "limits"],
  },
  {
    id: "gaps",
    to: "/gaps",
    label: "Knowledge gaps",
    icon: "gaps",
    group: "more",
    section: "This knowledge base",
    order: 12,
    keywords: ["unanswered", "missing", "questions", "gaps", "undo", "wrong", "corrections", "ledger"],
  },
  {
    id: "quality",
    to: "/evaluation",
    label: "Quality",
    icon: "quality",
    group: "more",
    section: "This knowledge base",
    order: 14,
    keywords: ["retrieval quality", "effectiveness", "evaluation", "measure", "score", "trend"],
  },
  {
    id: "tuning",
    to: "/tuning",
    label: "Tuning",
    icon: "tuning",
    group: "more",
    section: "This knowledge base",
    order: 16,
    permission: "tuning.manage",
    keywords: ["retrieval tuning", "ranking", "weights", "parameters", "optimize"],
  },
  {
    id: "admin",
    to: "/admin",
    label: "Admin",
    icon: "admin",
    group: "more",
    section: "Workspace",
    order: 30,
    permission: "settings.manage",
    keywords: ["access", "usage", "fleet", "telemetry", "settings", "config", "configuration"],
  },
];

export interface ExtensionNav {
  section?: string;
  icon?: string;
  order?: number;
  landing?: string;
  label?: string;
}

export interface ExtensionPlaces {
  id: string;
  routes: readonly { path: string; label: string }[];
  nav?: ExtensionNav;
}

export function navigation(
  extensions: readonly ExtensionPlaces[],
  can: (permission: string) => boolean,
  off: readonly string[] = [],
): { everywhere: Place[]; primary: Place[]; more: Place[]; all: Place[] } {
  const allowed = CORE_PLACES.filter((place) => !off.includes(place.id) && (!place.permission || can(place.permission)));
  const contributed = extensions.flatMap(extensionPlaces);
  const byOrder = (a: Place, b: Place) => a.order - b.order || a.label.localeCompare(b.label);
  const primary = allowed.filter((place) => place.group === "primary").sort(byOrder).slice(0, PRIMARY_LIMIT);
  const more = [...allowed.filter((place) => place.group === "more"), ...contributed].sort(
    (a, b) => sectionRank(a.section) - sectionRank(b.section) || byOrder(a, b),
  );
  const everywhere = allowed.filter((place) => place.group === "all").sort(byOrder);
  const all = [...everywhere, ...primary, ...more];
  return { everywhere, primary, more, all };
}

function extensionPlaces(extension: ExtensionPlaces, index: number): Place[] {
  const shared = {
    icon: extension.nav?.icon ?? "extension",
    group: "more" as const,
    section: extension.nav?.section ?? "Extensions",
  };
  const order = extension.nav?.order ?? 100 + index * 10;
  const landing = extension.routes.find((route) => route.path === extension.nav?.landing);
  if (landing) {
    return [{
      ...shared,
      id: `${extension.id}:${landing.path}`,
      to: landing.path,
      label: extension.nav?.label ?? landing.label,
      order,
      matches: extension.routes.filter((route) => route !== landing).map((route) => route.path),
      keywords: extension.routes.map((route) => route.label),
    }];
  }
  return extension.routes.map((route, routeIndex) => ({
    ...shared,
    id: `${extension.id}:${route.path}`,
    to: route.path,
    label: route.label,
    order: order + routeIndex,
  }));
}

function sectionRank(section: string | undefined): number {
  if (section === "Workspace") return 2;
  return section === "This knowledge base" ? 1 : 0;
}

export function isCurrent(place: Place, pathname: string): boolean {
  const paths = [place.to, ...(place.matches ?? [])];
  return paths.some((path) => (path === "/" ? pathname === "/" : pathname === path || pathname.startsWith(`${path}/`)));
}

export function sections(places: readonly Place[]): { section: string; places: Place[] }[] {
  const out: { section: string; places: Place[] }[] = [];
  for (const place of places) {
    const name = place.section ?? "More";
    const last = out[out.length - 1];
    if (last && last.section === name) last.places.push(place);
    else out.push({ section: name, places: [place] });
  }
  return out;
}
