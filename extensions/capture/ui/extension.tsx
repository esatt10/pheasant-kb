import { lazy } from "react";
import type { UiExtension } from "@pheasant/ui/extensions";

const CapturesPage = lazy(() => import("./CapturesPage").then((module) => ({ default: module.CapturesPage })));
const TrailPage = lazy(() => import("./TrailPage").then((module) => ({ default: module.TrailPage })));
const AgentResearchPage = lazy(() => import("./AgentResearchPage").then((module) => ({ default: module.AgentResearchPage })));
import "./styles.css";

export default {
  id: "capture",
  apiVersion: 1,
  routes: [
    { path: "/captures", label: "Captures", Page: CapturesPage },
    { path: "/trail", label: "Trail", Page: TrailPage },
    { path: "/agent-research", label: "Agent research", Page: AgentResearchPage },
  ],
  nav: { section: "Workspace", order: 30 },
  activityKinds: {
    capture: { label: "Captured page" },
    added: { label: "Added page" },
    trail: { label: "Trail" },
    agent: { label: "Agent read" },
  },
  commands: [
    { id: "captures", label: "Captures", keywords: ["saved", "highlights", "pages"], to: "/captures" },
    { id: "trail", label: "Trail", keywords: ["history", "read", "sessions", "collection"], to: "/trail" },
    { id: "agent-research", label: "Agent research", keywords: ["agents", "searches", "claude"], to: "/agent-research" },
  ],
} satisfies UiExtension;
