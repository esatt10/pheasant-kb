import { Suspense, lazy } from "react";
import type { SourceEditorProps, UiExtension } from "@pheasant/ui/extensions";

const GtmRegistration = lazy(() => import("./GtmRegistration").then((module) => ({ default: module.GtmRegistration })));
const GtmPage = lazy(() => import("./GtmPage").then((module) => ({ default: module.GtmPage })));
const GtmTelemetryPanel = lazy(() => import("./GtmTelemetryPanel").then((module) => ({ default: module.GtmTelemetryPanel })));
import { GtmResearchDocuments } from "./GtmResearchDocuments";
import { gtmLocation, isGtmCatalog } from "./catalog";
import "./styles.css";

function SourceEditor({ source, onClose }: SourceEditorProps) {
  return (
    <Suspense fallback={null}>
      {source && isGtmCatalog(source)
        ? <GtmRegistration catalogName={source.name} onClose={onClose} />
        : <GtmRegistration source={source} onClose={onClose} />}
    </Suspense>
  );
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
  adminTabs: [{ id: "telemetry", label: "GTM", permission: "security.manage", Panel: GtmTelemetryPanel }],
  nav: { section: "Research", icon: "research", order: 10 },
  commands: [
    { id: "catalog", label: "GTM company catalog", keywords: ["companies", "accounts", "research"], to: "/gtm" },
    { id: "add-company", label: "Add a company to GTM research", keywords: ["research", "account", "new"], to: "/gtm?add=1" },
  ],
} satisfies UiExtension;
