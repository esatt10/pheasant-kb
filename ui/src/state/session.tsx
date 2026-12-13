import { createContext, useContext, useEffect, useMemo, useReducer } from "react";
import type { ReactNode } from "react";
import type {
  AnswerDepth,
  ChatAnswer,
  GraphLink,
  GraphNode,
  HistoryTurn,
  ModelRoutingPolicy,
  VisualResponse,
} from "../api/types";
import { getActiveKnowledgeBase, onKnowledgeBaseChanged, setActiveConversation } from "../api/client";
import { NOISY_NODE_TYPES } from "../graph/graphStyles";
import { browseFile, browseFolder } from "./browserNavigation";
import type { BrowserNavigation, BrowserState, OpenFile } from "./browserNavigation";

export type { BrowserNavigation, BrowserState, OpenFile } from "./browserNavigation";

/**
 * Workspace session state.
 *
 * Every piece of "where I am and what I was looking at" lives here, in one
 * store mounted ABOVE the router — so switching between Notebook, Sources and
 * Settings, or between the Graph and Node tabs, never unmounts it and never
 * resets it. The reducer is the only way anything changes: navigation, mounts
 * and refetches are not actions and so cannot disturb the view. Only a
 * deliberate user action does.
 */

/**
 * The tabs of the Notebook's right-hand panel. Each is docked in the panel by
 * default and can be pulled out into a tile of its own (`docked` below).
 */
export type PanelTab = "graph" | "node" | "artifacts" | "taxonomy";
export const PANEL_TABS: PanelTab[] = ["graph", "node", "artifacts", "taxonomy"];
export const PANEL_TAB_LABELS: Record<PanelTab, string> = {
  graph: "Graph",
  node: "Node",
  artifacts: "Artifacts",
  taxonomy: "Taxonomy",
};

export function isPanelTab(id: string | null | undefined): id is PanelTab {
  return (PANEL_TABS as string[]).includes(id ?? "");
}

/**
 * "Search only here": one folder, or one file, of a source that every
 * question is answered from. The narrower sibling of `sourceFilter`, set from
 * the taxonomy view; `path` is spelled as the index lists it.
 */
export interface PathScope {
  source: string;
  path: string;
  kind: "folder" | "file";
}

/**
 * The Notebook's sections, arranged as tiles in four columns: sources, the
 * chat and the panel (a tab group), left to
 * right. A tile can be dragged to another column or to another place in its
 * own, and every tile folds to its header. A column with nothing in it takes
 * no width.
 *
 * A panel tab is a tile too, once it is pulled out of the panel: dragged off
 * the tab bar or popped out, it sits in a column like any other tile, and
 * dragged onto the tab bar (or docked) it goes back. A tab is in exactly one
 * place -- `docked`, or a column of `tiles` -- never both.
 */
export type TileId = "sources" | "chat" | "panel" | PanelTab;
export type TileColumn = "left" | "inner" | "center" | "right";
export type TileLayout = Record<TileColumn, TileId[]>;

export const TILE_COLUMNS: TileColumn[] = ["left", "inner", "center", "right"];

export const DEFAULT_TILE_LAYOUT: TileLayout = {
  left: ["sources"],
  inner: [],
  center: ["chat"],
  right: ["panel"],
};

export const DEFAULT_DOCKED: PanelTab[] = ["artifacts", "graph", "node", "taxonomy"];

/** An opaque id for one conversation (a topic of the chat). */
export function newConversationId(): string {
  const random = globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return `conv-${random.replace(/-/g, "").slice(0, 16)}`;
}

export interface ChatTurn {
  id: string;
  question: string;
  /** What the region keeps this turn's answer under (`answer_resume`), to save it. */
  answerId?: string;
  answer?: ChatAnswer;
  error?: string;
  /**
   * The visual this turn shows instead of the answer's own: one drawn after
   * the fact ("Visualize") or redrawn in the MCP App ("Redraw as"). Held on
   * the turn, in memory, so a new question or a re-render keeps it, and a
   * page refresh -- which never restores the conversation -- clears it.
   */
  drawn?: VisualResponse;
}

export interface SessionState {
  /** Restrict retrieval + graph to one source, or null for everything. */
  sourceFilter: string | null;
  /**
   * Further sources asked beside `sourceFilter` (the rail's "+ scope"): a
   * question is then answered from all of them, sent as `source_names`. Empty
   * for a single source. The graph and the taxonomy view follow `sourceFilter`.
   */
  alsoSources: string[];
  /** Restrict retrieval further, to one folder or file of `sourceFilter`. */
  pathScope: PathScope | null;
  /**
   * Restrict retrieval to one *kind* of source (repository, gdrive, web_collection…),
   * or null for every kind. Independent of `sourceFilter`: picking a type
   * narrows which sources are in play without committing to one of them,
   * which is the useful control once a knowledge base has more sources than
   * fit on a screen.
   */
  sourceTypeFilter: string | null;
  hiddenTypes: string[];
  panelTab: PanelTab;
  /**
   * The artifact open in the Artifacts tab. Kept across a reload with the
   * view preferences: the artifact itself is the region's, so it is still there.
   */
  artifactId: string | null;
  selectedId: string | null;
  /** Node the depth horizon is measured from. */
  centerId: string | null;
  /** How many layers out from the center are drawn. */
  depth: number;
  /** Escape hatch: draw the whole (filtered) graph, ignoring the horizon. */
  showAll: boolean;
  /** Layout algorithm for the canvas. */
  layout: GraphLayout;
  /** Sources rail collapsed to a spine, giving the other panes its width. */
  railCollapsed: boolean;
  /** Panel collapsed to a spine, giving the chat its width. */
  panelCollapsed: boolean;
  /** Nodes the last answer surfaced; non-empty means the canvas is filtered. */
  surfacedIds: string[];
  focusIds: string[];
  answer: ChatAnswer | null;
  workflow: string | null;
  turns: ChatTurn[];
  draft: string;
  /**
   * Turns before this index are shown but no longer sent as context. "New
   * topic" moves it to the end, so the next question is answered on its own
   * without wiping the thread the reader may still want to scroll.
   */
  contextFrom: number;
  /**
   * The conversation the turns since `contextFrom` belong to: sent with each
   * question, so whatever is kept from it is filed and traced under it. A new
   * topic is a new conversation.
   */
  conversationId: string;
  /** A pinned answer length, or null to let each question decide. */
  answerDepth: AnswerDepth | null;
  /** In-memory chat routing override; only an explicit Save writes a shared default. */
  modelRouting: ModelRoutingPolicy | null;
  /** Pane widths in px. The graph pane in particular needs to be growable. */
  railWidth: number;
  panelWidth: number;
  /** Width of the column between the sources and the chat (the taxonomy view's), in px. */
  innerWidth: number;
  /** The source browser, shown beside the chat when open. */
  browser: BrowserState;
  /** Browser folded to its header strip, giving the chat the height. */
  browserCollapsed: boolean;
  /** Chat folded to its header strip, giving the browser the height. */
  chatCollapsed: boolean;
  /** Height of the browser while both it and the chat are unfolded, in px. */
  browserHeight: number;
  /** Width of the folder list beside the file viewer, in px. */
  browserTreeWidth: number;
  /**
   * Where each tile sits. Deliberately not persisted: a reload puts every
   * tile back where it starts, so a layout that went wrong is one refresh
   * from fixed.
   */
  tiles: TileLayout;
  /** The panel tabs docked in the panel, in tab order; the rest are tiles. Not persisted. */
  docked: PanelTab[];
  /** Fold state of tabs while they are tiles of their own. */
  tabCollapsed: Partial<Record<PanelTab, boolean>>;
  /** Height of the first unfolded tile of a side column holding two, in px; not persisted. */
  stackHeights: Partial<Record<TileColumn, number>>;
  /**
   * Documents left out of every answer, as `source/path`. Sent as
   * `exclude_documents` for the source in scope; the omit toggle on an open
   * file adds and removes them, and the composer clears them.
   */
  excluded: string[];
}

export const DEFAULT_RAIL_WIDTH = 280;
export const DEFAULT_PANEL_WIDTH = 400;
export const DEFAULT_INNER_WIDTH = 560;

export const DEFAULT_BROWSER_HEIGHT = 420;
export const DEFAULT_TREE_WIDTH = 260;

// Two layers: a node, what it links to, and what those link to. A third
// pulled in every hub's whole neighbourhood before anyone asked for it;
// the depth control still widens the horizon to MAX_DEPTH.
export const DEFAULT_DEPTH = 2;
export const MIN_DEPTH = 1;
export const MAX_DEPTH = 6;

const INITIAL: SessionState = {
  sourceFilter: null,
  alsoSources: [],
  pathScope: null,
  sourceTypeFilter: null,
  hiddenTypes: NOISY_NODE_TYPES,
  panelTab: "artifacts",
  artifactId: null,
  selectedId: null,
  centerId: null,
  depth: DEFAULT_DEPTH,
  showAll: false,
  // Start with a stable radial overview. It keeps the selected/root node at
  // the centre, makes hop distance legible, and avoids the long force-layout
  // animation on the first view of a large knowledge base.
  layout: "concentric",
  railCollapsed: false,
  panelCollapsed: false,
  surfacedIds: [],
  focusIds: [],
  answer: null,
  workflow: null,
  turns: [],
  draft: "",
  contextFrom: 0,
  conversationId: newConversationId(),
  answerDepth: null,
  modelRouting: null,
  railWidth: DEFAULT_RAIL_WIDTH,
  panelWidth: DEFAULT_PANEL_WIDTH,
  innerWidth: DEFAULT_INNER_WIDTH,
  browser: { open: false, source: null, path: "", file: null },
  browserCollapsed: false,
  chatCollapsed: false,
  browserHeight: DEFAULT_BROWSER_HEIGHT,
  browserTreeWidth: DEFAULT_TREE_WIDTH,
  tiles: DEFAULT_TILE_LAYOUT,
  docked: DEFAULT_DOCKED,
  tabCollapsed: {},
  stackHeights: {},
  excluded: [],
};

export type SessionAction =
  | { type: "filter-source"; source: string | null }
  | { type: "toggle-source"; source: string }
  | { type: "set-path-scope"; scope: PathScope | null }
  | { type: "toggle-excluded"; document: string }
  | { type: "clear-excluded"; source?: string | null }
  | { type: "filter-source-type"; sourceType: string | null }
  | { type: "toggle-type"; nodeType: string }
  | { type: "open-tab"; tab: PanelTab }
  | { type: "select-node"; nodeId: string | null }
  | { type: "center-node"; nodeId: string }
  | { type: "set-depth"; depth: number }
  | { type: "show-all"; value: boolean }
  | { type: "set-layout"; layout: GraphLayout }
  | { type: "toggle-rail" }
  | { type: "toggle-panel" }
  | { type: "clear-answer-filter" }
  | { type: "set-workflow"; workflow: string | null }
  | { type: "set-draft"; text: string }
  | { type: "ask"; id: string; question: string; answerId?: string }
  | { type: "open-artifact"; id: string | null }
  | { type: "answered"; id: string; answer: ChatAnswer }
  | { type: "ask-failed"; id: string; error: string }
  | { type: "visual-drawn"; id: string; drawn: VisualResponse }
  | { type: "clear-view" }
  | { type: "new-conversation" }
  /** The active knowledge base changed: its sources, folders and documents are not this one's. */
  | { type: "switch-knowledge-base" }
  | { type: "new-topic" }
  | { type: "set-answer-depth"; depth: AnswerDepth | null }
  | { type: "set-model-routing"; routing: ModelRoutingPolicy | null }
  | { type: "set-pane-width"; pane: "rail" | "panel" | "inner" | "browser" | "tree"; width: number }
  /** `within`: walking inside the taxonomy view, which keeps its open file. Default: a link. */
  | { type: "open-browser"; source: string | null; path?: string; within?: boolean }
  | { type: "open-file"; file: OpenFile; within?: boolean }
  | { type: "close-file" }
  | { type: "close-browser" }
  | { type: "toggle-browser-collapsed" }
  | { type: "toggle-chat-collapsed" }
  | { type: "move-tile"; tile: TileId; column: TileColumn; before: TileId | null }
  | { type: "dock-tab"; tab: PanelTab; before?: PanelTab | null }
  | { type: "undock-tab"; tab: PanelTab }
  | { type: "toggle-tab-collapsed"; tab: PanelTab }
  | { type: "reset-tiles" }
  | { type: "set-stack-height"; column: TileColumn; height: number };

/**
 * Canvas layout algorithms.
 *
 * `kamada-kawai` (ELK's stress majorization) used to be an option here; it
 * broke the canvas in practice and was removed along with the `cytoscape-elk`
 * dependency it was the only user of.
 */
export type GraphLayout = "auto" | "cose" | "concentric" | "breadthfirst" | "columns";

export const GRAPH_LAYOUTS: { value: GraphLayout; label: string }[] = [
  { value: "auto", label: "Automatic" },
  { value: "cose", label: "Force" },
  { value: "concentric", label: "Concentric" },
  { value: "breadthfirst", label: "Hierarchy" },
  // Opt-in: nodes in columns by role (graph/columnsLayout.ts). Not the
  // default — a whole large graph makes tall columns; concentric stays the
  // overview.
  { value: "columns", label: "Columns" },
];

/** The region refuses more than this many names in one request. */
const MAX_EXCLUDED = 50;

/**
 * The omitted documents that apply to a question scoped to `source` (and,
 * under a folder scope, to that folder): one outside the scope is left out
 * already, and sending it would only add noise.
 */
export function excludedInScope(
  excluded: string[],
  source: string | null,
  scope: PathScope | null,
): string[] {
  if (scope?.kind === "file") return [];
  const prefix = scope ? `${scope.source}/${scope.path}/` : source ? `${source}/` : "";
  return excluded.filter((d) => d.startsWith(prefix));
}

function clampDepth(depth: number): number {
  if (!Number.isFinite(depth)) return DEFAULT_DEPTH;
  return Math.min(MAX_DEPTH, Math.max(MIN_DEPTH, Math.round(depth)));
}

export function sessionReducer(state: SessionState, action: SessionAction): SessionState {
  switch (action.type) {
    case "filter-source":
      // A folder scope lives inside one source: choosing another source (or
      // all of them) is choosing a scope that no longer contains it.
      return {
        ...state,
        sourceFilter: action.source,
        alsoSources: [],
        pathScope: state.pathScope?.source === action.source ? state.pathScope : null,
      };
    case "toggle-source": {
      // Add a source to the selection or take it out. Taking out the primary
      // promotes the next; a folder scope lives in one source, so a second
      // source ends it.
      const selected = [state.sourceFilter, ...state.alsoSources].filter(
        (name): name is string => Boolean(name),
      );
      const next = selected.includes(action.source)
        ? selected.filter((name) => name !== action.source)
        : [...selected, action.source];
      return {
        ...state,
        sourceFilter: next[0] ?? null,
        alsoSources: next.slice(1),
        pathScope: next.length === 1 && state.pathScope?.source === next[0] ? state.pathScope : null,
      };
    }
    case "toggle-excluded":
      return {
        ...state,
        excluded: state.excluded.includes(action.document)
          ? state.excluded.filter((d) => d !== action.document)
          : [...state.excluded, action.document].slice(-MAX_EXCLUDED),
      };
    case "clear-excluded":
      return {
        ...state,
        excluded: action.source
          ? state.excluded.filter((d) => !d.startsWith(`${action.source}/`))
          : [],
      };
    case "set-path-scope":
      // Scoping to a folder scopes to its source too, so the rail, the graph
      // and the composer all say the same thing.
      return action.scope
        ? { ...state, pathScope: action.scope, sourceFilter: action.scope.source, alsoSources: [] }
        : { ...state, pathScope: null };
    case "filter-source-type":
      // Selecting a type clears a source selected under a different one, so
      // the two controls cannot contradict each other on screen.
      return { ...state, sourceTypeFilter: action.sourceType };
    case "toggle-type":
      return {
        ...state,
        hiddenTypes: state.hiddenTypes.includes(action.nodeType)
          ? state.hiddenTypes.filter((t) => t !== action.nodeType)
          : [...state.hiddenTypes, action.nodeType],
      };
    case "open-artifact":
      return action.id
        ? { ...state, artifactId: action.id, panelTab: "artifacts", panelCollapsed: false, ...unfoldTab(state, "artifacts") }
        : { ...state, artifactId: null };
    case "open-tab":
      // Showing a tab unfolds wherever it is: the panel, or its own tile.
      return { ...state, panelTab: action.tab, ...unfoldTab(state, action.tab) };
    case "select-node":
      return {
        ...state,
        selectedId: action.nodeId,
        focusIds: action.nodeId ? [action.nodeId] : [],
      };
    case "toggle-rail":
      return { ...state, railCollapsed: !state.railCollapsed };
    case "toggle-panel":
      return { ...state, panelCollapsed: !state.panelCollapsed };
    case "set-layout":
      return { ...state, layout: action.layout };
    case "center-node":
      // Re-centering is a navigation action, so it clears the answer filter:
      // you asked to look somewhere else.
      return {
        ...state,
        centerId: action.nodeId,
        selectedId: action.nodeId,
        focusIds: [action.nodeId],
        surfacedIds: [],
        showAll: false,
      };
    case "set-depth":
      return { ...state, depth: clampDepth(action.depth), showAll: false };
    case "show-all":
      return { ...state, showAll: action.value };
    case "clear-answer-filter":
      return { ...state, surfacedIds: [] };
    case "set-workflow":
      return { ...state, workflow: action.workflow };
    case "set-draft":
      return { ...state, draft: action.text };
    case "ask":
      return {
        ...state,
        draft: "",
        turns: [...state.turns, { id: action.id, question: action.question, answerId: action.answerId }],
      };
    case "answered": {
      const surfaced = surfacedFrom(action.answer);
      // `@taxonomy` answers from the index and, here, also opens the browser
      // at the folder it listed.
      const browsed = browsedFrom(action.answer);
      const opened = browsed ? openBrowser(state, browsed.source, browsed.path, "link") : null;
      // An answer that cites the document open in the viewer re-opens it at
      // the cited passage, so the passage is highlighted where the reader is
      // already looking. Only on the turn's first answer: the streamed second
      // dispatch must not undo a citation the reader picked in between.
      const firstAnswer = !state.turns.find((turn) => turn.id === action.id)?.answer;
      const open = (opened?.browser ?? state.browser).file;
      // `@remove` of the open document closes it: there is nothing left to show.
      const viewing = open && removedBy(action.answer, open) ? null : open;
      const chunkId = firstAnswer && viewing ? citedChunkIn(viewing, action.answer) : null;
      return {
        ...state,
        ...(opened ?? {}),
        ...(chunkId && viewing
          ? { browser: { ...(opened?.browser ?? state.browser), file: { ...viewing, chunkId, anchor: null } } }
          : open && !viewing
            ? { browser: { ...(opened?.browser ?? state.browser), file: null } }
            : {}),
        // Streaming chat first dispatches the text with visual.status=pending,
        // then dispatches the same turn again when its visual is ready. Replace
        // that turn by id so the completed MCP App result reaches the UI.
        turns: state.turns.map((turn) =>
          turn.id === action.id ? { ...turn, answer: action.answer, error: undefined } : turn,
        ),
        answer: action.answer,
        // Asking is the action that re-aims the canvas: filter to what the
        // answer actually surfaced, centered on its strongest citation.
        surfacedIds: surfaced,
        centerId: surfaced[0] ?? state.centerId,
        focusIds: surfaced,
        showAll: false,
        // A kept artifact opens beside the chat, as an artifact does -- on every
        // dispatch of its answer: the stream sends the answer when its text
        // exists and again when it ends, and the second one, read as "not the
        // first answer", used to put the panel back on the graph.
        ...(action.answer.artifact
          ? firstAnswer || state.artifactId === action.answer.artifact.id
            ? { panelTab: "artifacts" as PanelTab, artifactId: action.answer.artifact.id, ...unfoldTab(state, "artifacts") }
            : {}
          : {}),
      };
    }
    case "visual-drawn":
      return {
        ...state,
        turns: state.turns.map((turn) =>
          turn.id === action.id ? { ...turn, drawn: action.drawn } : turn,
        ),
      };
    case "ask-failed":
      return {
        ...state,
        turns: state.turns.map((turn) =>
          turn.id === action.id && !turn.answer ? { ...turn, error: action.error } : turn,
        ),
      };
    case "set-pane-width": {
      const width = Math.round(action.width);
      if (action.pane === "rail") return { ...state, railWidth: width };
      if (action.pane === "inner") return { ...state, innerWidth: width };
      if (action.pane === "browser") return { ...state, browserHeight: width };
      if (action.pane === "tree") return { ...state, browserTreeWidth: width };
      return { ...state, panelWidth: width };
    }
    case "open-browser":
      return {
        ...state,
        ...openBrowser(state, action.source, action.path ?? "", action.within ? "within" : "link"),
        ...showTaxonomy(state),
      };
    case "open-file":
      return {
        ...state,
        ...showTaxonomy(state),
        browser: browseFile(state.browser, action.file, action.within ? "within" : "link"),
        browserCollapsed: false,
      };
    case "close-file":
      return { ...state, browser: { ...state.browser, file: null } };
    case "close-browser":
      return {
        ...state,
        browser: { ...state.browser, open: false },
        // A closed taxonomy view has nothing to show in its tab.
        panelTab: state.panelTab === "taxonomy" ? firstOpenTab(state.docked, false) : state.panelTab,
      };
    // Every tile folds on its own. The browser and the chat used to unfold
    // each other, which made sense while they were always stacked together;
    // as tiles they may sit in different columns, and a fold the reader
    // asked for should stay folded.
    case "toggle-browser-collapsed":
      return { ...state, browserCollapsed: !state.browserCollapsed };
    case "toggle-chat-collapsed":
      return { ...state, chatCollapsed: !state.chatCollapsed };
    case "move-tile": {
      // Dragging a docked tab off the tab bar makes it a tile where it lands.
      const docked = isPanelTab(action.tile) ? state.docked.filter((tab) => tab !== action.tile) : state.docked;
      return {
        ...state,
        tiles: moveTile(state.tiles, action.tile, action.column, action.before),
        docked,
        panelTab: docked.includes(state.panelTab) ? state.panelTab : firstOpenTab(docked, state.browser.open),
      };
    }
    case "undock-tab": {
      // Popped out with a button rather than dragged: it goes just below the
      // panel, in the panel's column.
      if (!state.docked.includes(action.tab)) return state;
      const column = TILE_COLUMNS.find((key) => state.tiles[key].includes("panel")) ?? "right";
      const after = state.tiles[column].indexOf("panel");
      const tiles = moveTile(state.tiles, action.tab, column, state.tiles[column][after + 1] ?? null);
      const docked = state.docked.filter((tab) => tab !== action.tab);
      return {
        ...state,
        tiles,
        docked,
        panelTab: docked.includes(state.panelTab) ? state.panelTab : firstOpenTab(docked, state.browser.open),
        ...unfoldTab({ ...state, docked }, action.tab),
      };
    }
    case "dock-tab": {
      const tiles = {} as TileLayout;
      for (const key of TILE_COLUMNS) tiles[key] = state.tiles[key].filter((id) => id !== action.tab);
      const rest = state.docked.filter((tab) => tab !== action.tab);
      const at = action.before ? rest.indexOf(action.before) : -1;
      const docked = at >= 0 ? [...rest.slice(0, at), action.tab, ...rest.slice(at)] : [...rest, action.tab];
      // Docking the taxonomy view shows it; it opens if it was closed.
      const browser = action.tab === "taxonomy" && !state.browser.open ? { ...state.browser, open: true } : state.browser;
      return { ...state, tiles, docked, browser, panelTab: action.tab, panelCollapsed: false };
    }
    case "toggle-tab-collapsed":
      if (action.tab === "taxonomy") return { ...state, browserCollapsed: !state.browserCollapsed };
      return { ...state, tabCollapsed: { ...state.tabCollapsed, [action.tab]: !state.tabCollapsed[action.tab] } };
    case "reset-tiles":
      return { ...state, tiles: DEFAULT_TILE_LAYOUT, docked: DEFAULT_DOCKED, stackHeights: {} };
    case "set-stack-height":
      return {
        ...state,
        stackHeights: { ...state.stackHeights, [action.column]: Math.round(action.height) },
      };
    case "clear-view":
      // Back to the plain view: nothing selected, nothing focused, no answer
      // filter, centered on the knowledge base again. Deliberately keeps the
      // conversation and the type/source filters — it clears *selections*,
      // not your reading of the answer or the lens you chose.
      return {
        ...state,
        selectedId: null,
        focusIds: [],
        surfacedIds: [],
        centerId: null,
        depth: DEFAULT_DEPTH,
        showAll: false,
      };
    case "new-topic":
      return { ...state, contextFrom: state.turns.length, conversationId: newConversationId() };
    case "set-answer-depth":
      return { ...state, answerDepth: action.depth };
    case "set-model-routing":
      return { ...state, modelRouting: action.routing };
    case "new-conversation":
      // Drops the thread and everything derived from it. The canvas goes back
      // to its plain state too, because the graph filter came from an answer
      // that no longer exists.
      return {
        ...state,
        turns: [],
        contextFrom: 0,
        conversationId: newConversationId(),
        draft: "",
        answer: null,
        surfacedIds: [],
        focusIds: [],
        selectedId: null,
        centerId: null,
        showAll: false,
        panelTab: "artifacts",
      };
    case "switch-knowledge-base":
      // Every scope names sources, folders or documents of the knowledge base
      // it was chosen in, and the thread's citations do too. Carried over,
      // the filter scoped the next question to a source this knowledge base
      // does not have. The layout (widths, tiles, folds) is the person's and stays.
      return {
        ...sessionReducer(state, { type: "new-conversation" }),
        sourceFilter: null,
        alsoSources: [],
        pathScope: null,
        sourceTypeFilter: null,
        excluded: [],
        artifactId: null,
        browser: { ...state.browser, source: null, path: "", file: null },
      };
    default:
      return state;
  }
}

/** The tab a panel shows when its own choice is gone: the first that has something to show. */
export function firstOpenTab(docked: PanelTab[], browserOpen: boolean): PanelTab {
  return docked.find((tab) => tab !== "taxonomy" || browserOpen) ?? "graph";
}

/** The fold flag that hides `tab` wherever it is now, cleared. */
function unfoldTab(state: SessionState, tab: PanelTab): Partial<SessionState> {
  if (state.docked.includes(tab)) return { panelCollapsed: false };
  if (tab === "taxonomy") return { browserCollapsed: false };
  return { tabCollapsed: { ...state.tabCollapsed, [tab]: false } };
}

/** Opening the taxonomy view brings its tab forward when it is docked. */
function showTaxonomy(state: SessionState): Partial<SessionState> {
  return state.docked.includes("taxonomy") ? { panelTab: "taxonomy", panelCollapsed: false } : {};
}

/** `tile` taken out of wherever it is and put in `column`, before `before` (or last). */
export function moveTile(
  layout: TileLayout,
  tile: TileId,
  column: TileColumn,
  before: TileId | null,
): TileLayout {
  if (tile === before) return layout;
  const next = {} as TileLayout;
  for (const key of TILE_COLUMNS) next[key] = layout[key].filter((id) => id !== tile);
  const target = next[column];
  const at = before ? target.indexOf(before) : -1;
  next[column] = at >= 0 ? [...target.slice(0, at), tile, ...target.slice(at)] : [...target, tile];
  return next;
}

/** Open the browser, unfolded, at a folder (`browseFolder` says what happens to the open file). */
function openBrowser(
  state: SessionState,
  source: string | null,
  path: string,
  how: BrowserNavigation,
): Pick<SessionState, "browser" | "browserCollapsed"> {
  return { browser: browseFolder(state.browser, source, path, how), browserCollapsed: false };
}

/** The folder a `@taxonomy` answer listed, if this answer is one. */
export function browsedFrom(answer: ChatAnswer): { source: string | null; path: string } | null {
  const inventory = answer.inventory;
  if (!inventory || inventory.action !== "taxonomy") return null;
  const result = inventory.result as { source?: string | null; path?: string };
  return { source: result.source ?? null, path: result.path ?? "" };
}

/** Whether `answer` is an `@remove` that removed `file`. */
function removedBy(answer: ChatAnswer, file: OpenFile): boolean {
  return Boolean(
    answer.archive?.documents.some((document) => document.source_name === file.source && document.path === file.path),
  );
}

/** The strongest citation of `answer` that is a passage of `file`: used first, then by number. */
export function citedChunkIn(file: OpenFile, answer: ChatAnswer): string | null {
  const inFile = answer.citations
    .filter(
      (citation) =>
        citation.chunk_id &&
        citation.source_id === file.source &&
        citation.relative_path === file.path,
    )
    .sort((a, b) => Number(b.used) - Number(a.used) || a.index - b.index);
  return inFile[0]?.chunk_id ?? null;
}

/** Turns sent with a question: answered ones since the last "new topic". */
export const MAX_HISTORY_TURNS = 6;

export function historyFor(state: Pick<SessionState, "turns" | "contextFrom">): HistoryTurn[] {
  return state.turns
    .slice(state.contextFrom)
    .filter((turn) => turn.answer && !turn.error)
    .slice(-MAX_HISTORY_TURNS)
    .map((turn) => ({ question: turn.question, answer: turn.answer?.answer ?? "" }));
}

/** Citation targets first (ranked), then any extra focus nodes the agent named. */
function surfacedFrom(answer: ChatAnswer): string[] {
  const ordered = [
    ...answer.citations.map((citation) => citation.node_id).filter(Boolean),
    ...answer.focus_node_ids,
  ] as string[];
  return [...new Set(ordered)];
}

const STORAGE_KEY = "pheasant.workspace.v1";

/**
 * What survives a reload — view preferences only.
 *
 * The conversation is deliberately NOT in this list. Questions and answers
 * live in memory for as long as the workspace is open and no longer: closing
 * the app should not mean walking back into yesterday's thread. Nothing about
 * a question is written to storage, which also keeps whatever you typed out of
 * the browser's disk cache.
 */
const PERSISTED_KEYS = [
  "artifactId",
  "sourceFilter",
  "alsoSources",
  "pathScope",
  "sourceTypeFilter",
  "hiddenTypes",
  "depth",
  "panelTab",
  "workflow",
  "answerDepth",
  "railWidth",
  "panelWidth",
  "innerWidth",
  "railCollapsed",
  "panelCollapsed",
  "browser",
  "browserCollapsed",
  "chatCollapsed",
  "browserHeight",
  "browserTreeWidth",
  "excluded",
] as const;

function hydrate(): SessionState {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return INITIAL;
    const parsed = JSON.parse(raw) as Partial<SessionState> & { knowledgeBase?: string };
    // Saved under another knowledge base (another tab switched it), its scope is not this one's.
    const saved =
      typeof parsed.knowledgeBase === "string" && parsed.knowledgeBase !== (getActiveKnowledgeBase() ?? "")
        ? { ...parsed, sourceFilter: null, alsoSources: [], pathScope: null, sourceTypeFilter: null, excluded: [], artifactId: null, browser: undefined }
        : parsed;
    return {
      ...INITIAL,
      sourceFilter: saved.sourceFilter ?? INITIAL.sourceFilter,
      alsoSources:
        Array.isArray(saved.alsoSources) && saved.sourceFilter
          ? saved.alsoSources.filter((name): name is string => typeof name === "string")
          : INITIAL.alsoSources,
      pathScope: hydrateScope(saved.pathScope, saved.sourceFilter ?? null),
      sourceTypeFilter: saved.sourceTypeFilter ?? INITIAL.sourceTypeFilter,
      hiddenTypes: Array.isArray(saved.hiddenTypes) ? saved.hiddenTypes : INITIAL.hiddenTypes,
      depth: clampDepth(saved.depth ?? DEFAULT_DEPTH),
      panelTab: isPanelTab(saved.panelTab) ? saved.panelTab : INITIAL.panelTab,
      artifactId: typeof saved.artifactId === "string" ? saved.artifactId : null,
      railCollapsed: saved.railCollapsed === true,
      panelCollapsed: saved.panelCollapsed === true,
      workflow: saved.workflow ?? INITIAL.workflow,
      answerDepth: saved.answerDepth ?? INITIAL.answerDepth,
      railWidth: Number(saved.railWidth) || DEFAULT_RAIL_WIDTH,
      panelWidth: Number(saved.panelWidth) || DEFAULT_PANEL_WIDTH,
      innerWidth: Number(saved.innerWidth) || DEFAULT_INNER_WIDTH,
      browser: hydrateBrowser(saved.browser),
      browserCollapsed: saved.browserCollapsed === true,
      chatCollapsed: saved.chatCollapsed === true,
      browserHeight: Number(saved.browserHeight) || DEFAULT_BROWSER_HEIGHT,
      browserTreeWidth: Number(saved.browserTreeWidth) || DEFAULT_TREE_WIDTH,
      excluded: Array.isArray(saved.excluded)
        ? saved.excluded.filter((d): d is string => typeof d === "string" && d.includes("/")).slice(-MAX_EXCLUDED)
        : [],
    };
  } catch {
    return INITIAL;
  }
}

function hydrateScope(saved: unknown, source: string | null): PathScope | null {
  if (!saved || typeof saved !== "object") return null;
  const value = saved as Partial<PathScope>;
  if (typeof value.source !== "string" || typeof value.path !== "string" || !value.path) return null;
  if (value.source !== source) return null;
  return { source: value.source, path: value.path, kind: value.kind === "file" ? "file" : "folder" };
}

function hydrateBrowser(saved: unknown): BrowserState {
  if (!saved || typeof saved !== "object") return INITIAL.browser;
  const value = saved as Partial<BrowserState>;
  const file =
    value.file && typeof value.file.source === "string" && typeof value.file.path === "string"
      ? { source: value.file.source, path: value.file.path }
      : null;
  return {
    open: value.open === true,
    source: typeof value.source === "string" ? value.source : null,
    path: typeof value.path === "string" ? value.path : "",
    file,
  };
}

interface SessionContextValue {
  state: SessionState;
  dispatch: (action: SessionAction) => void;
}

const SessionContext = createContext<SessionContextValue | null>(null);

export function SessionProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(sessionReducer, undefined, hydrate);

  // Persist the view preferences only (see PERSISTED_KEYS). Graph slices are
  // re-fetched from the center + depth, which is cheap and keeps us clear of
  // the storage quota on a big graph; the conversation is never written.
  useEffect(() => {
    try {
      const persisted: Record<string, unknown> = {};
      for (const key of PERSISTED_KEYS) persisted[key] = state[key];
      persisted.knowledgeBase = getActiveKnowledgeBase() ?? "";
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(persisted));
    } catch {
      /* storage unavailable or over quota — in-memory state still works */
    }
  }, [state]);

  // Every request made while a conversation is under way names it, so the
  // usage drill-down shows a conversation and the work it caused as one
  // session; a new chat (no turns yet) names none.
  const hasTurns = state.turns.length > 0;
  useEffect(() => {
    setActiveConversation(hasTurns ? state.conversationId : null);
  }, [state.conversationId, hasTurns]);

  // A scope belongs to the knowledge base it was chosen in.
  useEffect(() => onKnowledgeBaseChanged(() => dispatch({ type: "switch-knowledge-base" })), []);

  const value = useMemo(() => ({ state, dispatch }), [state]);
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): SessionContextValue {
  const context = useContext(SessionContext);
  if (!context) throw new Error("useSession must be used inside <SessionProvider>");
  return context;
}
