import { createContext, useContext, type ComponentType, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import bundledExtensions from "virtual:pheasant-extensions";
import { request } from "./api/client";
import type { SourceRecord } from "./api/types";
import { registerExtensionGraphColors } from "./graph/graphStyles";
import { usePermissions } from "./state/permissions";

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

/** A tab an extension adds to the Admin page, offered only with `permission`. */
export interface AdminTabUi {
  id: string;
  label: string;
  permission: string;
  Panel: ComponentType;
}

/**
 * Where an extension's pages sit in the navigation. Extension pages always
 * join More (a phone's bar holds the five primary places and nothing else);
 * `section` is the heading they go under there, `icon` a glyph name from
 * `shell/Icon.tsx` and `order` their place within the section.
 */
export interface ExtensionNavUi {
  section?: string;
  icon?: string;
  order?: number;
}

/**
 * A command the extension adds to the command bar (⌘K): a page to open (`to`)
 * or something to do (`run`). Each should be something its page or the api
 * client already does; the bar adds no capability of its own.
 */
export interface ExtensionCommandUi {
  id: string;
  label: string;
  keywords?: readonly string[];
  to?: string;
  run?: () => void | Promise<unknown>;
}

/** How Activity shows the extension's items of one kind (`<id>:<kind>` on the server). */
export interface ActivityKindUi {
  label: string;
  icon?: string;
}

/**
 * The contract every UI extension meets. `apiVersion` stays 1: `nav`,
 * `commands` and `activityKinds` were added as optional fields, so an
 * extension written before them loads unchanged.
 */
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
}

export const bundledUiExtensions = bundledExtensions;
for (const extension of bundledExtensions) {
  if (extension.graphColors) registerExtensionGraphColors(extension.graphColors);
}
const ActiveExtensions = createContext<readonly UiExtension[]>([]);

export function ExtensionsProvider({ children }: { children: ReactNode }) {
  const { can } = usePermissions();
  const connected = can("knowledge.use");
  const installed = useQuery({
    queryKey: ["region-extensions", connected],
    enabled: connected && bundledExtensions.length > 0,
    queryFn: () => request<{ api_version: number; extensions: { id: string; ui_routes: string[] }[] }>("/extensions"),
    retry: false,
  });
  const active = connected && installed.data?.api_version === 1
    ? bundledExtensions.filter((extension) => installed.data?.extensions.some((entry) =>
      entry.id === extension.id && extension.routes.every((route) => entry.ui_routes.includes(route.path))))
    : [];
  return <ActiveExtensions.Provider value={active}>{children}</ActiveExtensions.Provider>;
}

export function useUiExtensions() {
  return useContext(ActiveExtensions);
}
