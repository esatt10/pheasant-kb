import { lazy } from "react";
import type { UiExtension } from "@pheasant/ui/extensions";

// Both load the first time they are opened (`ui/vite.config.ts` budget).
const WorkplacePage = lazy(() => import("./WorkplacePage").then((module) => ({ default: module.WorkplacePage })));
const SettingsPanel = lazy(() => import("./SettingsPanel").then((module) => ({ default: module.SettingsPanel })));
import "./styles.css";

export default {
  id: "workplace",
  apiVersion: 1,
  // The page a chat bot's link opens (`/workplace?code=...`): confirm the
  // link, choose which notices reach you there, see the bound channels.
  routes: [{ path: "/workplace", label: "Slack & Teams", Page: WorkplacePage }],
  adminTabs: [{ id: "settings", label: "Slack & Teams", permission: "settings.manage", Panel: SettingsPanel }],
  nav: { section: "Connect", icon: "plug", order: 20 },
  commands: [
    { id: "link", label: "Link Slack or Teams", keywords: ["chat", "notices", "@pheasant"], to: "/workplace" },
  ],
} satisfies UiExtension;
