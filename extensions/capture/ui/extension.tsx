import { lazy } from "react";
import type { UiExtension } from "@pheasant/ui/extensions";

import { registerActivityDetail } from "@pheasant/ui/activity/details";
import { UnreadPagesDetail } from "./UnreadPagesDetail";
import "./styles.css";

const CaptureHub = lazy(() => import("./CaptureHub").then((module) => ({ default: module.CaptureHub })));

registerActivityDetail("capture:browser_job", UnreadPagesDetail);

export default {
  id: "capture",
  apiVersion: 1,
  routes: [
    { path: "/captures", label: "Captures", Page: CaptureHub },
    { path: "/trail", label: "Trail", Page: CaptureHub },
    { path: "/agent-research", label: "Agent research", Page: CaptureHub },
    { path: "/ai-history", label: "AI history", Page: CaptureHub },
    { path: "/ai-history/channels", label: "AI history channels", Page: CaptureHub },
    { path: "/ai-history/topics", label: "AI history topics", Page: CaptureHub },
    { path: "/ai-history/products", label: "AI history products", Page: CaptureHub },
    { path: "/ai-history/patterns", label: "AI history patterns", Page: CaptureHub },
  ],
  nav: { section: "Workspace", order: 30, icon: "capture", landing: "/captures", label: "Captures and research" },
  activityKinds: {
    capture: { label: "Captured page" },
    added: { label: "Added page" },
    trail: { label: "Trail" },
    agent: { label: "Agent read" },
    browser_job: { label: "Unread pages" },
  },
  commands: [
    { id: "captures", label: "Captures", keywords: ["saved", "highlights", "pages"], to: "/captures" },
    { id: "trail", label: "Trail", keywords: ["history", "read", "sessions", "collection"], to: "/trail" },
    { id: "agent-research", label: "Agent research", keywords: ["agents", "searches", "claude"], to: "/agent-research" },
    { id: "ai-history", label: "AI history", keywords: ["conversations", "chatgpt", "claude", "codex", "timeline", "channels"], to: "/ai-history" },
  ],
} satisfies UiExtension;
