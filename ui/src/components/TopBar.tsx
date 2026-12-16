import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { NavLink } from "react-router-dom";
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
import { McpDialog } from "./McpDialog";
import { useTheme } from "../hooks/useTheme";
import { PheasantMark } from "./PheasantMark";
import { Icon } from "../shell/Icon";
import { askShell, onShell, SHELL_EVENTS } from "../shell/events";

const IS_MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);

/**
 * The bar across the top of every page: which knowledge base this is, the
 * command bar, health and one account menu.
 *
 * It no longer navigates (`shell/AppNav.tsx` does, at every width), so it is
 * the same on a phone and a desktop and needs no folding menu. It owns the
 * two connection dialogs and the theme, and anything else in the app (the
 * command bar, a button inside a page, an extension command) opens them with
 * `askShell`, so there is one copy of each.
 */
export function TopBar() {
  const [theme, toggleTheme] = useTheme();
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

  // Who the tab's credential names, for the account button.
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
    const changed = () => { setIdentity(null); setIdentityGeneration((value) => value + 1); void queryClient.resetQueries(); };
    window.addEventListener("pheasant:local-auth-changed", changed);
    return () => window.removeEventListener("pheasant:local-auth-changed", changed);
  }, [queryClient]);

  // The name only. Activity refreshes it when a sync starts or ends, so it
  // needs no timer of its own.
  const overview = useQuery({ queryKey: ["overview"], queryFn: api.overview, staleTime: 30_000 });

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
        <KnowledgeBaseSwitcher fallbackName={overview.data?.name} />
      </div>

      <div className="topbar__middle">
        <button
          type="button"
          className="topbar__search"
          onClick={() => askShell(SHELL_EVENTS.openCommands)}
          aria-keyshortcuts={IS_MAC ? "Meta+K" : "Control+K"}
        >
          <Icon name="search" size={16} />
          <span className="topbar__search-label">Search or jump to…</span>
          <kbd className="topbar__search-key">{IS_MAC ? "⌘K" : "Ctrl K"}</kbd>
        </button>
        <NavLink
          to="/builder"
          className={({ isActive }) => `topbar__builder${isActive ? " topbar__builder--active" : ""}`}
          aria-label="Knowledge Builder"
        >
          <Icon name="agent" size={16} />
          <span>Knowledge Builder</span>
        </NavLink>
      </div>

      <div className="topbar__right">
        <HealthBadge />
        <LocalAccount />
        <div className="topbar__account" ref={menuRef}>
          <button
            type="button"
            className="btn btn--small topbar__account-btn"
            aria-haspopup="menu"
            aria-expanded={menuOpen}
            aria-controls="topbar-account"
            onClick={() => setMenuOpen((open) => !open)}
          >
            <Icon name="key" size={16} />
            <span className="topbar__account-label">{account}</span>
          </button>
          {menuOpen ? (
            <div id="topbar-account" className="menu" role="menu">
              <button type="button" role="menuitem" className="menu__item" onClick={() => choose(() => setShowApiAuth(true))}>
                <Icon name="key" size={16} /> {apiToken ? "API connection" : "Connect API"}
              </button>
              <button type="button" role="menuitem" className="menu__item" onClick={() => choose(() => setShowMcp(true))}>
                <Icon name="plug" size={16} /> Connect agent
              </button>
              <button type="button" role="menuitem" className="menu__item" onClick={() => choose(toggleTheme)}>
                <Icon name="theme" size={16} /> {theme === "dark" ? "Light theme" : "Dark theme"}
              </button>
            </div>
          ) : null}
        </div>
      </div>

      {showMcp ? <McpDialog onClose={() => setShowMcp(false)} /> : null}
      {showApiAuth ? (
        <ApiTokenDialog
          onClose={() => setShowApiAuth(false)}
          onSaved={() => {
            setApiTokenState(getApiToken());
            void queryClient.invalidateQueries();
          }}
        />
      ) : null}
    </header>
  );
}
