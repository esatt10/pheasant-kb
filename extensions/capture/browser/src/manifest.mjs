import { CHROMIUM_KEY, FIREFOX_ID } from "./config.mjs";

export const PERMISSIONS = ["activeTab", "alarms", "contextMenus", "identity", "scripting", "storage"];

export const ICONS = { 16: "icons/16.png", 32: "icons/32.png", 48: "icons/48.png", 128: "icons/128.png" };

export const BROWSERS = ["chromium", "firefox"];

export function manifestFor(browser, { version = "1.0.0", testHosts = [] } = {}) {
  if (!BROWSERS.includes(browser)) {
    throw new Error(`unknown browser "${browser}"; expected one of ${BROWSERS.join(", ")}`);
  }
  const shared = {
    manifest_version: 3,
    name: "Pheasant capture",
    short_name: "Pheasant",
    version,
    description: "Save pages and highlights to your Pheasant knowledge base.",
    incognito: "not_allowed",
    permissions: [...PERMISSIONS],
    host_permissions: [...testHosts],
    optional_host_permissions: ["https://*/*", "http://localhost/*", "http://127.0.0.1/*"],
    icons: ICONS,
    action: { default_title: "Pheasant capture", default_popup: "popup.html", default_icon: ICONS },
    commands: {
      save: {
        suggested_key: { default: "Ctrl+Shift+S" },
        description: "Save this page with the selected text as a highlight",
      },
      star: {
        suggested_key: { default: "Alt+Shift+F" },
        description: "Star this page",
      },
    },
  };
  if (browser === "chromium") {
    return {
      ...shared,
      key: CHROMIUM_KEY,
      optional_permissions: ["pageCapture"],
      background: { service_worker: "background.js", type: "module" },
    };
  }
  return {
    ...shared,
    background: { scripts: ["background.js"], type: "module" },
    browser_specific_settings: { gecko: { id: FIREFOX_ID, strict_min_version: "128.0" } },
  };
}
