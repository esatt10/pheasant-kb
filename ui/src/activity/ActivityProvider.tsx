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
import { useQueryClient } from "@tanstack/react-query";
import { api, apiBase, onApiAuthChanged, request, requestHeaders } from "../api/client";
import { takeExport } from "../state/background";
import {
  exportsReady,
  parseEvents,
  transitions,
  withRequested,
  type ActivityItem,
  type ActivityListing,
  type PendingRequest,
} from "./model";

/**
 * One connection for the whole app: the Activity page, the navigation badge,
 * the Sources rows and the command bar all read it.
 *
 * It is an event stream (`GET /activity/stream`) read with `fetch`, not
 * `EventSource`, because the API may want a bearer token and `EventSource`
 * cannot send one. Each event is the whole snapshot, so a reconnect only has
 * to send `Last-Event-ID`. With nothing running the page holds this one
 * stream and no timers: pages that used to poll `/jobs`, `/queue`, `/sources`
 * and `/overview` every few seconds to discover work started elsewhere are
 * told instead, here, when an item starts, changes state or finishes.
 *
 * A proxy that buffers event streams delivers nothing until the connection
 * closes. If no snapshot arrives within `FIRST_EVENT_MS`, or the stream fails
 * three times running, this falls back to polling `GET /activity`, the same
 * payload: once a second while work is active, every five otherwise. It tries
 * the stream again after a minute.
 */

type Connection = "connecting" | "live" | "polling" | "offline";

interface ActivityContextValue {
  listing: ActivityListing | null;
  /** The listing's items, with presses not yet answered first (`requested`). */
  items: ActivityItem[];
  connection: Connection;
  /** Show a press at once, before the server's item exists. */
  noteRequested: (source: string | null, label: string) => void;
  /** Ask again now (after a write this tab made). */
  refresh: () => void;
}

const ActivityContext = createContext<ActivityContextValue>({
  listing: null,
  items: [],
  connection: "connecting",
  noteRequested: () => undefined,
  refresh: () => undefined,
});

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
  const [pending, setPending] = useState<PendingRequest[]>([]);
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
      if (!previous || transitions(previous.items, next.items)) {
        // What `/sources` and `/overview` show may have moved with it: a sync
        // started elsewhere, or finished.
        void client.invalidateQueries({ queryKey: ["sources"] });
        void client.invalidateQueries({ queryKey: ["overview"] });
        void client.invalidateQueries({ queryKey: ["source-rail-summary"] });
        void client.invalidateQueries({ queryKey: ["pipelines"] });
        void client.invalidateQueries({ queryKey: ["index-queue"] });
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

    async function poll(until: number) {
      if (stopped || document.hidden) return;
      try {
        const next = await request<ActivityListing>(`/activity?limit=${STREAM_LIMIT}`);
        if (stopped || epoch !== authEpoch.current) return;
        accept(next);
        setConnection("polling");
      } catch {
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
        const type = response.headers.get("content-type") ?? "";
        if (!response.ok || !response.body || !type.includes("text/event-stream")) {
          throw new Error(`stream answered ${response.status}`);
        }
        // A reconnect that already has the current snapshot is sent none.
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
        // The server closes a stream after a few minutes; carry straight on.
        if (!stopped) void stream();
      } catch {
        window.clearTimeout(watchdog);
        if (stopped) return;
        failures += gotSnapshot ? 0 : 1;
        if (!gotSnapshot && (failures >= 3 || own.signal.aborted)) {
          // Buffered, refused or unreachable: the list answers the same thing.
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

  // A pending press needs the clock only while one is shown.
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

  const value = useMemo(
    () => ({ listing, items: merged.items, connection, noteRequested, refresh }),
    [listing, merged.items, connection, noteRequested, refresh],
  );
  return <ActivityContext.Provider value={value}>{children}</ActivityContext.Provider>;
}

export function useActivity(): ActivityContextValue {
  return useContext(ActivityContext);
}

/** The active item for one source, if any: what a Sources row shows. */
export function useSourceActivity(source: string): ActivityItem | undefined {
  const { items } = useActivity();
  return items.find((item) => item.active && item.source === source);
}
