import { lazy } from "react";
import type { UiExtension } from "@pheasant/ui/extensions";
import "./styles.css";

const AgentPage = lazy(() => import("./AgentPage").then((module) => ({ default: module.AgentPage })));

export default {
  id: "always-on",
  apiVersion: 1,
  routes: [{ path: "/agent", label: "Always-on agent", Page: AgentPage }],
  nav: { section: "This knowledge base", icon: "watch", order: 7 },
  commands: [{ id: "agent", label: "Always-on agent", keywords: ["agent", "budget", "pause", "limits"], to: "/agent" }],
} satisfies UiExtension;
