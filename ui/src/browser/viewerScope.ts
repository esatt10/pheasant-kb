import { createContext, useContext } from "react";

export const ViewerKnowledgeBase = createContext<string | undefined>(undefined);

export function useViewerKnowledgeBase(): string | undefined {
  return useContext(ViewerKnowledgeBase);
}
