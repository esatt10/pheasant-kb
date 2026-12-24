import { useQuery } from "@tanstack/react-query";
import { useSession } from "../state/session";
import { useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import { atHome, type Home } from "../api/home";
import type { VisualResponse } from "../api/types";
import { useAppliedTheme } from "../hooks/useTheme";
import { usePermissions } from "../state/permissions";

const PROTOCOL_VERSION = "2026-01-26";
const MIN_HEIGHT = 80;
const MAX_HEIGHT = 900;

type DisplayMode = "inline" | "fullscreen";
const DISPLAY_MODES: DisplayMode[] = ["inline", "fullscreen"];

interface JsonRpc {
  jsonrpc: "2.0";
  id?: number | string;
  method?: string;
  params?: Record<string, unknown>;
}

export function McpAppFrame({
  result,
  onAsk,
  onRedrawn,
  onSaved,
  title = "Visual",
}: {
  result: Record<string, unknown>;
  onAsk?: (text: string) => void;
  onRedrawn?: (drawn: VisualResponse) => void;
  onSaved?: (id: string, source: string | null, home: Home | null) => void;
  title?: string;
}) {
  const frameRef = useRef<HTMLIFrameElement>(null);
  const [height, setHeight] = useState(MIN_HEIGHT * 3);
  const [ready, setReady] = useState(false);
  const [mode, setMode] = useState<DisplayMode>("inline");
  const theme = useAppliedTheme();
  const { can } = usePermissions();
  const maySave = can("artifacts.manage");
  const view = useQuery({
    queryKey: ["mcp-app-knowledge-view"],
    queryFn: api.knowledgeView,
    staleTime: Infinity,
  });

  const conversationId = useSession().state.conversationId;
  const latest = useRef({ result, onAsk, onRedrawn, onSaved, theme, mode, maySave, conversationId });
  latest.current = { result, onAsk, onRedrawn, onSaved, theme, mode, maySave, conversationId };
  const shown = useRef<unknown>(null);

  const delivered = useRef<unknown>(null);

  const deliver = (next: Record<string, unknown>) => {
    delivered.current = next;
    shown.current = next.visual;
    frameRef.current?.contentWindow?.postMessage(
      {
        jsonrpc: "2.0",
        method: "ui/notifications/tool-result",
        params: { content: [], structuredContent: next },
      },
      "*",
    );
  };

  useEffect(() => {
    const post = (message: Record<string, unknown>) =>
      frameRef.current?.contentWindow?.postMessage({ jsonrpc: "2.0", ...message }, "*");
    const reply = (id: JsonRpc["id"], result: unknown) => post({ id, result });
    const fail = (id: JsonRpc["id"], message: string) =>
      post({ id, error: { code: -32601, message } });

    const onMessage = async (event: MessageEvent) => {
      if (!frameRef.current || event.source !== frameRef.current.contentWindow) return;
      const message = event.data as JsonRpc;
      if (!message || message.jsonrpc !== "2.0" || !message.method) return;
      const params = message.params ?? {};
      switch (message.method) {
        case "ui/initialize":
          reply(message.id, {
            protocolVersion: PROTOCOL_VERSION,
            hostInfo: { name: "pheasant-ui", version: "1" },
            hostCapabilities: { openLinks: {}, serverTools: {} },
            hostContext: {
              pheasantCanSaveArtifact: latest.current.maySave,
              theme: latest.current.theme,
              displayMode: latest.current.mode,
              availableDisplayModes: DISPLAY_MODES,
            },
          });
          return;
        case "ui/notifications/initialized":
          setReady(true);
          deliver(latest.current.result);
          return;
        case "ui/request-display-mode": {
          const asked = params.mode as DisplayMode;
          if (DISPLAY_MODES.includes(asked)) setMode(asked);
          reply(message.id, {
            mode: DISPLAY_MODES.includes(asked) ? asked : latest.current.mode,
          });
          return;
        }
        case "ui/notifications/size-changed": {
          if (latest.current.mode === "fullscreen") return;
          const next = Number(params.height);
          if (Number.isFinite(next)) setHeight(Math.min(MAX_HEIGHT, Math.max(MIN_HEIGHT, next + 4)));
          return;
        }
        case "tools/call": {
          const name = String(params.name ?? "");
          const args = (params.arguments ?? {}) as Record<string, unknown>;
          try {
            if (name === "get_image" && typeof args.node_id === "string") {
              const image = await api.mediaBase64(args.node_id);
              reply(message.id, { content: [{ type: "image", ...image }] });
              return;
            }
            if (name === "create_visual" && typeof args.request === "string") {
              const drawn = await api.visualize({
                request: args.request,
                node_ids: Array.isArray(args.node_ids) ? args.node_ids.map(String) : [],
                kind: typeof args.kind === "string" ? args.kind : null,
                conversation_id: latest.current.conversationId ?? null,
              });
              reply(message.id, { content: [], structuredContent: drawn });
              shown.current = drawn.visual;
              latest.current.onRedrawn?.(drawn);
              return;
            }
            if (name === "save_artifact") {
              if (!latest.current.maySave) throw new Error("permission required: artifacts.manage");
              const saved = await atHome((headers) => api.saveArtifact({
                title: typeof args.title === "string" ? args.title : undefined,
                kind: "report",
                markdown: typeof args.markdown === "string" ? args.markdown : undefined,
                visual: args.visual,
                citations: Array.isArray(args.citations) ? args.citations : undefined,
              }, headers));
              reply(message.id, { content: [], structuredContent: saved });
              latest.current.onSaved?.(saved.id, saved.source, saved.home);
              return;
            }
          } catch (error) {
            reply(message.id, {
              isError: true,
              content: [{ type: "text", text: (error as Error).message }],
            });
            return;
          }
          fail(message.id, `tool ${name} is not available in this host`);
          return;
        }
        case "ui/message": {
          const content = params.content as { text?: string } | undefined;
          if (content?.text) latest.current.onAsk?.(content.text);
          reply(message.id, {});
          return;
        }
        case "ui/open-link": {
          const url = String(params.url ?? "");
          if (/^https?:\/\//i.test(url)) window.open(url, "_blank", "noopener,noreferrer");
          reply(message.id, {});
          return;
        }
        default:
          if (message.id !== undefined) fail(message.id, `unsupported: ${message.method}`);
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, []);

  useEffect(() => {
    if (!ready) return;
    if (result === delivered.current) return;
    if (result.visual !== undefined && result.visual === shown.current) {
      delivered.current = result;
      return;
    }
    deliver(result);
  }, [ready, result]);

  useEffect(() => {
    if (!ready) return;
    frameRef.current?.contentWindow?.postMessage(
      { jsonrpc: "2.0", method: "ui/notifications/host-context-changed", params: { theme } },
      "*",
    );
  }, [ready, theme]);

  useEffect(() => {
    if (!ready) return;
    frameRef.current?.contentWindow?.postMessage(
      { jsonrpc: "2.0", method: "ui/notifications/host-context-changed", params: { displayMode: mode, pheasantCanSaveArtifact: maySave } },
      "*",
    );
  }, [ready, mode, maySave]);

  useEffect(() => {
    if (mode !== "fullscreen") return;
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMode("inline");
    };
    window.addEventListener("keydown", onKey);
    frameRef.current?.focus();
    return () => {
      document.body.style.overflow = previous;
      window.removeEventListener("keydown", onKey);
    };
  }, [mode]);

  if (view.isError) return <div className="muted">The visual view could not be loaded.</div>;
  if (!view.data) return <div className="muted">Loading the visual…</div>;
  const fullscreen = mode === "fullscreen";
  return (
    <div className="mcp-app-slot" style={{ height }}>
      <iframe
        ref={frameRef}
        className={fullscreen ? "mcp-app-frame mcp-app-frame--fullscreen" : "mcp-app-frame"}
        title={title}
        sandbox="allow-scripts"
        srcDoc={view.data}
        style={fullscreen ? undefined : { height }}
      />
    </div>
  );
}
