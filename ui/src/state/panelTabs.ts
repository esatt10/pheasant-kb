export type PanelTab = "node" | "taxonomy";
export const PANEL_TABS: PanelTab[] = ["node", "taxonomy"];
export const PANEL_TAB_LABELS: Record<PanelTab, string> = {
  node: "Node",
  taxonomy: "Taxonomy",
};
export const DEFAULT_PANEL_TAB: PanelTab = "taxonomy";
export const DEFAULT_DOCKED: PanelTab[] = ["node", "taxonomy"];

export function isPanelTab(id: string | null | undefined): id is PanelTab {
  return (PANEL_TABS as string[]).includes(id ?? "");
}
