import { createContext, useContext, useMemo, type ComponentType, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import bundledExtensions from "virtual:pheasant-extensions";
import { request } from "./api/client";
import type { SourceRecord } from "./api/types";
import type { Draft, DraftSentence } from "./drafts/model";
import { registerExtensionGraphColors } from "./graph/graphStyles";
import { usePermissions } from "./state/permissions";
import type { WikiPageData } from "./wiki/wikiModel";

export interface SourceEditorProps {
  source?: SourceRecord;
  onClose: () => void;
}

export interface SourceUi {
  type: string;
  addLabel: string;
  Editor: ComponentType<SourceEditorProps>;
  FolderDetails?: ComponentType<{ source: SourceRecord; path: string }>;
  appearance: (source: SourceRecord) => {
    label: string;
    pathLabel: string;
    editLabel?: string;
    browseLabel?: string;
    outline?: boolean;
    link?: { label: string; to: string };
  };
}

export interface AdminTabUi {
  id: string;
  label: string;
  permission: string;
  Panel: ComponentType;
}

export interface ExtensionNavUi {
  section?: string;
  icon?: string;
  order?: number;
  landing?: string;
  label?: string;
}

export interface ExtensionCommandUi {
  id: string;
  label: string;
  keywords?: readonly string[];
  to?: string;
  run?: () => void | Promise<unknown>;
}

export interface ActivityKindUi {
  label: string;
  icon?: string;
}

export interface DraftActionUi {
  id: string;
  label: string;
  applies?: (draft: Draft, sentence: DraftSentence) => boolean;
  run: (draft: Draft, sentence: DraftSentence) => void | Promise<unknown>;
}

export interface WikiSectionUi {
  id: string;
  title: string;
  applies?: (page: WikiPageData) => boolean;
  Section: ComponentType<{ page: WikiPageData }>;
}

export interface UiExtension {
  id: string;
  apiVersion: 1;
  routes: readonly { path: string; label: string; Page: ComponentType }[];
  sources?: readonly SourceUi[];
  graphColors?: Readonly<Record<string, string>>;
  adminTabs?: readonly AdminTabUi[];
  nav?: ExtensionNavUi;
  commands?: readonly ExtensionCommandUi[];
  activityKinds?: Readonly<Record<string, ActivityKindUi>>;
  draftActions?: readonly DraftActionUi[];
  wikiSections?: readonly WikiSectionUi[];
}

export const bundledUiExtensions = bundledExtensions;
for (const extension of bundledExtensions) {
  if (extension.graphColors) registerExtensionGraphColors(extension.graphColors);
}
const ActiveExtensions = createContext<readonly UiExtension[]>([]);
const RegionFeatures = createContext<{ settled: boolean; builder: boolean | undefined }>({ settled: false, builder: undefined });

interface RegionExtensions {
  api_version: number;
  extensions: { id: string; ui_routes: string[] }[];
  features?: { builder?: boolean };
}

export function useBuilderAvailable(): boolean | undefined {
  return useContext(RegionFeatures).builder;
}

export function useExtensionsSettled(): boolean {
  return useContext(RegionFeatures).settled;
}

export function ExtensionsProvider({ children }: { children: ReactNode }) {
  const { can, ready } = usePermissions();
  const connected = can("knowledge.use");
  const installed = useQuery({
    queryKey: ["region-extensions"],
    enabled: connected || !ready,
    queryFn: () => request<RegionExtensions>("/extensions"),
  });
  const active = connected && installed.data?.api_version === 1
    ? bundledExtensions.filter((extension) => installed.data?.extensions.some((entry) =>
      entry.id === extension.id && extension.routes.every((route) => entry.ui_routes.includes(route.path))))
    : [];
  const settled = ready && (!connected || installed.data !== undefined || installed.isError);
  const builder = installed.data?.features?.builder;
  const features = useMemo(() => ({ settled, builder }), [settled, builder]);
  return <RegionFeatures.Provider value={features}>
    <ActiveExtensions.Provider value={active}>{children}</ActiveExtensions.Provider>
  </RegionFeatures.Provider>;
}

export function useUiExtensions() {
  return useContext(ActiveExtensions);
}
