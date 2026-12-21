import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { load } from "./load.mjs";

const { navigation, isCurrent, sections, BREAKPOINTS, PRIMARY_LIMIT } = await load("shell/places.ts");
const everyone = () => true;
const nobody = () => false;
const example = { id: "example", routes: [{ path: "/example", label: "Example" }], nav: { section: "Build", icon: "agent" } };
const gtm = { id: "gtm", routes: [{ path: "/gtm", label: "GTM" }] };

test("the primary places, in one order, whatever is installed (UI-1)", () => {
  const bare = navigation([], everyone).primary.map((place) => place.label);
  const loaded = navigation([example, gtm], everyone).primary.map((place) => place.label);
  assert.deepEqual(bare, ["Ask", "Sources", "Graph", "Artifacts", "Activity"]);
  assert.deepEqual(loaded, bare);
  assert.ok(bare.length <= PRIMARY_LIMIT);
});

test("Knowledge Builder is in the Workspace group, not the primary places", () => {
  const { primary, more } = navigation([], everyone);
  const builder = more.find((place) => place.id === "builder");
  assert.ok(builder, "builder is in More");
  assert.equal(builder.section, "Workspace");
  assert.equal(builder.to, "/builder");
  assert.ok(!primary.some((place) => place.id === "builder"));
});

test("the four workspace places each draw their own glyph", () => {
  const iconSource = readFileSync(new URL("../src/shell/Icon.tsx", import.meta.url), "utf8");
  const paths = Object.fromEntries([...iconSource.matchAll(/^\s+(\w+): "([^"]+)",$/gm)].map((m) => [m[1], m[2]]));
  const { all } = navigation([], everyone);
  const icons = ["workspace", "sources", "builder", "boards"];
  for (const name of icons) assert.ok(paths[name], `Icon.tsx draws "${name}"`);
  assert.equal(new Set(icons.map((name) => paths[name])).size, icons.length, "no two share a drawing");
  const byId = Object.fromEntries(all.map((place) => [place.id, place.icon]));
  assert.equal(byId.workspace, "workspace");
  assert.equal(byId.sources, "sources");
  assert.equal(byId.builder, "builder");
  assert.equal(byId.boards, "boards");
  assert.equal(new Set(["workspace", "sources", "builder", "boards"].map((id) => byId[id])).size, 4);
});

test("Tuning and Retrieval quality are out of the nav and the command bar, routes stay", () => {
  const { all } = navigation([], everyone);
  const ids = all.map((place) => place.id);
  assert.ok(!ids.includes("tuning"));
  assert.ok(!ids.includes("quality"));
  assert.ok(!all.some((place) => place.to === "/tuning" || place.to === "/evaluation"));
  const app = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
  assert.match(app, /path="\/tuning"/);
  assert.match(app, /path="\/evaluation"/);
});

test("extension pages join More under the section they name, or Extensions", () => {
  const { more } = navigation([example, gtm], everyone);
  const byLabel = Object.fromEntries(more.map((place) => [place.label, place]));
  assert.equal(byLabel.Example.section, "Build");
  assert.equal(byLabel.Example.icon, "agent");
  assert.equal(byLabel.GTM.section, "Extensions");
  assert.equal(more[more.length - 1].section, "Workspace");
});

test("an extension with a landing route contributes one place that matches its other routes", () => {
  const several = {
    id: "several",
    routes: [{ path: "/one", label: "One" }, { path: "/two", label: "Two" }, { path: "/three", label: "Three" }],
    nav: { section: "Build", landing: "/two", label: "Several" },
  };
  const mine = (nav) => navigation([{ ...several, nav }], everyone).more.filter((place) => place.id.startsWith("several:"));
  const [place, ...rest] = mine(several.nav);
  assert.equal(rest.length, 0);
  assert.equal(place.to, "/two");
  assert.equal(place.label, "Several");
  for (const path of ["/one", "/two", "/three"]) assert.ok(isCurrent(place, path));
  assert.deepEqual([...place.keywords], ["One", "Two", "Three"]);
  assert.equal(mine({ ...several.nav, label: undefined })[0].label, "Two");
  assert.equal(mine({ section: "Build" }).length, 3);
  assert.equal(mine({ section: "Build", landing: "/absent" }).length, 3);
});

test("places a person cannot open are not offered", () => {
  const ids = navigation([], nobody).all.map((place) => place.id);
  assert.ok(!ids.includes("admin"));
  assert.ok(!ids.includes("settings"));
  assert.ok(ids.includes("workspace"), "the workspace view is everyone's");
  assert.ok(!navigation([], nobody).all.some((place) => place.id === "tuning"));
});

test("Activity is current on its old address, Ask only on its own", () => {
  const { primary } = navigation([], everyone);
  const activity = primary.find((place) => place.id === "activity");
  const ask = primary.find((place) => place.id === "ask");
  assert.ok(isCurrent(activity, "/activity"));
  assert.ok(isCurrent(activity, "/syncs"));
  assert.ok(!isCurrent(ask, "/sources"));
  assert.ok(isCurrent(ask, "/"));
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
  assert.equal(watches.section, "This knowledge base");
  assert.ok(!primary.some((place) => place.id === "watches"), "watches stay in More");
  assert.ok(watches.keywords.includes("@watch"));
});
