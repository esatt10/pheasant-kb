import { QueryClient, type Query } from "@tanstack/react-query";
import { withSignal } from "./ambientSignal";
import { isRefusal, noteDuration } from "./polling";

const FRESH_MS = 30_000;
const KEPT_MS = 30 * 60_000;

const FINISH_FIRST_LOAD = new Set([
  "sources",
  "overview",
  "knowledge-bases",
  "capabilities",
  "region-extensions",
  "gaps",
  "gtm-catalog",
  "pipelines",
  "ingest-monitor",
  "horizon-graph",
]);

export function finishesUnwatched(queryKey: readonly unknown[], hasData: boolean): boolean {
  return !hasData && FINISH_FIRST_LOAD.has(String(queryKey[0]));
}

interface Fetching {
  signal: AbortSignal;
  fetchFn: () => unknown;
}

function onFetch(context: Fetching, query: Query<any, any, any, any>): void {
  const run = context.fetchFn;
  const source = finishesUnwatched(query.queryKey, query.state.data !== undefined) ? null : () => context.signal;
  context.fetchFn = async () => {
    const started = Date.now();
    const result = await withSignal(source, run);
    noteDuration(query.queryHash, Date.now() - started);
    return result;
  };
}

export function createSharedCache(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        refetchOnWindowFocus: false,
        retry: (failures, error) => failures < 1 && !isRefusal(error),
        staleTime: FRESH_MS,
        gcTime: KEPT_MS,
        behavior: { onFetch },
      },
    },
  });
}

export function emptyCache(client: QueryClient): void {
  client.removeQueries({ type: "inactive" });
  void client.resetQueries({ type: "active" });
}

export interface CacheScope {
  knowledgeBase: () => string;
  onKnowledgeBase: (listener: () => void) => () => void;
  onPerson: (listener: () => void) => () => void;
  onSignedOut: (listener: () => void) => () => void;
}

export function bindCacheScope(client: QueryClient, scope: CacheScope): () => void {
  let knowledgeBase = scope.knowledgeBase();
  const stops = [
    scope.onKnowledgeBase(() => {
      const next = scope.knowledgeBase();
      if (next === knowledgeBase) return;
      knowledgeBase = next;
      emptyCache(client);
    }),
    scope.onPerson(() => emptyCache(client)),
    scope.onSignedOut(() => client.removeQueries({ type: "inactive" })),
  ];
  return () => stops.forEach((stop) => stop());
}
