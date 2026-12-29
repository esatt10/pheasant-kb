import { lazy, type ComponentType } from "react";

const loaders = {
  "/agent": () => import("../pages/AgentPage").then((m) => ({ default: m.AgentPage })),
  "/graph": () => import("../pages/GraphPage").then((m) => ({ default: m.GraphPage })),
  "/builder": () => import("../pages/BuilderPage").then((m) => ({ default: m.BuilderPage })),
  "/watches": () => import("../pages/WatchesPage").then((m) => ({ default: m.WatchesPage })),
  "/wiki": () => import("../pages/WikiPage").then((m) => ({ default: m.WikiPage })),
  "/schedules": () => import("../pages/ScheduledPage").then((m) => ({ default: m.ScheduledPage })),
  "/artifacts": () => import("../pages/ArtifactsPage").then((m) => ({ default: m.ArtifactsPage })),
  "/evaluation": () => import("../pages/EvaluationPage").then((m) => ({ default: m.EvaluationPage })),
  "/gaps": () => import("../pages/GapsPage").then((m) => ({ default: m.GapsPage })),
  "/tuning": () => import("../pages/TuningPage").then((m) => ({ default: m.TuningPage })),
  "/workspace": () => import("../pages/WorkspacePage").then((m) => ({ default: m.WorkspacePage })),
  "/admin": () => import("../pages/AdminPage").then((m) => ({ default: m.AdminPage })),
} satisfies Record<string, () => Promise<{ default: ComponentType }>>;

export const AgentPage = lazy(loaders["/agent"]);
export const GraphPage = lazy(loaders["/graph"]);
export const BuilderPage = lazy(loaders["/builder"]);
export const WatchesPage = lazy(loaders["/watches"]);
export const WikiPage = lazy(loaders["/wiki"]);
export const ScheduledPage = lazy(loaders["/schedules"]);
export const ArtifactsPage = lazy(loaders["/artifacts"]);
export const EvaluationPage = lazy(loaders["/evaluation"]);
export const GapsPage = lazy(loaders["/gaps"]);
export const TuningPage = lazy(loaders["/tuning"]);
export const WorkspacePage = lazy(loaders["/workspace"]);
export const AdminPage = lazy(loaders["/admin"]);

export function preloadPage(path: string): void {
  const load = (loaders as Record<string, (() => Promise<unknown>) | undefined>)[path];
  void load?.().catch(() => undefined);
}
