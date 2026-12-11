import { lazy } from "react";
import type { SourceEditorProps, UiExtension } from "@pheasant/ui/extensions";
import { GtmRegistration } from "./GtmRegistration";

// The page and the Admin tab load the first time they are opened, so
// installing the extension adds little to the app's first download.
const GtmPage = lazy(() => import("./GtmPage").then((module) => ({ default: module.GtmPage })));
const GtmTelemetryPanel = lazy(() => import("./GtmTelemetryPanel").then((module) => ({ default: module.GtmTelemetryPanel })));
import { GtmResearchDocuments } from "./GtmResearchDocuments";
import { gtmLocation, isGtmCatalog } from "./GtmCatalog";
import "./styles.css";

function SourceEditor({ source, onClose }: SourceEditorProps) {
  return source && isGtmCatalog(source)
    ? <GtmRegistration catalogName={source.name} onClose={onClose} />
    : <GtmRegistration source={source} onClose={onClose} />;
}

export default {
  id: "gtm",
  apiVersion: 1,
  routes: [{ path: "/gtm", label: "GTM", Page: GtmPage }],
  sources: [{
    type: "gtm_research",
    addLabel: "+ GTM research",
    Editor: SourceEditor,
    FolderDetails: GtmResearchDocuments,
    appearance: (source) => isGtmCatalog(source) ? {
      label: "GTM catalog",
      pathLabel: "Public web",
      editLabel: "Add company",
      browseLabel: "Taxonomy",
      outline: false,
      link: { label: "Companies", to: `${gtmLocation(source.name).pathname}${gtmLocation(source.name).search}` },
    } : { label: "GTM research", pathLabel: "Public web" },
  }],
  graphColors: { gtm_evidence: "#5c767a" },
  // The Admin page's GTM tab: runs, issues, pages, tokens and catalogs, gated as
  // `GET /gtm/telemetry` is.
  adminTabs: [{ id: "telemetry", label: "GTM", permission: "security.manage", Panel: GtmTelemetryPanel }],
  // Its page sits under Research in More, and ⌘K opens the catalog or the
  // add-company form directly.
  nav: { section: "Research", icon: "research", order: 10 },
  commands: [
    { id: "catalog", label: "GTM company catalog", keywords: ["companies", "accounts", "research"], to: "/gtm" },
    { id: "add-company", label: "Add a company to GTM research", keywords: ["research", "account", "new"], to: "/gtm?add=1" },
  ],
} satisfies UiExtension;
