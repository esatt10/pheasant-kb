import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { load } from "./load.mjs";

const { PANEL_TABS, DEFAULT_DOCKED, DEFAULT_PANEL_TAB, isPanelTab } = await load("state/panelTabs.ts");
const source = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");

test("the Ask right pane holds only the node and taxonomy tabs", () => {
  assert.deepEqual(PANEL_TABS, ["node", "taxonomy"]);
  assert.deepEqual(DEFAULT_DOCKED, ["node", "taxonomy"]);
  assert.equal(DEFAULT_PANEL_TAB, "taxonomy");
});

test("a persisted or deep-linked removed tab is not a panel tab", () => {
  assert.equal(isPanelTab("graph"), false);
  assert.equal(isPanelTab("artifacts"), false);
  assert.equal(isPanelTab("taxonomy"), true);
  const session = source("state/session.tsx");
  assert.match(session, /panelTab: isPanelTab\(saved\.panelTab\) \? saved\.panelTab : INITIAL\.panelTab/);
  assert.match(session, /panelTab: DEFAULT_PANEL_TAB,\n {2}artifactId/);
});

test("Full Screen toggles a class and never changes what the taxonomy portal is keyed on", () => {
  const notebook = source("pages/Notebook.tsx");
  assert.match(notebook, /notebook--taxonomy-full/);
  const start = notebook.indexOf("{browserOpen && (compact");
  const portal = notebook.slice(start, notebook.indexOf("hosts.taxonomy,", start));
  assert.ok(portal.includes("createPortal("));
  assert.ok(portal.includes("<SourceBrowser"));
  const condition = portal.slice(0, portal.indexOf("createPortal("));
  assert.ok(!/taxonomyFull|fullTaxonomy/.test(condition));
  assert.ok(!/key=/.test(portal));
  const browser = source("browser/SourceBrowser.tsx");
  assert.match(browser, /"Restore" : "Full Screen"/);
  assert.ok(!browser.includes("createPortal"));
});

test("Show in graph opens the graph centred on the node and the graph page reads it", () => {
  assert.match(source("pages/Notebook.tsx"), /navigate\(`\/graph\?center=\$\{encodeURIComponent\(nodeId\)\}`\)/);
  const graph = source("pages/GraphPage.tsx");
  assert.match(graph, /searchParams\.get\("center"\)/);
  assert.match(graph, /type: "center-node", nodeId: centerParam/);
});

test("a phone switches between chat and taxonomy with floating buttons, not a tab row", () => {
  const notebook = source("pages/Notebook.tsx");
  assert.ok(!notebook.includes("nb-tabs"));
  assert.match(notebook, /onTaxonomy=\{/);
  assert.match(notebook, /onBackToChat=\{compact \?/);
  assert.match(source("browser/SourceBrowser.tsx"), /label="Back to chat"/);
});

test("saving a report shows a toast that links to Artifacts", () => {
  const toast = source("components/Toast.tsx");
  assert.match(toast, /\/artifacts\?artifact=/);
  const chat = source("chat/ChatPanel.tsx");
  assert.match(chat, /savedMessage\(composed \? "Files saved" : "Report saved", saved\.source\)/);
  assert.ok(source("App.tsx").includes("<ToastHost />"));
});
