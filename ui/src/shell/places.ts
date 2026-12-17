/**
 * Where a person can go, declared once.
 *
 * The bottom bar on a phone, the rail on a tablet, the rail with its panel on
 * a desktop and the command bar all read this list, so the primary places
 * appear in the same order everywhere and no page draws a second navigation
 * for them. Before this the top bar held nine links that folded into a menu
 * below 860px, and the Notebook drew its own tabs for Graph and Artifacts on
 * a phone: the same places, twice, in different orders.
 *
 * Pure (no React, no imports) so `ui/tests/places.test.mjs` can run it.
 */

/** Layout breakpoints, in CSS pixels. `shell.css` uses the same numbers. */
export const BREAKPOINTS = {
  /** Below this, a phone: a bottom bar. */
  compact: 600,
  /** From this up, a desktop: the rail opens into a panel with labels. */
  expanded: 1240,
} as const;

export type PlaceGroup = "primary" | "more";

export interface Place {
  id: string;
  to: string;
  label: string;
  /** A glyph name `shell/Icon.tsx` draws. */
  icon: string;
  group: PlaceGroup;
  /** Heading the place sits under in More (extensions name their own). */
  section?: string;
  order: number;
  /** Hidden from a person without it, as the page itself is. */
  permission?: string;
  /** Other paths that light this place up (Quality covers Effectiveness and Tuning). */
  matches?: readonly string[];
  /** Words the command bar also finds it by. */
  keywords?: readonly string[];
}

export const PRIMARY_LIMIT = 6;

export const CORE_PLACES: readonly Place[] = [
  { id: "ask", to: "/", label: "Ask", icon: "ask", group: "primary", order: 10, keywords: ["notebook", "chat", "question"] },
  { id: "sources", to: "/sources", label: "Sources", icon: "sources", group: "primary", order: 20, keywords: ["add", "sync", "index"] },
  { id: "graph", to: "/graph", label: "Graph", icon: "graph", group: "primary", order: 30, keywords: ["knowledge", "nodes", "path"] },
  { id: "builder", to: "/builder", label: "Knowledge Builder", icon: "agent", group: "primary", order: 35, keywords: ["build", "documents", "knowledge builder"] },
  { id: "artifacts", to: "/artifacts", label: "Artifacts", icon: "artifacts", group: "primary", order: 40, keywords: ["reports", "files", "kept"] },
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
    icon: "sources",
    group: "more",
    section: "Workspace",
    order: 1,
    keywords: ["workspace", "knowledge bases", "overview", "switch"],
  },
  {
    id: "boards",
    to: "/boards",
    label: "Private boards",
    icon: "graph",
    group: "more",
    section: "Workspace",
    order: 20,
    keywords: ["boards", "canvas", "private canvas"],
  },
  {
    id: "watches",
    to: "/watches",
    label: "Watches",
    icon: "watch",
    group: "more",
    section: "This knowledge base",
    order: 5,
    keywords: ["watched", "questions", "changes", "notices", "@watch"],
  },
  {
    id: "quality",
    to: "/evaluation",
    label: "Retrieval quality",
    icon: "quality",
    group: "more",
    section: "This knowledge base",
    order: 10,
    matches: ["/tuning"],
    keywords: ["quality", "effectiveness", "evaluation", "metrics"],
  },
  {
    id: "gaps",
    to: "/gaps",
    label: "Knowledge gaps",
    icon: "gaps",
    group: "more",
    section: "This knowledge base",
    order: 12,
    keywords: ["unanswered", "missing", "questions", "gaps"],
  },
  {
    id: "tuning",
    to: "/tuning",
    label: "Tuning",
    icon: "tuning",
    group: "more",
    section: "This knowledge base",
    order: 15,
    permission: "tuning.manage",
    keywords: ["experiments", "parameters"],
  },
  // The region's configuration lives in Admin (its Configuration tab, with the
  // scope selector); /config still opens it there, so nothing here points at it.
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

/** What an extension says about its pages (`UiExtension.nav`). */
export interface ExtensionNav {
  section?: string;
  icon?: string;
  order?: number;
}

export interface ExtensionPlaces {
  id: string;
  routes: readonly { path: string; label: string }[];
  nav?: ExtensionNav;
}

/**
 * Every place a person may go, split into primary places and the rest.
 *
 * Extension pages always join More, under the section they name ("Extensions"
 * when they name none): six primary places fit the responsive bottom bar,
 * and an installed extension must not push Activity off a phone. Quality is
 * one place covering Effectiveness and Tuning, so Tuning is listed in More only
 * for the command bar's sake (`commandsOnly`).
 */
export function navigation(
  extensions: readonly ExtensionPlaces[],
  can: (permission: string) => boolean,
): { primary: Place[]; more: Place[]; all: Place[] } {
  const allowed = CORE_PLACES.filter((place) => !place.permission || can(place.permission));
  const contributed: Place[] = extensions.flatMap((extension, index) =>
    extension.routes.map((route, routeIndex) => ({
      id: `${extension.id}:${route.path}`,
      to: route.path,
      label: route.label,
      icon: extension.nav?.icon ?? "extension",
      group: "more" as const,
      section: extension.nav?.section ?? "Extensions",
      order: (extension.nav?.order ?? 100 + index * 10) + routeIndex,
    })),
  );
  const byOrder = (a: Place, b: Place) => a.order - b.order || a.label.localeCompare(b.label);
  const primary = allowed.filter((place) => place.group === "primary").sort(byOrder).slice(0, PRIMARY_LIMIT);
  const more = [...allowed.filter((place) => place.group === "more" && place.id !== "tuning"), ...contributed].sort(
    (a, b) => sectionRank(a.section) - sectionRank(b.section) || byOrder(a, b),
  );
  const all = [...primary, ...more, ...allowed.filter((place) => place.id === "tuning")];
  return { primary, more, all };
}

/** What belongs to the open knowledge base, then what spans every one, last. */
function sectionRank(section: string | undefined): number {
  if (section === "Workspace") return 2;
  return section === "This knowledge base" ? 1 : 0;
}

/** Whether `place` is the one the path belongs to. */
export function isCurrent(place: Place, pathname: string): boolean {
  const paths = [place.to, ...(place.matches ?? [])];
  return paths.some((path) => (path === "/" ? pathname === "/" : pathname === path || pathname.startsWith(`${path}/`)));
}

/** The More sections in order, each with its places. */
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
