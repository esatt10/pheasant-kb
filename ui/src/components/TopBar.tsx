import { Button } from "./form";
import { Suspense, lazy, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api,
  apiBase,
  getApiToken,
  onApiAuthChanged,
  onApiAuthRequired,
  requestHeaders,
  type AuthIdentity,
} from "../api/client";
import { ApiTokenDialog } from "./ApiTokenDialog";
import { HealthBadge } from "./HealthBadge";
import { LocalAccount } from "./LocalAccount";
import { KnowledgeBaseSwitcher } from "./KnowledgeBaseSwitcher";
import { useTheme } from "../hooks/useTheme";
import { useMediaQuery } from "../hooks/useMediaQuery";
import { rememberRoot } from "../graph/root";
import { PheasantMark } from "./PheasantMark";
import { Icon } from "../shell/Icon";
import { tabOf } from "../agent/pageModel";
import { popup, usePopupOpen } from "../agent/pageStore";
import { askShell, onShell, SHELL_EVENTS } from "../shell/events";

const McpDialog = lazy(() => import("./McpDialog").then((module) => ({ default: module.McpDialog })));
const IS_MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);

export function TopBar() {
  const { pathname } = useLocation();
  const central = pathname === "/builder" || pathname === "/agent";
  const [theme, toggleTheme] = useTheme();
  const agentOpen = usePopupOpen();
  const [showMcp, setShowMcp] = useState(false);
  const [showApiAuth, setShowApiAuth] = useState(false);
  const [apiToken, setApiTokenState] = useState(getApiToken);
  const [identity, setIdentity] = useState<AuthIdentity | null>(null);
  const [identityGeneration, setIdentityGeneration] = useState(0);
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  const queryClient = useQueryClient();

  useEffect(() => {
    const off = [
      onApiAuthRequired(() => setShowApiAuth(true)),
      onApiAuthChanged(() => setApiTokenState(getApiToken())),
      onShell(SHELL_EVENTS.openAgent, () => setShowMcp(true)),
      onShell(SHELL_EVENTS.openApiAuth, () => setShowApiAuth(true)),
      onShell(SHELL_EVENTS.toggleTheme, toggleTheme),
    ];
    return () => off.forEach((remove) => remove());
  }, [toggleTheme]);

  useEffect(() => {
    if (!menuOpen) return;
    const onPointer = (event: PointerEvent) => {
      if (!menuRef.current?.contains(event.target as Node)) setMenuOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setMenuOpen(false);
        menuRef.current?.querySelector<HTMLButtonElement>("button")?.focus();
      }
    };
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [menuOpen]);

  useEffect(() => {
    let active = true;
    if (!apiToken) {
      setIdentity(null);
      void fetch(`${apiBase()}/auth/me`, { headers: requestHeaders() }).then((response) => {
        if (response.ok) return response.json() as Promise<AuthIdentity>;
        return null;
      }).then((value) => { if (active) setIdentity(value); }).catch(() => {});
      return () => { active = false; };
    }
    api.me().then((value) => { if (active) setIdentity(value); }).catch(() => { if (active) setIdentity(null); });
    return () => { active = false; };
  }, [apiToken, identityGeneration]);

  useEffect(() => {
    const changed = () => { setIdentity(null); setIdentityGeneration((value) => value + 1); };
    window.addEventListener("pheasant:local-auth-changed", changed);
    return () => window.removeEventListener("pheasant:local-auth-changed", changed);
  }, [queryClient]);

  const standalone = useMediaQuery("(display-mode: standalone)");
  const overview = useQuery({ queryKey: ["overview"], queryFn: api.overview, staleTime: 30_000, enabled: !central });
  const root = overview.data?.knowledge_base;
  useEffect(() => {
    if (root) rememberRoot(root);
  }, [root]);
  const workspace = useQuery({ queryKey: ["workspace", "current"], queryFn: api.currentWorkspace, staleTime: 300_000, retry: false });
  const workspaceName = workspace.data?.scope === "workspace" && !workspace.data.default ? workspace.data.name : null;

  const account = identity?.person
    ? identity.display_name || identity.principal
    : apiToken ? "API connected" : "Connect API";

  function choose(action: () => void) {
    setMenuOpen(false);
    action();
  }

  return (
    <header className="topbar">
      <div className="topbar__brand">
        <span className="topbar__logo" aria-hidden>
          <PheasantMark />
        </span>
        <span className="topbar__name">pheasant</span>
        {workspaceName ? (
          <span className="muted small" title="Your organization's workspace">
            {workspaceName}
          </span>
        ) : null}
        {central ? <span className="muted small">{pathname === "/agent" ? "All knowledge bases" : "Workspace"}</span> : <KnowledgeBaseSwitcher fallbackName={overview.data?.name} />}
      </div>

      <Button variant="plain"
        type="button"
        className="topbar__search"
        onClick={() => askShell(SHELL_EVENTS.openCommands)}
        aria-keyshortcuts={IS_MAC ? "Meta+K" : "Control+K"}
      >
        <Icon name="search" size={16} />
        <span className="topbar__search-label">Search or jump to…</span>
        <kbd className="topbar__search-key">{IS_MAC ? "⌘K" : "Ctrl K"}</kbd>
      </Button>

      <div className="topbar__right">
        {tabOf(pathname) ? (
          <Button size="small" className="topbar__agent" data-permission="knowledge.use" aria-haspopup="dialog" aria-expanded={agentOpen} aria-label="Agent, for what is open here" title="Tell the agent what to do here" onClick={popup.toggle}>
            <Icon name="pheasant" size={18} />
            <span className="topbar__agent-label">Agent</span>
          </Button>
        ) : null}
        <HealthBadge />
        <LocalAccount />
        <div className="topbar__account" ref={menuRef}>
          <Button size="small"
            type="button" className="topbar__account-btn"
            aria-haspopup="menu"
            aria-expanded={menuOpen}
            aria-controls="topbar-account"
            onClick={() => setMenuOpen((open) => !open)}
          >
            <Icon name="key" size={16} />
            <span className="topbar__account-label">{account}</span>
          </Button>
          {menuOpen ? (
            <div id="topbar-account" className="menu" role="menu">
              <Button variant="plain" type="button" role="menuitem" className="menu__item" onClick={() => choose(() => setShowApiAuth(true))}>
                <Icon name="key" size={16} /> {apiToken ? "API connection" : "Connect API"}
              </Button>
              <Button variant="plain" type="button" role="menuitem" className="menu__item" onClick={() => choose(() => setShowMcp(true))}>
                <Icon name="plug" size={16} /> Connect agent
              </Button>
              <Button variant="plain" type="button" role="menuitem" className="menu__item" onClick={() => choose(toggleTheme)}>
                <Icon name="theme" size={16} /> {theme === "dark" ? "Light theme" : "Dark theme"}
              </Button>
              {standalone ? (
                <Button variant="plain" type="button" role="menuitem" className="menu__item" onClick={() => window.location.reload()}>
                  <Icon name="sync" size={16} /> Reload
                </Button>
              ) : null}
            </div>
          ) : null}
        </div>
      </div>

      {showMcp ? <Suspense fallback={null}><McpDialog onClose={() => setShowMcp(false)} /></Suspense> : null}
      {showApiAuth ? (
        <ApiTokenDialog
          onClose={() => setShowApiAuth(false)}
          onSaved={() => {
            setApiTokenState(getApiToken());
          }}
        />
      ) : null}
    </header>
  );
}
