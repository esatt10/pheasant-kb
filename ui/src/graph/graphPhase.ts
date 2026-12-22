export type GraphPhase = "loading" | "failed" | "empty" | "ready";

export function graphPhase(query: { data?: { nodes: unknown[] }; isFetching: boolean; isError: boolean }): GraphPhase {
  if (query.data?.nodes.length) return "ready";
  if (query.isFetching) return "loading";
  if (query.isError) return "failed";
  return query.data ? "empty" : "loading";
}
