import { lazy } from "react";
import type { UiExtension } from "@pheasant/ui/extensions";

// Both load the first time they are opened, so installing the extension adds
// next to nothing to the app's first download (`ui/vite.config.ts` budget).
const HarnessPage = lazy(() => import("./HarnessPage").then((module) => ({ default: module.HarnessPage })));
const TelemetryPanel = lazy(() => import("./TelemetryPanel").then((module) => ({ default: module.TelemetryPanel })));
import "./styles.css";

export default {
  id: "harness",
  apiVersion: 1,
  routes: [{ path: "/harness", label: "Harness", Page: HarnessPage }],
  // The Admin page's Harness tab: runs, spend, checks, connection calls and
  // every telemetry destination, gated as `GET /harness/telemetry` is.
  adminTabs: [{ id: "telemetry", label: "Harness", permission: "security.manage", Panel: TelemetryPanel }],
  // Its page sits under Build in More; ⌘K can start a run or list them, and
  // its runs show in Activity (the server adds them as `harness:run`).
  nav: { section: "Build", icon: "agent", order: 10 },
  commands: [
    { id: "new-run", label: "Start a harness run", keywords: ["build", "change", "repository", "@harness"], to: "/harness?new=1" },
    { id: "runs", label: "Harness runs", keywords: ["build", "history"], to: "/harness?view=runs" },
    { id: "places", label: "Harness places", keywords: ["folder", "git", "repository"], to: "/harness?view=places" },
  ],
  activityKinds: { run: { label: "Harness run", icon: "agent" } },
} satisfies UiExtension;
