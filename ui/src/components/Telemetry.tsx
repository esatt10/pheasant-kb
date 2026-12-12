import { useEffect } from "react";
import { useLocation } from "react-router-dom";
import { api } from "../api/client";
import { actions, configureBrowserTelemetry, drainUIEvents, onUIQueued, recordUI, setExtensionTelemetryRoutes } from "../telemetry";
import { useUiExtensions } from "../extensions";

export function Telemetry() {
  const { pathname } = useLocation();
  const extensions = useUiExtensions();
  useEffect(() => {
    let active = true;
    void api.authConfig().then(config => {
      if (!active) return;
      configureBrowserTelemetry(config.telemetry?.ui_enabled ?? false, config.telemetry?.sample_ratio);
      recordUI("navigate", window.location.pathname);
    }).catch(() => undefined);
    // Events go in batches five seconds after the first one queued, and a
    // tab doing nothing keeps no timer at all.
    let timer: number | undefined;
    const flush = () => {
      timer = undefined;
      const batch = drainUIEvents();
      if (batch.length) void api.uiTelemetry(batch).catch(() => undefined);
    };
    onUIQueued(() => {
      if (timer === undefined) timer = window.setTimeout(flush, 5000);
    });
    const click = (event: MouseEvent) => {
      const element = event.target instanceof Element ? event.target.closest("[data-telemetry-action]") : null;
      const action = element?.getAttribute("data-telemetry-action");
      if (action && actions.has(action)) recordUI(action, window.location.pathname);
    };
    document.addEventListener("click", click, true);
    return () => { active = false; onUIQueued(null); window.clearTimeout(timer); document.removeEventListener("click", click, true); configureBrowserTelemetry(false); };
  }, []);
  const route = extensions.some((extension) => extension.routes.some((entry) => entry.path === pathname));
  useEffect(() => {
    setExtensionTelemetryRoutes(route ? [pathname] : []);
    recordUI("navigate", pathname);
  }, [pathname, route]);
  return null;
}
