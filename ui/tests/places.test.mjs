import assert from "node:assert/strict";
import test from "node:test";
import { load } from "./load.mjs";

const { navigation, isCurrent, sections, BREAKPOINTS, PRIMARY_LIMIT } = await load("shell/places.ts");
const everyone = () => true;
const nobody = () => false;
const example = { id: "example", routes: [{ path: "/example", label: "Example" }], nav: { section: "Build", icon: "agent" } };
const gtm = { id: "gtm", routes: [{ path: "/gtm", label: "GTM" }] };

test("the six primary places, in one order, whatever is installed (UI-1)", () => {
  const bare = navigation([], everyone).primary.map((place) => place.label);
  const loaded = navigation([example, gtm], everyone).primary.map((place) => place.label);
  assert.deepEqual(bare, ["Ask", "Sources", "Graph", "Knowledge Builder", "Artifacts", "Activity"]);
  assert.deepEqual(loaded, bare);
  assert.equal(bare.length, PRIMARY_LIMIT);
});

test("extension pages join More under the section they name, or Extensions", () => {
  const { more } = navigation([example, gtm], everyone);
  const byLabel = Object.fromEntries(more.map((place) => [place.label, place]));
  assert.equal(byLabel.Example.section, "Build");
  assert.equal(byLabel.Example.icon, "agent");
  assert.equal(byLabel.GTM.section, "Extensions");
  // Workspace (All knowledge bases, Quality, Admin) closes the list.
  assert.equal(more[more.length - 1].section, "Workspace");
});

test("places a person cannot open are not offered", () => {
  const ids = navigation([], nobody).all.map((place) => place.id);
  assert.ok(!ids.includes("admin"));
  assert.ok(!ids.includes("tuning"));
  // Settings left More: configuration is an Admin tab now (/config opens it).
  assert.ok(!ids.includes("settings"));
  assert.ok(ids.includes("workspace"), "the workspace view is everyone's");
  const managers = navigation([], everyone);
  assert.ok(managers.all.some((place) => place.id === "tuning"), "Tuning stays reachable from the command bar");
  assert.ok(!managers.more.some((place) => place.id === "tuning"), "but More shows Quality for it");
});

test("Activity is current on its old address, Ask only on its own", () => {
  const { primary, more } = navigation([], everyone);
  const activity = primary.find((place) => place.id === "activity");
  const ask = primary.find((place) => place.id === "ask");
  const quality = more.find((place) => place.id === "quality");
  assert.ok(isCurrent(activity, "/activity"));
  assert.ok(isCurrent(activity, "/syncs"));
  assert.ok(!isCurrent(ask, "/sources"));
  assert.ok(isCurrent(ask, "/"));
  assert.ok(isCurrent(quality, "/tuning"));
});

test("Graph exploration and private boards have separate destinations", () => {
  const { primary, more } = navigation([], everyone);
  const graph = primary.find((place) => place.id === "graph");
  const boards = more.find((place) => place.id === "boards");
  assert.equal(graph.to, "/graph");
  assert.equal(boards.to, "/boards");
  assert.ok(isCurrent(graph, "/graph"));
  assert.ok(isCurrent(boards, "/boards"));
  assert.ok(!isCurrent(graph, "/boards"));
});

test("sections keep their order and group consecutive places", () => {
  const grouped = sections(navigation([example, gtm], everyone).more);
  assert.deepEqual(grouped.map((group) => group.section), ["Build", "Extensions", "This knowledge base", "Workspace"]);
});

test("the breakpoints shell.css repeats", () => {
  assert.deepEqual({ ...BREAKPOINTS }, { compact: 600, expanded: 1240 });
});

test("Watches is in More, under This knowledge base, and found by @watch", () => {
  const { more, primary } = navigation([], everyone);
  const watches = more.find((place) => place.id === "watches");
  // A watched question belongs to the knowledge base it was asked in.
  assert.equal(watches.section, "This knowledge base");
  assert.ok(!primary.some((place) => place.id === "watches"), "watches stay in More");
  assert.ok(watches.keywords.includes("@watch"));
});
