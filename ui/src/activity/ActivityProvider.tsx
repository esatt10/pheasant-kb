import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, api, apiBase, errorDetail, getActiveKnowledgeBase, onApiAuthChanged, request, requestHeaders } from "../api/client";
import { isRefusal } from "../api/polling";
import { serviceErrorMessage } from "../components/form";
import { takeExport } from "../state/background";
import { trackWrite } from "../state/receipts";
import type { VisibilityToken } from "../api/types";
import {
  exportsReady,
  parseEvents,
  transitions,
  withRequested,
  type ActivityItem,
  type ActivityListing,
  type PendingRequest,
} from "./model";

type Connection = "connecting" | "live" | "polling" | "offline" | "refused";

interface ActivityContextValue {
  listing: ActivityListing | null;
  items: ActivityItem[];
  connection: Connection;
  refusal: string | null;
  noteRequested: (source: string | null, label: string) => void;
  refresh: () => void;
  startSync: (source: string) => Promise<void>;
  syncReceipts: SyncReceipt[];
  forgetSyncReceipt: (source: string) => void;
}

const ActivityContext = createContext<ActivityContextValue>({
  listing: null,
  items: [],
  connection: "connecting",
  refusal: null,
  noteRequested: () => undefined,
  refresh: () => undefined,
  startSync: async () => undefined,
  syncReceipts: [],
  forgetSyncReceipt: () => undefined,
});

export interface SyncReceipt {
  knowledgeBase: string;
  source: string;
  requestId: string | null;
  at: number;
  error?: string;
}
const SYNC_RECEIPTS_KEY = "pheasant.sync-receipts.v1";
function readSyncReceipts(): SyncReceipt[] {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(SYNC_RECEIPTS_KEY) ?? "[]");
    if (!Array.isArray(stored)) return [];
    return stored.filter((row): row is SyncReceipt =>
      !!row && typeof row.source === "string" && typeof row.knowledgeBase === "string" &&
      typeof row.at === "number" && (row.requestId === null || typeof row.requestId === "string") &&
      (row.error === undefined || typeof row.error === "string"),
    ).slice(0, 100).map((row) => row.requestId || row.error ? row : {
      ...row, error: "This tab closed before confirmation. Check Activity before retrying.",
    });
  } catch {
    return [];
  }
}

export const STREAM_LIMIT = 100;
const FIRST_EVENT_MS = 8000;
const RETRY_MS = 3000;
const STREAM_AGAIN_MS = 60_000;
const ACTIVE_POLL_MS = 1000;
const IDLE_POLL_MS = 5000;

export function ActivityProvider({ children }: { children: ReactNode }) {
  const client = useQueryClient();
  const [listing, setListing] = useState<ActivityListing | null>(null);
  const [connection, setConnection] = useState<Connection>("connecting");
  const [refusal, setRefusal] = useState<string | null>(null);
  const [pending, setPending] = useState<PendingRequest[]>([]);
  const [syncReceipts, setSyncReceipts] = useState<SyncReceipt[]>(readSyncReceipts);
  const starts = useRef(new Set<string>());
  const [now, setNow] = useState(() => Date.now());
  const [generation, setGeneration] = useState(0);
  const last = useRef<ActivityListing | null>(null);
  const authEpoch = useRef(0);
  const activeStream = useRef<AbortController | null>(null);

  const accept = useCallback(
    (next: ActivityListing) => {
      const previous = last.current;
      last.current = next;
      setListing(next);
      setNow(Date.now());
      if (previous && transitions(previous.items, next.items)) {
        void client.invalidateQueries({ queryKey: ["sources"] }, { cancelRefetch: false });
        void client.invalidateQueries({ queryKey: ["overview"] }, { cancelRefetch: false });
        void client.invalidateQueries({ queryKey: ["source-rail-summary"] }, { cancelRefetch: false });
        void client.invalidateQueries({ queryKey: ["pipelines"] }, { cancelRefetch: false });
        void client.invalidateQueries({ queryKey: ["index-queue"] }, { cancelRefetch: false });
      }
      for (const item of exportsReady(next.items, takeExport)) {
        for (const file of item.files) void api.downloadJobFile(item.job_id!, file.part, file.filename);
      }
    },
    [client],
  );

  useEffect(() => onApiAuthChanged(() => setGeneration((value) => value + 1)), []);
  useEffect(() => {
    const changed = () => {
      authEpoch.current += 1;
      activeStream.current?.abort();
      last.current = null;
      setListing(null);
      setPending([]);
      setConnection("connecting");
      setGeneration((value) => value + 1);
    };
    window.addEventListener("pheasant:local-auth-changed", changed);
    return () => window.removeEventListener("pheasant:local-auth-changed", changed);
  }, []);

  useEffect(() => {
    const epoch = authEpoch.current;
    setRefusal(null);
    let stopped = false;
    let controller: AbortController | null = null;
    let timer: number | null = null;
    let failures = 0;

    const clear = () => {
      if (timer !== null) window.clearTimeout(timer);
      timer = null;
    };
    const later = (fn: () => void, ms: number) => {
      clear();
      timer = window.setTimeout(fn, ms);
    };
    const refuse = (error: unknown) => {
      clear();
      controller?.abort();
      setRefusal(serviceErrorMessage(error, "The region refused the activity request."));
      setConnection("refused");
    };

    async function poll(until: number) {
      if (stopped || document.hidden) return;
      try {
        const next = await request<ActivityListing>(`/activity?limit=${STREAM_LIMIT}`);
        if (stopped || epoch !== authEpoch.current) return;
        accept(next);
        setConnection("polling");
      } catch (error) {
        if (stopped) return;
        if (isRefusal(error)) return refuse(error);
        setConnection("offline");
      }
      if (stopped) return;
      if (Date.now() >= until) return void stream();
      const active = (last.current?.active_count ?? 0) > 0;
      later(() => void poll(until), active ? ACTIVE_POLL_MS : IDLE_POLL_MS);
    }

    async function stream() {
      if (stopped || document.hidden) return;
      clear();
      controller?.abort();
      const own = new AbortController();
      controller = own;
      activeStream.current = own;
      setConnection((value) => (value === "live" ? value : "connecting"));
      let gotSnapshot = false;
      const watchdog = window.setTimeout(() => {
        if (!gotSnapshot) own.abort();
      }, FIRST_EVENT_MS);
      try {
        const headers = requestHeaders({ accept: "text/event-stream" }, false, true);
        if (last.current?.version) headers.set("last-event-id", last.current.version);
        const response = await fetch(`${apiBase()}/activity/stream?limit=${STREAM_LIMIT}`, {
          headers,
          signal: own.signal,
          cache: "no-store",
        });
        if (!response.ok) {
          const body: unknown = await response.json().catch(() => null);
          throw new ApiError(errorDetail(body, `stream answered ${response.status}`), response.status);
        }
        const type = response.headers.get("content-type") ?? "";
        if (!response.body || !type.includes("text/event-stream")) {
          throw new Error(`stream answered ${response.status}`);
        }
        if (last.current) gotSnapshot = true;
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const parsed = parseEvents(buffer);
          buffer = parsed.rest;
          for (const event of parsed.events) {
            if (stopped || epoch !== authEpoch.current) return;
            if (event.event !== "snapshot") continue;
            gotSnapshot = true;
            failures = 0;
            setConnection("live");
            accept(JSON.parse(event.data) as ActivityListing);
          }
          if (gotSnapshot) setConnection("live");
        }
        window.clearTimeout(watchdog);
        if (!gotSnapshot) throw new Error("stream closed before its first snapshot");
        if (!stopped) void stream();
      } catch (error) {
        window.clearTimeout(watchdog);
        if (stopped) return;
        if (isRefusal(error)) return refuse(error);
        failures += gotSnapshot ? 0 : 1;
        if (!gotSnapshot && (failures >= 3 || own.signal.aborted)) {
          failures = 0;
          void poll(Date.now() + STREAM_AGAIN_MS);
        } else {
          setConnection(last.current ? "live" : "connecting");
          later(() => void stream(), RETRY_MS);
        }
      }
    }

    const onVisibility = () => {
      if (document.hidden) {
        clear();
        controller?.abort();
      } else {
        void stream();
      }
    };
    document.addEventListener("visibilitychange", onVisibility);
    void stream();
    return () => {
      stopped = true;
      clear();
      controller?.abort();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [accept, generation]);

  useEffect(() => {
    if (!pending.length) return;
    const tick = window.setTimeout(() => setNow(Date.now()), 1000);
    return () => window.clearTimeout(tick);
  }, [pending, now]);

  const merged = useMemo(() => withRequested(listing?.items ?? [], pending, now), [listing, pending, now]);
  useEffect(() => {
    if (merged.pending.length !== pending.length) setPending(merged.pending);
  }, [merged.pending, pending.length]);

  const noteRequested = useCallback((source: string | null, label: string) => {
    const at = Date.now();
    setNow(at);
    setPending((current) => [...current, { id: `requested-${at}-${current.length}`, label, source, at }]);
  }, []);

  const refresh = useCallback(() => {
    const epoch = authEpoch.current;
    void request<ActivityListing>(`/activity?limit=${STREAM_LIMIT}`).then((next) => {
      if (epoch === authEpoch.current) accept(next);
    }).catch(() => undefined);
  }, [accept]);

  const startSync = useCallback(async (source: string) => {
    const knowledgeBase = getActiveKnowledgeBase();
    const key = `${knowledgeBase}\0${source}`;
    if (starts.current.has(key)) return;
    const existing = syncReceipts.find((receipt) => receipt.knowledgeBase === knowledgeBase && receipt.source === source);
    starts.current.add(key);
    if (existing) {
      let item = existing.requestId && last.current?.items.find((entry) => entry.request_id === existing.requestId);
      if (!item && existing.requestId) {
        try {
          const exact = await request<ActivityListing>(`/activity?request_id=${encodeURIComponent(existing.requestId)}`);
          item = exact.items.find((entry) => entry.request_id === existing.requestId);
        } catch { }
      }
      if (!item || item.active) { starts.current.delete(key); return; }
    }
    const at = Date.now();
    const save = (receipt: SyncReceipt) => setSyncReceipts((current) => {
      const next = [receipt, ...current.filter((entry) => entry.knowledgeBase !== knowledgeBase || entry.source !== source)].slice(0, 100);
      try { localStorage.setItem(SYNC_RECEIPTS_KEY, JSON.stringify(next)); } catch { }
      return next;
    });
    save({ knowledgeBase, source, requestId: null, at });
    try {
      const result = await api.syncSource(source, "incremental", false);
      const token = (result as { visibility?: VisibilityToken | null }).visibility;
      if (token?.token && getActiveKnowledgeBase() === knowledgeBase) {
        trackWrite({ label: `Sync ${source}`, source, token });
      }
      const requestId = "request_id" in result && typeof result.request_id === "string" ? result.request_id : null;
      save({ knowledgeBase, source, requestId, at, ...(requestId ? {} : { error: "The server did not return a receipt. Check Activity before starting another sync." }) });
      refresh();
    } catch (error) {
      save({ knowledgeBase, source, requestId: null, at, error: `Could not confirm the request: ${(error as Error).message}. Check Activity before starting another sync.` });
    } finally { starts.current.delete(key); }
  }, [refresh, syncReceipts]);

  const forgetSyncReceipt = useCallback((source: string) => {
    const knowledgeBase = getActiveKnowledgeBase();
    setSyncReceipts((current) => {
      const next = current.filter((entry) => entry.knowledgeBase !== knowledgeBase || entry.source !== source);
      try { localStorage.setItem(SYNC_RECEIPTS_KEY, JSON.stringify(next)); } catch { }
      return next;
    });
  }, []);
  const value = useMemo(
    () => ({ listing, items: merged.items, connection, refusal, noteRequested, refresh, startSync, syncReceipts, forgetSyncReceipt }),
    [listing, merged.items, connection, refusal, noteRequested, refresh, startSync, syncReceipts, forgetSyncReceipt],
  );
  return <ActivityContext.Provider value={value}>{children}</ActivityContext.Provider>;
}

export function useActivity(): ActivityContextValue {
  return useContext(ActivityContext);
}

export function useSourceActivity(source: string): ActivityItem | undefined {
  const { items } = useActivity();
  return items.find((item) => item.active && item.source === source);
}

export function useSourceSyncReceipt(source: string) {
  const { syncReceipts, items } = useActivity();
  const receipt = syncReceipts.find((entry) => entry.knowledgeBase === getActiveKnowledgeBase() && entry.source === source);
  const exact = useQuery({
    queryKey: ["activity-receipt", receipt?.knowledgeBase, receipt?.requestId],
    queryFn: () => request<ActivityListing>(`/activity?request_id=${encodeURIComponent(receipt!.requestId!)}`),
    enabled: !!receipt?.requestId && !items.some((entry) => entry.request_id === receipt.requestId),
  });
  if (!receipt) return undefined;
  const item = receipt.requestId ? items.find((entry) => entry.request_id === receipt.requestId) ?? exact.data?.items.find((entry) => entry.request_id === receipt.requestId) : undefined;
  const params = new URLSearchParams({ request: receipt.requestId ?? "", kb: receipt.knowledgeBase });
  const error = receipt.error ?? (receipt.requestId && !item && (exact.isError || exact.isSuccess)
    ? "Status unconfirmed. Check Activity before retrying." : undefined);
  return { item, href: `/activity?${params}`, pending: !item || item.active, error, receipt };
}
