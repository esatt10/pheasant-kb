import { useEffect, useId, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { SearchResultItem } from "../api/types";
import { useActivity } from "../activity/ActivityProvider";
import { useBuilderAvailable, useUiExtensions } from "../extensions";
import { usePermissions } from "../state/permissions";
import { useSession } from "../state/session";
import { Icon } from "./Icon";
import { askShell, onShell, SHELL_EVENTS } from "./events";
import { navigation } from "./places";
import { opensBar, rank, step, type CommandEntry } from "./commands";
import { TextInput } from "../components/form";
import { tabOf } from "../agent/pageModel";
import { popup } from "../agent/pageStore";

interface Command extends CommandEntry {
  icon: string;
  run: () => void | Promise<unknown>;
}

const SEARCH_AFTER = 3;
const SEARCH_DEBOUNCE_MS = 200;

export function CommandBar() {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (opensBar(event)) {
        event.preventDefault();
        setOpen((value) => !value);
      }
    };
    window.addEventListener("keydown", onKey);
    const off = onShell(SHELL_EVENTS.openCommands, () => setOpen(true));
    return () => {
      window.removeEventListener("keydown", onKey);
      off();
    };
  }, []);
  return open ? <Palette onClose={() => setOpen(false)} /> : null;
}

function Palette({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const extensions = useUiExtensions();
  const builder = useBuilderAvailable();
  const { can } = usePermissions();
  const { dispatch } = useSession();
  const { noteRequested, refresh } = useActivity();
  const queryClient = useQueryClient();
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const [searched, setSearched] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);
  const returnTo = useRef<Element | null>(document.activeElement);
  const listId = useId();

  useEffect(() => {
    inputRef.current?.focus();
    const back = returnTo.current;
    return () => {
      if (back instanceof HTMLElement) back.focus();
    };
  }, []);

  const sources = useQuery({ queryKey: ["sources"], queryFn: api.sources, staleTime: 30_000 });

  useEffect(() => {
    const text = query.trim();
    if (text.length < SEARCH_AFTER) {
      setSearched("");
      return;
    }
    const timer = window.setTimeout(() => setSearched(text), SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [query]);
  const knowledge = useQuery({
    queryKey: ["command-search", searched],
    queryFn: () => api.search(searched, "hybrid", 6),
    enabled: searched.length >= SEARCH_AFTER && can("knowledge.use"),
    staleTime: 60_000,
    retry: false,
  });

  const commands = useMemo<Command[]>(() => {
    const go = (to: string) => () => navigate(to);
    const { all } = navigation(extensions, can, builder === false ? ["builder"] : []);
    const places: Command[] = all.map((place) => ({
      id: `go:${place.id}`,
      label: place.label,
      section: "Go to",
      icon: place.icon,
      keywords: place.keywords,
      run: go(place.to),
    }));
    const actions: Command[] = [
      {
        id: "action:sync-all",
        label: "Sync all sources",
        section: "Actions",
        icon: "sync",
        keywords: ["refresh", "index", "run"],
        run: async () => {
          noteRequested(null, "Sync all sources");
          await api.syncAll("incremental", false);
          refresh();
          navigate("/activity");
        },
      },
      { id: "action:agent", label: "Connect an agent (MCP)", section: "Actions", icon: "plug", keywords: ["mcp", "claude", "tools"], run: () => askShell(SHELL_EVENTS.openAgent) },
      { id: "action:api", label: "Connect the API", section: "Actions", icon: "key", keywords: ["token", "sign in", "auth"], run: () => askShell(SHELL_EVENTS.openApiAuth) },
      { id: "action:theme", label: "Switch theme", section: "Actions", icon: "theme", keywords: ["dark", "light"], run: () => askShell(SHELL_EVENTS.toggleTheme) },
      {
        id: "action:new-conversation",
        label: "New conversation",
        section: "Actions",
        icon: "ask",
        keywords: ["chat", "clear"],
        run: () => {
          dispatch({ type: "new-conversation" });
          navigate("/");
        },
      },
    ].filter((command) => command.id !== "action:sync-all" || can("sources.manage")) as Command[];
    const sourceCommands: Command[] = can("sources.manage")
      ? (sources.data ?? []).map((source) => ({
          id: `sync:${source.name}`,
          label: `Sync ${source.name}`,
          section: "Sources",
          icon: "sync",
          hint: source.type,
          run: async () => {
            noteRequested(source.name, `Sync ${source.name}`);
            await api.syncSource(source.name, "incremental", false);
            void queryClient.invalidateQueries({ queryKey: ["sources"] });
            refresh();
          },
        }))
      : [];
    const extensionCommands: Command[] = extensions.flatMap((extension) =>
      (extension.commands ?? []).map((command) => ({
        id: `ext:${extension.id}:${command.id}`,
        label: command.label,
        section: "Extensions" as const,
        icon: extension.nav?.icon ?? "extension",
        keywords: command.keywords,
        run: () => (command.to ? navigate(command.to) : command.run?.()),
      })),
    );
    return [...places, ...actions, ...extensionCommands, ...sourceCommands];
  }, [extensions, builder, can, navigate, noteRequested, refresh, dispatch, sources.data, queryClient]);

  const ranked = useMemo(() => rank(commands, query, 40), [commands, query]);
  const askCommand: Command | null = query.trim()
    ? {
        id: "ask:query",
        label: `Ask “${query.trim()}”`,
        section: "Actions",
        icon: "ask",
        hint: "Notebook",
        run: () => {
          dispatch({ type: "set-draft", text: query.trim() });
          navigate("/");
        },
      }
    : null;
  const agentCommand: Command | null = query.trim() && can("knowledge.use")
    ? {
        id: "agent:query",
        label: `Tell the agent “${query.trim()}”`,
        section: "Actions",
        icon: "pheasant",
        hint: "Agent",
        run: async () => {
          const { agent } = await import("../agent/workspaceStore");
          agent.draft(query.trim());
          if (tabOf(pathname)) popup.show();
          else navigate("/agent");
        },
      }
    : null;
  const hits: Command[] = (searched === query.trim() ? knowledge.data?.results ?? [] : []).slice(0, 6).map((hit, at) => hitCommand(hit, at, () => {
    if (hit.source_id && hit.relative_path) {
      const folder = hit.relative_path.includes("/") ? hit.relative_path.slice(0, hit.relative_path.lastIndexOf("/")) : "";
      dispatch({ type: "open-browser", source: hit.source_id, path: folder });
      dispatch({ type: "open-file", file: { source: hit.source_id, path: hit.relative_path } });
      navigate("/");
    } else if (hit.node_id) {
      dispatch({ type: "center-node", nodeId: hit.node_id });
      navigate("/graph");
    }
  }));
  const shown = [...ranked, ...(askCommand ? [askCommand] : []), ...(agentCommand ? [agentCommand] : []), ...hits];
  const selected = Math.min(index, Math.max(0, shown.length - 1));
  useEffect(() => setIndex(0), [query]);

  const runAt = async (at: number) => {
    const command = shown[at];
    if (!command) return;
    onClose();
    try {
      await command.run();
    } catch (error) {
      window.alert((error as Error).message);
    }
  };

  const onKeyDown = (event: React.KeyboardEvent) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      setIndex((value) => step(value, shown.length, event.key === "ArrowDown" ? 1 : -1));
    } else if (event.key === "Home" && event.ctrlKey) {
      setIndex(0);
    } else if (event.key === "End" && event.ctrlKey) {
      setIndex(shown.length - 1);
    } else if (event.key === "Enter") {
      event.preventDefault();
      void runAt(selected);
    } else if (event.key === "Escape") {
      event.preventDefault();
      onClose();
    } else if (event.key === "Tab") {
      event.preventDefault();
    }
  };

  useEffect(() => {
    document.getElementById(`${listId}-${selected}`)?.scrollIntoView({ block: "nearest" });
  }, [selected, listId]);

  let lastSection = "";
  return (
    <div className="cmdbar" role="presentation" onPointerDown={(event) => event.target === event.currentTarget && onClose()}>
      <div className="cmdbar__panel" role="dialog" aria-modal="true" aria-label="Command bar">
        <div className="cmdbar__field">
          <Icon name="search" size={18} />
          <TextInput plain
            ref={inputRef}
            className="cmdbar__input"
            role="combobox"
            aria-expanded="true"
            aria-controls={listId}
            aria-activedescendant={shown.length ? `${listId}-${selected}` : undefined}
            aria-autocomplete="list"
            placeholder="Go to, run, or search your knowledge…"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={onKeyDown}
          />
          <kbd className="cmdbar__esc">Esc</kbd>
        </div>
        <ul id={listId} className="cmdbar__list" role="listbox" aria-label="Results">
          {shown.map((command, at) => {
            const grouped = !query.trim() || command.section === "Knowledge";
            const heading = grouped && command.section !== lastSection ? command.section : null;
            lastSection = command.section;
            return (
              <li key={command.id} role="none">
                {heading ? (
                  <div className="cmdbar__section" aria-hidden="true">
                    {heading}
                  </div>
                ) : null}
                <div
                  id={`${listId}-${at}`}
                  role="option"
                  aria-selected={at === selected}
                  className={`cmdbar__item${at === selected ? " cmdbar__item--selected" : ""}`}
                  onPointerMove={() => setIndex(at)}
                  onClick={() => void runAt(at)}
                >
                  <Icon name={command.icon} size={18} />
                  <span className="cmdbar__label">{command.label}</span>
                  <span className="cmdbar__hint">{command.hint ?? (query.trim() ? command.section : "")}</span>
                </div>
              </li>
            );
          })}
          {searched && knowledge.isFetching ? <li className="cmdbar__status muted small" role="none">Searching your knowledge…</li> : null}
          {!shown.length ? <li className="cmdbar__status muted small" role="none">Nothing matches.</li> : null}
        </ul>
        <div className="cmdbar__foot muted small" aria-hidden="true">
          ↑↓ to move · Enter to open · Esc to close
        </div>
      </div>
    </div>
  );
}

function hitCommand(hit: SearchResultItem, at: number, run: () => void): Command {
  const label = hit.title || hit.label || hit.relative_path || (hit.source_label && hit.target_label ? `${hit.source_label} → ${hit.target_label}` : "Result");
  return {
    id: `hit:${at}:${hit.node_id ?? hit.relative_path ?? label}`,
    label: String(label),
    section: "Knowledge",
    icon: hit.relative_path ? "sources" : "graph",
    hint: hit.source_id ?? hit.type,
    run,
  };
}
