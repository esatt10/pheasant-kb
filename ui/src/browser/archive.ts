import { useCallback } from "react";
import { useQueryClient } from "@tanstack/react-query";

const AFFECTED = new Set([
  "browse",
  "source-rail-summary",
  "document-content",
  "archived",
  "documents",
  "overview",
  "sources",
  "knowledge-base",
  "taxonomy",
  "graph",
  "graph-path",
  "horizon-graph",
  "node-content",
  "explain",
]);

export function useArchiveRefresh(): (options?: { again?: boolean }) => void {
  const queryClient = useQueryClient();
  return useCallback(
    (options) => {
      const refresh = () =>
        queryClient.invalidateQueries({ predicate: (query) => AFFECTED.has(String(query.queryKey[0])) });
      refresh();
      if (options?.again) {
        for (const delay of [1500, 5000]) window.setTimeout(refresh, delay);
      }
    },
    [queryClient],
  );
}
